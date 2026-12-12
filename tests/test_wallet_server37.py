"""Synthetic two-owner Desktop payday, including verified Send receipt."""
import base64
import hashlib
import unittest
from unittest.mock import Mock, patch

from desktop_workflow_v2 import PATH, SIGN, SEND, JOBS, deliverable, live_broadcasters
from signed_psbt import decode, serialize
from vendor.embit import ec
from vendor.embit.script import p2pkh, p2wpkh
from vendor.embit.transaction import Transaction, TransactionInput, TransactionOutput
import test_wallet_server36 as fixture


def descriptor(letter):
    return '["descriptor","'+letter*64+'"]'


class Payday(unittest.TestCase):
    def setUp(self):
        self.gateway=fixture.PreparationHTTP()
        self.gateway.setUp()
        self.addCleanup(self.gateway.doCleanups)
        self.call=self.gateway.call
        self.hub=self.gateway.hub
        self.owner,self.other=self.gateway.owner,self.gateway.other
        self.sources=[descriptor('b'),descriptor('c')]
        self.target=descriptor('e')
        self.owners=dict(zip(self.sources,(self.owner.user_id,self.other.user_id)))
        self.keys=[ec.PrivateKey(bytes([n])*32) for n in (17,18)]
        self.dest=p2wpkh(ec.PrivateKey(bytes([21])*32).get_public_key())
        self.change=[p2wpkh(ec.PrivateKey(bytes([n])*32).get_public_key()) for n in (22,23)]
        self.signers=[{'id':'a'*32,'signer_id':'d'*64,'hostname':'Payday Australia','wallet':'fixture A'},
                      {'id':'b'*32,'signer_id':'e'*64,'hostname':'Payday B','wallet':'fixture B'}]
        self.broadcast_node='c'*32
        self.intent={'request_id':'f'*32,'network':'main','max_fee_sats':4000,'edges':[]}
        for src,amount in zip(self.sources,(30_000,40_000)):
            self.intent['edges'].extend([
              {'from':src,'to':self.target,'script':self.dest.data.hex(),'amount_sats':amount,'fee_rate':'0','max':False},
              {'from':src,'to':'network-fee','script':None,'amount_sats':0,'fee_rate':'2','max':False}])
        self.uri=PATH+'/'+self.intent['request_id']
        coins={}
        for i,(src,key) in enumerate(zip(self.sources,self.keys)):
            script=p2wpkh(key.get_public_key())
            tx=Transaction(version=2,vin=[TransactionInput(bytes([33+i])*32,0)],
                           vout=[TransactionOutput(100_000,script)])
            coins[src]=[{'txid':tx.txid().hex(),'vout':0,'value':100_000,'script':script.data.hex(),
                         'raw_tx':tx.serialize().hex(),'weight':273,'witness':True}]
        wallets=[{'id':src,'name':'Fixture','can_send':True,'can_receive':True,'address':s.address()}
                 for src,s in zip(self.sources,self.change)]
        wallets.append({'id':self.target,'name':'Fixture exchange destination',
                        'can_send':False,'can_receive':True,'address':self.dest.address()})
        descriptors={'wallets':[{'id':letter*64,'raw':{'descriptors':[{'desc':'wpkh(test)'}]},
                                 'node_sources':[{'node_id':'a'*32,'wallet_name':'fixture'}]}
                                for letter in ('b','c')]}
        core=Mock()
        core.nodes.return_value=[{'id':'a'*32}]
        core.rpc.call.return_value={'descriptors':[{'desc':'wpkh(test)','next_index':0}]}
        self.enterContext(patch('desktop_workflow_v2.planning_catalog',return_value=({'wallets':wallets},self.owners)))
        self.enterContext(patch('desktop_workflow_v2.same_owners',return_value=True))
        self.enterContext(patch('unsigned_psbt.planning_history',return_value={}))
        self.coins=coins
        self.evidence_patch=patch('desktop_funding.FundingEvidence')
        self.evidence_patch.start().return_value.coins.return_value=coins
        self.addCleanup(self.evidence_patch.stop)
        self.enterContext(patch('unsigned_psbt.DescriptorStore.read',return_value=descriptors))
        self.enterContext(patch('node_chain.NodeChain',return_value=core))
        self.enterContext(patch('unsigned_psbt.public_change_candidate',side_effect=lambda store,chain,wid,cursors:
            (self.change[wid=='c'*64],None,wid,cursors.get(wid,0),False)))
        # output_metadata only needs the public descriptor methods for change.
        self.enterContext(patch('unsigned_psbt.output_metadata',return_value=b'\0'))
        self.enterContext(patch('desktop_workflow_v2.live_signers',side_effect=lambda hub,w:[self.signers[self.sources.index(w)]]))
        self.enterContext(patch('desktop_workflow_v2.live_broadcasters',return_value=[{'node_id':self.broadcast_node,'hostname':'Fixture Send'}]))

    def offer(self):
        status,row=self.call(PATH,self.intent)
        self.assertEqual(status,200,row)
        return row

    @staticmethod
    def bindings(row):
        return {k:row[k] for k in ('intent_hash','transaction_hash')}

    def route(self,row,index):
        signer=self.signers[index]
        value={**self.bindings(row),'wallet_id':self.sources[index],
               'node_id':signer['id'],'signer_id':signer['signer_id']}
        status,result=self.call(self.uri+'/sign',value)
        self.assertEqual(status,200,result)
        ident,req=next((k,v) for k,v in self.hub.read()['requests'].items() if v.get('wallet_id')==self.sources[index])
        with self.hub.edit() as state:
            live=state['requests'][ident]
            self.assertFalse(deliverable(self.hub,state,live,{'partial_signing'}))
            self.assertTrue(deliverable(self.hub,state,live,{SIGN,'partial_signing'}))
            live['delivered']=True
        return ident,req

    def packet(self,row,index,key=None,mutate=False):
        doc=decode(row['psbt'].encode())
        if mutate:
            doc['tx'].vout[0].value-=1
            doc['global'][b'\0']=doc['tx'].serialize()
        key=key or self.keys[index]
        pub=key.get_public_key()
        digest=doc['tx'].sighash_segwit(index,p2pkh(pub),100_000)
        doc['inputs'][index][b'\x02'+pub.sec()]=key.sign(digest).serialize()+b'\x01'
        return base64.b64encode(serialize(doc)).decode()

    def deliver(self,ident,req,packet):
        with self.hub.edit() as state:
            self.hub.accept_result(state,req['node_id'],'partial_sign_result',
                                   {'request_hash':ident,'status':'signed','psbt':packet})

    def test_two_owner_payday_signs_separately_and_sends_once(self):
        self.assertEqual(self.call(PATH,self.intent,False)[0],403)
        self.assertEqual(self.call(PATH,self.intent,headers={'Origin':'https://example.invalid'})[0],403)
        row=self.offer()
        self.assertEqual(self.call(PATH,self.intent),(200,row))
        self.assertEqual(self.call(PATH,{**self.intent,'max_fee_sats':3999})[0],409)
        self.assertEqual(self.call(self.uri,session=self.other)[0],404)
        self.assertEqual(row['state'],'prepared')
        self.assertEqual(len(row['requirements']),2)
        self.assertEqual({r['owner_id'] for r in row['requirements']},set(self.owners.values()))
        self.assertFalse(self.hub.read()['requests'])
        premature={**self.bindings(row),'node_id':self.broadcast_node,'final_hash':'0'*64}
        self.assertEqual(self.call(self.uri+'/send',premature)[0],409)
        first,request=self.route(row,0)
        for invalid in (self.packet(row,0,self.keys[1]),self.packet(row,0,mutate=True),self.packet(row,1)):
            with self.assertRaises(ValueError):self.deliver(first,request,invalid)
        self.deliver(first,request,self.packet(row,0))
        self.deliver(first,request,self.packet(row,0))  # exact duplicate
        latest=self.call(self.uri)[1]
        self.assertEqual([r['complete'] for r in latest['requirements']],[True,False])
        self.assertIsNone(latest['signed_transaction'])
        self.assertEqual(self.call(self.uri+'/send',premature)[0],409)
        second,request=self.route(row,1)
        self.deliver(second,request,self.packet(row,1))
        latest=self.call(self.uri)[1]
        self.assertEqual(latest['state'],'signed')
        self.assertEqual([r['complete'] for r in latest['requirements']],[True,True])
        final=latest['signed_transaction']
        deadline={**premature,'final_hash':hashlib.sha256(bytes.fromhex(final)).hexdigest()}
        self.assertEqual(self.call(self.uri+'/send',premature)[0],409)
        sent=self.call(self.uri+'/send',deadline)[1]
        self.assertEqual(sent['state'],'broadcast_pending')
        self.assertEqual(self.call(self.uri+'/send',deadline)[1],sent)
        self.assertEqual(self.call(self.uri+'/send',{**deadline,'node_id':'5'*32})[0],409)
        reqid,req=next((k,v) for k,v in self.hub.read()['requests'].items() if v['kind']=='broadcast_transaction')
        with self.hub.edit() as state:
            live=state['requests'][reqid]
            self.assertFalse(deliverable(self.hub,state,live,{'automatic_broadcast_v1'}))
            self.assertTrue(deliverable(self.hub,state,live,{SEND}))
            live['delivered']=True
        from agent_transactions import verify_broadcast_result
        receipt={'request_hash':reqid,'status':'broadcast','txid':req['txid']}
        with patch.object(self.hub,'rpc',return_value='invalid'):
            with self.assertRaises(ValueError):verify_broadcast_result(self.hub,self.broadcast_node,receipt)
        with patch.object(self.hub,'rpc',return_value=final):
            verify_broadcast_result(self.hub,self.broadcast_node,receipt)
        with self.hub.edit() as state:
            self.hub.accept_result(state,self.broadcast_node,'broadcast_result',receipt)
        status=self.call(self.uri)[1]
        self.assertEqual(status['state'],'broadcast')
        self.assertEqual(status['broadcast']['txid'],req['txid'])
        self.assertEqual(self.call(self.uri+'/cancel',self.bindings(row))[0],409)
        self.assertFalse((self.gateway.root/'data/builder-workspaces.json').exists())
        self.assertFalse((self.gateway.root/'data/transactions/workflows.json').exists())

    def test_maximum_no_change_with_legacy_fee_and_prepare_cancel(self):
        self.intent['edges'][0].update(max=True,amount_sats=0)
        row=self.offer()
        self.assertEqual(len(row['resolved']['change']),1)
        self.assertEqual(row['resolved']['change'][0]['wallet_id'],self.sources[1])
        self.assertEqual(row['resolved']['edges'][0]['amount_sats'],
                         100_000-row['resolved']['wallet_fees_sats'][self.sources[0]])
        self.assertEqual(self.call(self.uri+'/cancel',self.bindings(row))[1]['state'],'cancelled')
        self.assertEqual(self.call(PATH,self.intent)[1]['state'],'cancelled')
        self.assertEqual(self.call(PATH,{**self.intent,'request_id':'9'*32})[0],200)

    def test_over_fee_or_incomplete_owner_authorization_refused(self):
        self.assertEqual(self.call(PATH,{**self.intent,'max_fee_sats':1})[1]['code'],'funding_plan_invalid')
        self.assertFalse(self.hub.read().get(JOBS))
        with patch('desktop_workflow_v2.same_owners',return_value=False):
            self.assertEqual(self.call(PATH,self.intent)[0],409)
        self.assertFalse(self.hub.read().get(JOBS))

    def test_vault_multisig_requires_two_distinct_verified_keys(self):
        from vendor.embit.descriptor import Descriptor
        from vendor.embit.script import Script
        from vendor.embit.compact import to_bytes
        from multisig_psbt import witness_policy

        keys=[ec.PrivateKey(bytes([n])*32) for n in (41,42)]
        pubs=','.join(k.get_public_key().sec().hex() for k in keys)
        policy=Descriptor.from_string('wsh(and_v(v:after(321),multi(2,'+pubs+')))')
        witness=policy.witness_script().data
        self.assertEqual(witness_policy(witness)['height'],321)
        spk=policy.script_pubkey()
        previous=Transaction(version=2,vin=[TransactionInput(bytes([44])*32,0)],
                             vout=[TransactionOutput(100_000,spk)])
        self.coins[self.sources[0]]=[{'txid':previous.txid().hex(),'vout':0,'value':100_000,
            'script':spk.data.hex(),'raw_tx':previous.serialize().hex(),'witness':True,
            'weight':164+2+2*74+len(to_bytes(len(witness)))+len(witness),'height':321,
            'psbt_fields':{'05':witness.hex()}}]
        cosigner={'id':'9'*32,'signer_id':'3'*64,'hostname':'Fixture cosigner','wallet':'fixture vault'}
        with patch('desktop_workflow_v2.live_signers',side_effect=lambda hub,w:
                   [self.signers[0],cosigner] if w==self.sources[0] else [self.signers[1]]):
            row=self.offer()
            self.assertEqual(decode(row['psbt'].encode())['tx'].locktime,321)
            self.assertEqual(row['requirements'][0]['required'],2)
            for i,signer in enumerate([self.signers[0],cosigner]):
                value={**self.bindings(row),'wallet_id':self.sources[0],'node_id':signer['id'],
                       'signer_id':signer['signer_id']}
                status,response=self.call(self.uri+'/sign',value)
                self.assertEqual(status,200,response)
                ident,request=next((key,revision) for key,revision in self.hub.read()['requests'].items()
                                   if revision['signer_id']==signer['signer_id'])
                with self.hub.edit() as state:
                    state['requests'][ident]['delivered']=True
                doc=decode(row['psbt'].encode())
                pub=keys[i].get_public_key()
                sighash=doc['tx'].sighash_segwit(0,Script(witness),100_000)
                doc['inputs'][0][b'\x02'+pub.sec()]=keys[i].sign(sighash).serialize()+b'\x01'
                self.deliver(ident,request,base64.b64encode(serialize(doc)).decode())
                actual=self.call(self.uri)[1]['requirements'][0]
                self.assertEqual(actual['received'],i+1)
                self.assertEqual(actual['complete'],i==1)

    def test_settled_capacity_preserves_replay_tombstone(self):
        row=self.offer()
        self.call(self.uri+'/cancel',self.bindings(row))
        import time
        with self.hub.edit() as state:
            next(iter(state[JOBS].values()))['finished_at']=time.time()-7200
        with patch('desktop_workflow_v2.MAX_JOBS',1):
            self.assertEqual(self.call(PATH,{**self.intent,'request_id':'9'*32})[0],200)
        self.assertEqual(self.call(self.uri)[0],410)
        self.assertEqual(self.call(PATH,self.intent)[0],410)
        self.assertEqual(self.call(PATH,{**self.intent,'max_fee_sats':3999})[0],409)

    def test_broadcast_candidates_need_all_public_monitors(self):
        selected='c'*32
        self.hub.caps[selected]={SEND}
        self.hub.inventories[selected]={'loaded_complete':True,'wallets':[{'id':'b'*64}]}
        with patch.object(self.hub.registry,'presence',return_value={'nodes':[{
                'id':selected,'hostname':'Synthetic Send','rpc_ready':True,'blockchain':{'state':'ready'}}]}):
            self.assertEqual(live_broadcasters(self.hub,{'owners':self.owners}),[])
            self.hub.inventories[selected]['wallets'].append({'id':'c'*64,'private_keys_enabled':False})
            self.assertEqual(live_broadcasters(self.hub,{'owners':self.owners}),
                             [{'node_id':selected,'hostname':'Synthetic Send'}])
