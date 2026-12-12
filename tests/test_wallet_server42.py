"""Isolated tests for one-click Desktop Send with synthetic signed transactions."""
import hashlib
import http.client
import json
from concurrent.futures import ThreadPoolExecutor
from time import time
from unittest.mock import patch

from agent_hub import digest
from agent_protocol import MINIMUM
from desktop_workflow_v2 import AUTO_SEND, RAW_BROADCAST, SEND, JOBS, live_broadcasters
from nodes import create_agent_server
from test_wallet_server37 import Payday
from vendor.embit.transaction import Transaction


class AutomaticSend(Payday):
    def setUp(self):
        super().setUp()
        self.auto_uri = self.uri + '/send-automatic'
        self.nodes_uri = self.uri + '/automatic-broadcast-nodes'
        self.registry = self.hub.registry
        self.agent_server = create_agent_server(self.registry, 0, ipv6=False)
        self.agent_server.start()
        self.addCleanup(self.agent_server.close)

    def node(self, suffix, capability):
        from node_health import classify
        node = self.registry.register('02:00:00:00:00:' + suffix, 'fixture-' + suffix,
                                      {'version': 1, 'methods': ['getrawtransaction','getblockchaininfo']}, MINIMUM)
        self.registry.health.values[node['connection_token']]=classify({
            'chain':'main','blocks':1000,'headers':1000,'initialblockdownload':False})
        self.hub.caps[node['node_id']] = {capability}
        return node

    def exchange(self, node, caps, *items):
        connection = http.client.HTTPConnection('127.0.0.1', self.agent_server.server_port, timeout=5)
        try:
            connection.request('POST','/agent/v2/exchange',json.dumps({
                'version': 1, 'known_vaults': [], 'outbox': list(items),
                'capabilities': list(caps),
            }), {'Content-Type':'application/json', 'X-Wallaby-Agent':'1',
                 'X-Wallaby-Agent-Version':MINIMUM,'Authorization':'Bearer '+node['connection_token']})
            response = connection.getresponse()
            result = json.loads(response.read())
            if response.status==400:
                raise ValueError('Agent exchange rejected the fixture response.')
            self.assertEqual(response.status,200,result)
            return result
        finally:
            connection.close()

    def completed_review(self):
        row = self.offer()
        for index in range(2):
            route, request = self.route(row, index)
            self.deliver(route, request, self.packet(row, index))
        signed = self.call(self.uri)[1]
        self.assertEqual(signed['state'], 'signed')
        self.assertFalse(any(request['kind'] in (RAW_BROADCAST, 'broadcast_transaction')
                             for request in self.hub.read()['requests'].values()))
        return signed

    @staticmethod
    def body(row, node):
        return {'intent_hash': row['intent_hash'], 'transaction_hash': row['transaction_hash'],
                'final_hash': hashlib.sha256(bytes.fromhex(row['signed_transaction'])).hexdigest(),
                'node_id': node['node_id']}

    @staticmethod
    def outbox(proposal, txid):
        item = {'kind': 'broadcast_result',
                'payload': {'request_hash': digest(proposal), 'status': 'broadcast', 'txid': txid}}
        return {**item, 'id': digest(item)}

    def test_raw_bound_one_handoff_and_exact_witness_receipt(self):
        node = self.node('12', AUTO_SEND)
        other = self.node('13', AUTO_SEND)
        row = self.completed_review()
        with patch('desktop_workflow_v2.live_broadcasters',return_value=[{'node_id': node['node_id'], 'hostname': 'Fixture', 'transport': AUTO_SEND}]):
            value = self.body(row, node)
            self.assertEqual(self.call(self.auto_uri, value, session=False)[0], 403)
            self.assertEqual(self.call(self.auto_uri, value, session=self.other)[0], 404)
            self.assertEqual(self.call(self.auto_uri + '?bypass=1', value)[0], 400)
            self.assertEqual(self.call(self.nodes_uri, {})[0], 405)
            self.assertEqual(self.call(self.auto_uri, {**value, 'final_hash': '1'*64})[0], 409)
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _: self.call(self.auto_uri, value), range(2)))
            self.assertEqual(results[0], results[1])
            self.assertEqual(results[0][0], 200)
            self.assertEqual(results[0][1]['state'], 'broadcast_pending')
            self.assertEqual(self.call(self.uri + '/send', value)[1]['code'], 'broadcast_mode_conflict')
            self.assertEqual(self.call(self.auto_uri, {**value, 'node_id': other['node_id']})[1]['code'],
                             'broadcast_route_conflict')
        requests = [route for route in self.hub.read()['requests'].values() if route['kind'] == RAW_BROADCAST]
        self.assertEqual(len(requests), 1)
        proposal = requests[0]['proposal']
        self.assertEqual(set(proposal), {'kind','request_id','chain','node_id','raw_tx','txid','desktop_workflow'})
        self.assertEqual(proposal['raw_tx'], row['signed_transaction'])
        self.assertEqual(proposal['desktop_workflow']['final_hash'], value['final_hash'])
        self.assertEqual(proposal['node_id'], node['node_id'])
        self.assertEqual(proposal['desktop_workflow']['transaction_hash'], value['transaction_hash'])
        receipt = self.outbox(proposal, proposal['txid'])
        with patch.object(self.hub,'rpc',side_effect=AssertionError('premature Core call')):
            with self.assertRaises(ValueError):
                self.exchange(node, {AUTO_SEND}, receipt)
        self.assertFalse(any(p['kind'] == RAW_BROADCAST for p in self.exchange(node, {SEND})['proposals']))
        self.assertFalse(any(p['kind'] == RAW_BROADCAST for p in self.exchange(other, {AUTO_SEND})['proposals']))
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: self.exchange(node, {AUTO_SEND}), range(2)))
        handoffs = [p for reply in responses for p in reply['proposals'] if p['kind'] == RAW_BROADCAST]
        self.assertEqual(handoffs, [proposal])
        self.assertIsNone(self.call(self.uri)[1]['broadcast']['txid'])
        with patch.object(self.hub,'rpc',side_effect=AssertionError('wrong node must not query Core')):
            with self.assertRaises(ValueError):
                self.exchange(other, {AUTO_SEND}, receipt)
        tx = Transaction.parse(bytes.fromhex(proposal['raw_tx']))
        tx.vin[0].witness.items[0] = b'altered witness'
        self.assertEqual(tx.txid().hex(), proposal['txid'])
        with patch.object(self.hub,'rpc',return_value=tx.serialize().hex()):
            with self.assertRaises(ValueError):
                self.exchange(node, {AUTO_SEND}, receipt)
        self.assertIsNone(self.call(self.uri)[1]['broadcast']['txid'])
        with patch.object(self.hub,'rpc',return_value=proposal['raw_tx']) as core:
            self.assertIn(receipt['id'], self.exchange(node, {AUTO_SEND}, receipt)['accepted'])
            core.assert_called_once_with(node['node_id'],'getrawtransaction',[proposal['txid'],False])
        with patch.object(self.hub,'rpc',side_effect=AssertionError('duplicate confirmed receipt re-read Core')):
            self.assertIn(receipt['id'], self.exchange(node, {AUTO_SEND}, receipt)['accepted'])
        self.assertEqual(self.call(self.uri)[1]['broadcast']['txid'], proposal['txid'])
        self.assertFalse((self.gateway.root/'data/builder-workspaces.json').exists())

    def test_discovery_requires_capability_monitors_and_current_owner(self):
        supported = self.node('12', AUTO_SEND)
        manual = self.node('13', SEND)
        nodes = [dict(id=n['node_id'],hostname='Fixture',rpc_ready=True,connected=True,
                      rpc_methods=['getrawtransaction'],blockchain={'state':'ready','chain':'main'})
                 for n in (supported,manual)]
        raw_ids = ['b'*64, 'c'*64]
        for node in nodes:
            self.hub.inventories[node['id']] = {'complete':True,'wallets':[{'id': ident} for ident in raw_ids]}
        row = self.offer()
        self.assertEqual(self.call(self.nodes_uri)[1]['nodes'], [])
        for i in range(2):
            route, req = self.route(row, i)
            self.deliver(route, req, self.packet(row, i))
        signed = self.call(self.uri)[1]
        with patch('desktop_workflow_v2.live_broadcasters',side_effect=live_broadcasters),                 patch.object(self.registry,'presence',return_value={'nodes':nodes}):
            self.assertEqual(self.call(self.nodes_uri)[1]['nodes'], [{'node_id':supported['node_id'],'hostname':'Fixture'}])
            status, result = self.call(self.auto_uri,self.body(signed,manual))
            self.assertEqual((status,result['code']),(409,'broadcaster_unavailable'))
            self.hub.inventories[supported['node_id']]['wallets'][0]['scanning'] = True
            self.assertEqual(self.call(self.nodes_uri)[1]['nodes'], [])
            self.hub.inventories[supported['node_id']]['wallets'][0]['scanning'] = False
            with patch('desktop_workflow_v2.same_owners',return_value=False):
                self.assertEqual(self.call(self.nodes_uri)[1]['nodes'], [])
                self.assertEqual(self.call(self.auto_uri,self.body(signed,supported))[1]['code'],'ownership_changed')
            nodes[0]['rpc_ready'] = False
            self.assertEqual(self.call(self.nodes_uri)[1]['nodes'], [])

    def test_lost_handoff_is_not_reissued_and_expired_undelivered_is_refused(self):
        node = self.node('12', AUTO_SEND)
        signed = self.completed_review()
        with patch('desktop_workflow_v2.live_broadcasters',return_value=[{'node_id':node['node_id'], 'transport':AUTO_SEND}]):
            value = self.body(signed,node)
            self.assertEqual(self.call(self.auto_uri,value)[0],200)
            response = self.exchange(node,{AUTO_SEND})
            self.assertTrue(any(p['kind']==RAW_BROADCAST for p in response['proposals']))
            self.registry.heartbeat(node['connection_token'],disconnect=True)
            reconnect = self.node('12', AUTO_SEND)
            self.assertFalse(any(p['kind']==RAW_BROADCAST for p in self.exchange(reconnect,{AUTO_SEND})['proposals']))
            self.assertEqual(self.call(self.auto_uri,value)[1]['state'],'broadcast_pending')
        self.assertEqual(self.call(self.uri+'/cancel',self.bindings(signed))[1]['code'],'cancel_unavailable')

    def test_undelivered_deadline_requires_new_review_not_retry(self):
        node = self.node('12', AUTO_SEND)
        signed = self.completed_review()
        with patch('desktop_workflow_v2.live_broadcasters',return_value=[{'node_id':node['node_id'], 'transport':AUTO_SEND}]):
            value = self.body(signed,node)
            self.assertEqual(self.call(self.auto_uri,value)[0],200)
            with self.hub.edit() as state:
                next(iter(state[JOBS].values()))['broadcast']['deliver_by'] = time()-1
            self.assertEqual(self.call(self.uri)[1]['state'],'broadcast_refused')
            self.assertFalse(any(p['kind']==RAW_BROADCAST for p in self.exchange(node,{AUTO_SEND})['proposals']))
            self.assertEqual(self.call(self.auto_uri,value)[1]['state'],'broadcast_refused')

    def test_unsigned_and_post_queue_ownership_change_fail_closed(self):
        node = self.node('12', AUTO_SEND)
        unsigned = self.offer()
        value = {**self.bindings(unsigned), 'final_hash': '0'*64, 'node_id': node['node_id']}
        with patch('desktop_workflow_v2.live_broadcasters',return_value=[{'node_id':node['node_id'], 'transport':AUTO_SEND}]):
            code, result = self.call(self.auto_uri,value)
            self.assertEqual((code,result['code']),(409,'send_not_ready'))
            for index in range(2):
                ident, req = self.route(unsigned,index)
                self.deliver(ident,req,self.packet(unsigned,index))
            signed = self.call(self.uri)[1]
            self.assertFalse(any(r['kind']==RAW_BROADCAST for r in self.hub.read()['requests'].values()))
            self.assertEqual(self.call(self.auto_uri,self.body(signed,node))[0],200)
        with patch('desktop_workflow_v2.same_owners',return_value=False):
            reply = self.exchange(node,{AUTO_SEND})
        self.assertFalse(any(proposal['kind']==RAW_BROADCAST for proposal in reply['proposals']))
        result = self.call(self.uri)[1]
        self.assertEqual(result['state'],'broadcast_refused')
        self.assertIsNone(result['broadcast']['txid'])

    def test_node_definitive_refusal_is_never_a_verified_receipt(self):
        node = self.node('12', AUTO_SEND)
        signed = self.completed_review()
        with patch('desktop_workflow_v2.live_broadcasters',return_value=[{'node_id':node['node_id'], 'transport':AUTO_SEND}]):
            self.assertEqual(self.call(self.auto_uri,self.body(signed,node))[0],200)
        proposal = next(p for p in self.exchange(node,{AUTO_SEND})['proposals'] if p['kind']==RAW_BROADCAST)

        def refusal(txid):
            row = {'kind':'broadcast_result','payload':{'request_hash':digest(proposal),
                   'status':'error','message':'Fixture node refused preflight.','txid':txid}}
            return {**row,'id':digest(row)}

        with patch.object(self.hub,'rpc',side_effect=AssertionError('no verification read on a refusal')):
            with self.assertRaises(ValueError):
                self.exchange(node,{AUTO_SEND},refusal('0'*64))
            exact = refusal(proposal['txid'])
            self.assertIn(exact['id'],self.exchange(node,{AUTO_SEND},exact)['accepted'])
        result = self.call(self.uri)[1]
        self.assertEqual(result['state'],'broadcast_refused')
        self.assertIsNone(result['broadcast']['txid'])
