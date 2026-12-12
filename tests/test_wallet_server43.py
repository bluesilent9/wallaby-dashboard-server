"""Let a distinct ordinary Core node broadcast a verified Desktop transaction."""
from unittest.mock import patch

from agent_hub import digest
from agent_protocol import MINIMUM
from desktop_workflow_v2 import AUTO_SEND, ORDINARY_BROADCAST, ORDINARY_FINAL_HASH, RAW_BROADCAST, SEND, SIGN, live_broadcasters
from node_health import classify
from signed_psbt import final_transaction
from test_wallet_server42 import AutomaticSend
from vendor.embit.transaction import Transaction


class OrdinaryBroadcaster(AutomaticSend):
    def setUp(self):
        super().setUp()
        import desktop_workflow_v2
        legacy_fixture=desktop_workflow_v2.live_broadcasters
        self.enterContext(patch('desktop_workflow_v2.live_broadcasters',
                                side_effect=lambda h,r,cap=SEND: live_broadcasters(h,r,cap)
                                if cap==AUTO_SEND else legacy_fixture(h,r)))

    def ordinary_node(self, suffix='29', methods=('getblockchaininfo','getrawtransaction'), health=True):
        node=self.registry.register('02:00:00:00:00:'+suffix,'ordinary-'+suffix,
                                   {'version':1,'methods':list(methods)},MINIMUM)
        if health:
            self.registry.health.values[node['connection_token']]=classify({
                'chain':'main','blocks':1000,'headers':1000,'initialblockdownload':False})
        self.exchange(node,{ORDINARY_BROADCAST})
        return node

    def assert_ordinary_envelope(self, proposal, reviewed):
        self.assertEqual(set(proposal),{'kind','request_id','chain','psbt','txid'})
        self.assertEqual(proposal['kind'],'broadcast_transaction')
        tx=final_transaction(proposal['psbt'])
        self.assertEqual(tx.serialize().hex(),reviewed['signed_transaction'])
        self.assertEqual(tx.txid().hex(),proposal['txid'])

    def test_distinct_walletless_ordinary_node_can_submit_and_verify(self):
        node=self.ordinary_node()
        node_id=node['node_id']
        self.assertNotIn(node_id,self.hub.inventories)
        self.assertEqual(self.hub.caps[node_id],{ORDINARY_BROADCAST})
        self.assertNotIn(node_id,{s['id'] for s in self.signers})
        self.assertNotIn(SIGN,self.hub.caps[node_id])
        self.assertNotIn(AUTO_SEND,self.hub.caps[node_id])
        self.assertEqual(self.call(self.nodes_uri,session=self.other)[0],404)
        signed=self.completed_review()
        self.assertEqual(self.call(self.nodes_uri),(200,{'version':1,'nodes':[
            {'node_id':node_id,'hostname':'ordinary-29'}]}))
        self.assertFalse(self.hub.read()['requests'].keys() - set(
            next(iter(self.hub.read()['desktop_workflows_v2'].values()))['routes']))
        self.assertFalse(any(p['kind']=='broadcast_transaction'
                             for p in self.exchange(node,{ORDINARY_BROADCAST})['proposals']))
        value=self.body(signed,node)
        status,result=self.call(self.auto_uri,value)
        self.assertEqual((status,result['state']),(200,'broadcast_pending'))
        request=next(r for r in self.hub.read()['requests'].values() if ORDINARY_FINAL_HASH in r)
        self.assertNotIn('job_id',request)
        self.assertEqual(request[ORDINARY_FINAL_HASH],value['final_hash'])
        self.assertFalse(request.get('delivered'))
        self.assertFalse(any(p['kind'] in (RAW_BROADCAST,'broadcast_transaction')
                             for p in self.exchange(node,{AUTO_SEND})['proposals']))
        other=self.ordinary_node('30')
        others=self.exchange(other,{ORDINARY_BROADCAST})['proposals']
        self.assertFalse(any(p['kind']=='broadcast_transaction' for p in others))
        queued=self.exchange(node,{ORDINARY_BROADCAST})['proposals']
        proposal=next(p for p in queued if p['kind']=='broadcast_transaction')
        self.assert_ordinary_envelope(proposal,signed)
        receipt=self.outbox(proposal,proposal['txid'])
        with patch.object(self.hub,'rpc',side_effect=AssertionError('wrong node queried')):
            with self.assertRaises(ValueError):
                self.exchange(other,{ORDINARY_BROADCAST},receipt)
        self.assertEqual(self.call(self.auto_uri,value)[0],200)
        self.assertFalse(any(p['kind']=='broadcast_transaction'
                             for p in self.exchange(node,{ORDINARY_BROADCAST})['proposals']))
        unsigned=Transaction.parse(bytes.fromhex(signed['signed_transaction']))
        unsigned.vin[0].witness.items[0]=b'tampered'
        self.assertEqual(unsigned.txid().hex(),proposal['txid'])
        for result_bytes in (None,unsigned.serialize().hex()):
            with patch.object(self.hub,'rpc',return_value=result_bytes):
                with self.assertRaises(ValueError):
                    self.exchange(node,{ORDINARY_BROADCAST},receipt)
            self.assertIsNone(self.call(self.uri)[1]['broadcast']['txid'])
        with patch.object(self.hub,'rpc',return_value=signed['signed_transaction']) as core:
            self.assertIn(receipt['id'],self.exchange(node,{ORDINARY_BROADCAST},receipt)['accepted'])
            core.assert_called_once_with(node_id,'getrawtransaction',[proposal['txid'],False])
        self.assertEqual(self.call(self.uri)[1]['broadcast']['txid'],proposal['txid'])
        self.assertFalse((self.gateway.root/'data/builder-workspaces.json').exists())
        self.assertFalse((self.gateway.root/'data/transactions/workflows.json').exists())

    def test_ordinary_requires_online_mainnet_and_readback(self):
        healthy=self.ordinary_node()
        offline=self.ordinary_node('30')
        self.registry.heartbeat(offline['connection_token'],disconnect=True)
        unreadable=self.ordinary_node('31',methods=('getblockchaininfo',))
        checking=self.ordinary_node('32',health=False)
        wrong_chain=self.ordinary_node('33')
        self.registry.health.values[wrong_chain['connection_token']]['chain']='regtest'
        signed=self.completed_review()
        _, view=self.call(self.nodes_uri)
        self.assertEqual(view['nodes'],[{'node_id':healthy['node_id'],'hostname':'ordinary-29'}])
        for node in (offline,unreadable,checking,wrong_chain):
            status,row=self.call(self.auto_uri,self.body(signed,node))
            self.assertEqual((status,row['code']),(409,'broadcaster_unavailable'))

    def test_ordinary_ambiguous_error_never_rebroadcasts_or_exposes_txid(self):
        node=self.ordinary_node()
        signed=self.completed_review()
        body=self.body(signed,node)
        self.assertEqual(self.call(self.auto_uri,body)[0],200)
        proposal=next(p for p in self.exchange(node,{ORDINARY_BROADCAST})['proposals']
                      if p['kind']=='broadcast_transaction')
        item={'kind':'broadcast_result','payload':{'request_hash':digest(proposal),
              'status':'error','txid':proposal['txid'],'message':'Fixture unknown status.'}}
        with patch.object(self.hub,'rpc',side_effect=AssertionError('claimed error cannot prove broadcast')):
            self.assertIn(digest(item),self.exchange(node,{ORDINARY_BROADCAST},{'id':digest(item),**item})['accepted'])
        self.assertEqual(self.call(self.auto_uri,body)[1]['state'],'broadcast_refused')
        self.assertIsNone(self.call(self.uri)[1]['broadcast']['txid'])
        self.assertFalse(any(p['kind']=='broadcast_transaction'
                             for p in self.exchange(node,{ORDINARY_BROADCAST})['proposals']))

    def test_signer_can_also_broadcast_with_ordinary_transport_while_behind(self):
        node=self.ordinary_node()
        self.signers[0]['id']=node['node_id']
        signed=self.completed_review()
        self.registry.health.values[node['connection_token']]=classify({
            'chain':'main','blocks':990,'headers':1000,'initialblockdownload':True})
        self.assertIn(node['node_id'],[r['node_id'] for r in self.call(self.nodes_uri)[1]['nodes']])
        self.assertEqual(self.call(self.auto_uri,self.body(signed,node))[0],200)
        proposal=next(p for p in self.exchange(node,{ORDINARY_BROADCAST})['proposals']
                      if p['kind']=='broadcast_transaction')
        self.assert_ordinary_envelope(proposal,signed)
        receipt=self.outbox(proposal,proposal['txid'])
        with patch.object(self.hub,'rpc',return_value=signed['signed_transaction']):
            self.assertIn(receipt['id'],self.exchange(node,{ORDINARY_BROADCAST},receipt)['accepted'])
        self.assertEqual(self.call(self.uri)[1]['broadcast']['txid'],proposal['txid'])

    def test_raw_node_needs_fresh_connected_mainnet_and_ready_chain(self):
        node=self.node('29',AUTO_SEND)
        self.hub.inventories[node['node_id']]={'complete':True,'wallets':[{'id':'b'*64},{'id':'c'*64}]}
        signed=self.completed_review()
        self.assertEqual(len(self.call(self.nodes_uri)[1]['nodes']),1)
        blockchain=self.registry.health.values[node['connection_token']]
        blockchain['chain']='regtest'
        self.assertEqual(self.call(self.nodes_uri)[1]['nodes'],[])
        blockchain.update(chain='main',state='downloading')
        self.assertEqual(self.call(self.nodes_uri)[1]['nodes'],[])
        self.assertEqual(self.call(self.auto_uri,self.body(signed,node))[1]['code'],'broadcaster_unavailable')
        blockchain['state']='ready'
        self.assertEqual(self.call(self.auto_uri,self.body(signed,node))[0],200)
        blockchain['state']='downloading'
        self.assertFalse(any(p['kind']==RAW_BROADCAST for p in self.exchange(node,{AUTO_SEND})['proposals']))
        blockchain['state']='ready'
        self.assertTrue(any(p['kind']==RAW_BROADCAST for p in self.exchange(node,{AUTO_SEND})['proposals']))
