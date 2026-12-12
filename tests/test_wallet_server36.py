"""Synthetic Desktop preparation tests. No Agent connection or broadcast."""
import base64
import copy
import hashlib
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from unittest.mock import patch

from desktop_preparation import PATH, canonical, build, validate
from launch_wallaby_wallet_server import create_server
from desktop_template_vault import current_binding
from password_auth import SUITE
from preferences import FamilyStore
from signed_psbt import decode, serialize
from vendor.embit import ec
from vendor.embit.script import Script, p2wpkh, p2pkh
from vendor.embit.transaction import Transaction, TransactionInput, TransactionOutput


class PreparationHTTP(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root=root
        config=root/'config.cfg'
        family=FamilyStore(config)
        family.save_user('Synthetic One','green',revision=0)
        users=family.save_user('Synthetic Two','blue',revision=1)['users']
        self.server,pool=create_server(root/'sessions',0,config,ipv6=False)
        self.hub=pool.nodes.hub
        self.pool=pool
        pool.nodes.health.closed=True
        thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        state={'version':1,'setup':'fixture-setup','server_id':'a'*64,
               'users':{u['id']:{'suite':SUITE,'record':'fixture-record'} for u in users}}
        pool.auth.save(state)
        sessions=[]
        for user in users:
            s=pool.create()
            uid=user['id']
            s.user_id=uid
            s.password_authenticated=True
            pool.auth.admit_login(s.token,uid)
            pool.auth.logins[s.token].update(binding=current_binding(state,uid),proved_at=time.monotonic())
            sessions.append(s)
        self.owner,self.other=sessions
        self.key=ec.PrivateKey(bytes.fromhex('11'*32))
        self.script=p2wpkh(self.key.get_public_key())
        prev=Transaction(version=2,vin=[TransactionInput(bytes.fromhex('22'*32),0)],
                         vout=[TransactionOutput(100_000,self.script)])
        self.intent={'request_id':'a'*32,'network':'main','wallet_id':'["descriptor","'+'b'*64+'"]',
                     'inputs':[{'txid':prev.txid().hex(),'vout':0}],
                     'payments':[{'script':'0014'+'ab'*20,'sats':99_600}],
                     'change':None,'fee_sats':400}
        self.coins=[dict(self.intent['inputs'][0],raw=prev.serialize(),value=100_000)]
        self.funding_patch=patch('desktop_preparation.funding',side_effect=lambda session,intent:(intent,self.coins))
        self.funding=self.funding_patch.start()
        self.addCleanup(self.funding_patch.stop)
        self.agent={'id':'c'*32,'signer_id':'d'*64,'hostname':'synthetic-agent','wallet':'synthetic'}
        self.signers_patch=patch('desktop_preparation.signers',return_value=[self.agent])
        self.signers_patch.start()
        self.addCleanup(self.signers_patch.stop)

    def call(self,path,value=None,session=True,headers=None):
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        token=self.owner.token if session is True else session.token if session else None
        h={'Content-Type':'application/json'}
        if token:h['X-Session-Token']=token
        h.update(headers or {})
        try:
            c.request('GET' if value is None else 'POST',path,None if value is None else json.dumps(value),h)
            result=c.getresponse()
            self.assertEqual(result.getheader('Cache-Control'),'no-store')
            return result.status,json.loads(result.read())
        finally:c.close()

    def offer(self):
        status,row=self.call(PATH,self.intent)
        self.assertEqual(status,200,row)
        return row

    def sign_request(self,row):
        return {'intent_hash':row['intent_hash'],'transaction_hash':row['transaction_hash'],
                'node_id':self.agent['id'],'signer_id':self.agent['signer_id']}

    def test_prepare_retry_scope_cancel_and_legacy_separation(self):
        self.assertEqual(self.call(PATH,self.intent,False)[0],403)
        self.assertEqual(self.call(PATH,self.intent,headers={'Origin':'https://example.invalid'})[0],403)
        row=self.offer()
        self.assertEqual(row['state'],'prepared')
        self.assertEqual(row['intent_hash'],hashlib.sha256(canonical(self.intent)).hexdigest())
        document=decode(row['psbt'].encode())
        self.assertEqual(row['transaction_hash'],hashlib.sha256(document['global'][b'\0']).hexdigest())
        self.assertEqual(self.call(PATH,self.intent),(200,row))
        self.assertEqual(self.funding.call_count,1)
        uri=PATH+'/'+self.intent['request_id']
        self.assertEqual(self.call(uri,session=self.other)[0],404)
        self.assertEqual(self.call(PATH,{**self.intent,'fee_sats':777})[0],409)
        self.assertEqual(self.call(PATH,{**self.intent,'template':'private name'})[0],400)
        self.assertFalse(self.hub.read()['requests'])
        # Exercise legacy workspace in both directions after Desktop preparation.
        from builder_workspace import BuilderWorkspace
        store=BuilderWorkspace(self.owner.preferences_path)
        old=store.start(self.owner.user_id,'transaction')
        before=store.read()
        keys={k:row[k] for k in ('intent_hash','transaction_hash')}
        self.assertEqual(self.call(uri+'/cancel',keys)[1]['state'],'cancelled')
        self.assertEqual(self.call(uri+'/cancel',keys)[1]['state'],'cancelled')
        self.assertEqual(self.call(uri+'/sign',self.sign_request(row))[0],409)
        self.assertEqual(self.call(PATH,self.intent)[1]['state'],'cancelled')
        self.assertEqual(store.read(),before)
        self.assertFalse((self.root/'data/transactions/workflows.json').exists())
        store.save(self.owner.user_id,'transaction',{'id':old['id'],'revision':old['revision'],
            'draft':{'draftId':'synthetic-web','nodes':[{'id':'network-fee','x':0,'y':0}],'edges':[]}})
        self.assertEqual(self.call(uri)[1]['state'],'cancelled')

    def test_pinned_agent_result_rejects_tampering_and_duplicates(self):
        row=self.offer()
        uri=PATH+'/'+self.intent['request_id']
        binding=self.sign_request(row)
        self.assertEqual(self.call(uri+'/sign',{**binding,'transaction_hash':'e'*64})[0],409)
        self.assertEqual(self.call(uri+'/sign',binding)[1]['state'],'awaiting_signature')
        self.assertEqual(self.call(uri+'/sign',binding)[1]['state'],'awaiting_signature')
        self.assertEqual(len(self.hub.read()['requests']),1)
        ident=next(iter(self.hub.read()['requests']))
        def deliver(document):
            with self.hub.edit() as state:
                self.hub.accept_result(state,self.agent['id'],'partial_sign_result',
                    {'request_hash':ident,'status':'signed','psbt':base64.b64encode(serialize(document)).decode()})
        document=decode(row['psbt'].encode())
        with self.assertRaises(ValueError):deliver(document)
        # Create a synthetic signature in memory. This does not contact a node.
        altered=copy.deepcopy(document)
        altered['tx'].vout[0].value-=1
        altered['global'][b'\0']=altered['tx'].serialize()
        with self.assertRaises(ValueError):deliver(altered)
        pub=self.key.get_public_key()
        digest=document['tx'].sighash_segwit(0,p2pkh(pub),100_000)
        document['inputs'][0][b'\x02'+pub.sec()]=self.key.sign(digest).serialize()+b'\x01'
        deliver(document)
        deliver(document)
        signed=self.call(uri)[1]
        self.assertEqual(signed['state'],'signed')
        self.assertTrue(signed['signed_transaction'])
        self.assertEqual(decode(signed['signed_psbt'].encode())['global'][b'\0'],document['global'][b'\0'])
        self.assertFalse(any(r['kind']=='broadcast_transaction' for r in self.hub.read()['requests'].values()))
        self.assertEqual(self.call(uri+'/broadcast',binding)[0],404)

    def test_unsupported_body_and_missing_live_facts_fail_closed(self):
        for bad in ({'fee_sats':True},{'network':'test'},{'payments':[{'script':'0020'+'ab'*32,'sats':20_000}]}):
            self.assertEqual(self.call(PATH,{**self.intent,**bad})[0],400)
        self.funding.side_effect=ValueError('No independent wallet facts')
        self.assertEqual(self.call(PATH,self.intent)[0],400)
        self.assertFalse(self.hub.read().get('desktop_preparations'))

    def test_cancel_drains_late_result(self):
        row=self.offer()
        uri=PATH+'/'+self.intent['request_id']
        binding=self.sign_request(row)
        self.call(uri+'/sign',binding)
        self.call(uri+'/cancel',{k:binding[k] for k in ('intent_hash','transaction_hash')})
        ident,record=next(iter(self.hub.read()['requests'].items()))
        self.assertEqual(record['state'],'cancelled')
        with self.hub.edit() as state:
            self.hub.accept_result(state,self.agent['id'],'partial_sign_result',
               {'request_hash':ident,'status':'signed','psbt':'not a signature'})
        self.assertEqual(self.call(uri)[1]['state'],'cancelled')
        self.assertIsNone(self.call(uri)[1]['signed_psbt'])

    def test_node_less_desktop_can_request_provisional_selection(self):
        # Only the remote Server's registered Core adapter is stubbed.
        self.funding_patch.stop()
        core=Mock()
        prev=Transaction.parse(self.coins[0]['raw'])
        core.wallet_unspent.return_value=[{**self.intent['inputs'][0],'confirmations':3,
            'amount':'0.001','scriptPubKey':self.script.data.hex(),'safe':True,'solvable':True}]
        core.transaction.return_value=prev
        core.hints={}
        descriptor='b'*64
        wallet={'id':descriptor,'raw':{'descriptors':[{'desc':'wpkh(synthetic)'}]},'node_sources':[]}
        store=FamilyStore(self.owner.preferences_path).snapshot()
        store['ownership']=[{'id':self.intent['wallet_id'],'confirmed':True,'owner_id':self.owner.user_id,
                             'kind':'descriptor','source':descriptor}]
        intent={**self.intent,'inputs':None,'change':'auto'}
        with patch('node_chain.NodeChain',return_value=core), patch('descriptor_store.DescriptorStore.read',return_value={'wallets':[wallet]}), patch('preferences.FamilyStore.snapshot',return_value=store), patch('wallet_lifecycle.extinct_ids',return_value=set()), patch.object(self.pool.nodes,'ready_for_builders',return_value=True):
            status,result=self.call(PATH,intent)
            self.assertEqual(status,200,result)
            self.assertEqual(result['resolved'],{'inputs':self.intent['inputs'],'change':None})
            self.assertEqual(result['state'],'prepared')
            self.assertFalse(self.hub.read()['requests'])
            core.wallet_unspent.return_value=[]
            self.assertEqual(self.call(PATH,{**intent,'request_id':'f'*32})[0],400)

    def test_legacy_signer_capability_cannot_receive_extended_proposal(self):
        self.signers_patch.stop()
        from desktop_preparation import signers
        self.hub.caps[self.agent['id']]={'partial_signing'}
        with patch('agent_transactions.eligible',return_value=[] ) as listed:
            self.assertEqual(signers(self.hub,{'intent':self.intent}),[])
            self.assertEqual(listed.call_args.kwargs['capability'],'desktop_preparation_sign_v1')

    def test_unsupported_routes_and_body_size_limit(self):
        self.assertEqual(self.call('/api/client/v2/transaction-preparation',None)[0],404)
        self.assertEqual(self.call(PATH,{**self.intent,'padding':'x'*17_000})[0],413)
        self.assertEqual(self.call(PATH,self.intent,headers={'Content-Type':'text/plain'})[0],400)
        self.assertFalse(self.hub.read().get('desktop_preparations'))

    def test_portable_profile_cannot_replay_or_deliver_desktop_request(self):
        from profile_archive import ProfileArchive
        row=self.offer()
        uri=PATH+'/'+self.intent['request_id']
        self.call(uri+'/sign',self.sign_request(row))
        archive=ProfileArchive(self.owner.preferences_path)
        backup=archive.save()
        with tempfile.TemporaryDirectory() as destination:
            root=Path(destination)
            config=root/'config.cfg'
            FamilyStore(config)
            ProfileArchive(config).load('profile.7z',backup)
            restored=json.loads((root/'data/agent-hub.json').read_text())
            self.assertFalse(restored.get('desktop_preparations'))
            self.assertFalse(restored['requests'])
        archive.load('profile.7z',backup)
        self.assertFalse(self.hub.read()['requests'])
        self.assertEqual(self.call(uri)[1]['state'],'cancelled')
        self.assertEqual(self.call(PATH,self.intent)[1]['state'],'cancelled')
