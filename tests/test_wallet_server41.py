"""Pending Desktop workflow tests with isolated HTTP and synthetic signing."""
from copy import deepcopy
import hashlib
import json
from unittest.mock import patch

from desktop_template_vault import current_binding
from desktop_workflow_index import CANCEL_GROUP, PENDING
from desktop_workflow_v2 import JOBS, PATH
from test_wallet_server37 import Payday
from vendor.embit.transaction import Transaction


class WorkflowIndex(Payday):
    def selection(self, *identifiers):
        return {'confirmed': True, 'request_ids': list(identifiers)}

    def index(self, session=True):
        status, result = self.call(PENDING, session=session)
        self.assertEqual(status, 200, result)
        self.assertEqual(set(result), {'version', 'server_id', 'workflows'})
        return {row['request_id']: row for row in result['workflows']}

    def next_offer(self):
        for coins in self.coins.values():
            for coin in coins:
                tx = Transaction.parse(bytes.fromhex(coin['raw_tx']))
                tx.locktime += 1
                coin.update(txid=tx.txid().hex(), raw_tx=tx.serialize().hex())
        status, result = self.call(PATH, {**deepcopy(self.intent), 'request_id': '9'*32})
        self.assertEqual(status, 200, result)
        return result

    def queue(self, row, index):
        signer = self.signers[index]
        status, result = self.call(self.uri + '/sign', {
            **self.bindings(row), 'wallet_id': self.sources[index],
            'signer_id': signer['signer_id'], 'node_id': signer['id'],
        })
        self.assertEqual(status, 200, result)
        return self.index()[row['request_id']]['signing'][-1]['request_hash']

    def test_index_auth_scope_minimisation_and_no_writes(self):
        row = self.offer()
        self.assertEqual(self.call(PENDING, session=False)[0], 403)
        self.assertEqual(self.call(PENDING, headers={'Origin': 'https://example.invalid'})[0], 403)
        self.assertEqual(self.call(PENDING + '?id=anything')[0], 400)
        self.assertEqual(self.call(PENDING, headers={'Content-Length': '1'})[0], 400)
        self.assertEqual(self.call(PENDING, {})[0], 405)
        self.assertEqual(self.call(CANCEL_GROUP)[0], 405)
        self.assertEqual(self.index(self.other), {})
        auth = self.gateway.pool.auth
        session = self.gateway.pool.create()
        session.user_id = self.owner.user_id
        session.password_authenticated = True
        auth.admit_login(session.token, session.user_id)
        auth.logins[session.token]['binding'] = current_binding(auth.read(), session.user_id)
        before = self.hub.path.read_bytes()
        with patch.object(self.hub, 'rpc', side_effect=AssertionError('index invoked RPC')):
            self.assertEqual(self.index(), self.index(session))
        self.assertEqual(before, self.hub.path.read_bytes())
        expected = {'request_id', 'state', 'expires_utc', 'cancel_safe', 'cancellation_requested',
                    'signing', 'signing_incomplete', 'broadcast'}
        item = self.index()[row['request_id']]
        self.assertEqual(set(item), expected)
        self.assertEqual(item['state'], 'prepared')
        self.assertTrue(item['cancel_safe'])
        self.assertFalse(item['signing'])
        self.assertFalse(item['signing_incomplete'])
        self.assertNotIn(row['psbt'], json.dumps(item))
        self.assertFalse((self.gateway.root/'data/builder-workspaces.json').exists())
        self.assertEqual(self.call(CANCEL_GROUP, self.selection(row['request_id']), self.other)[0], 404)

    def test_cancel_group_atomic_idempotent_and_durable(self):
        queued = self.offer()
        route = self.queue(queued, 0)
        prepared = self.next_offer()
        ids = [queued['request_id'], prepared['request_id']]
        selection = self.selection(*ids)
        self.assertEqual(self.call(CANCEL_GROUP, self.selection(*ids, ids[0]))[0], 400)
        self.assertEqual(self.call(CANCEL_GROUP, self.selection(ids[0], '1'*32))[0], 404)
        self.assertEqual(self.call(CANCEL_GROUP + '?extra', selection)[0], 400)
        self.assertEqual(self.call(CANCEL_GROUP, {**selection, 'extra': 'x'*5000})[0], 413)
        before = self.hub.path.read_bytes()
        with patch('password_auth.durable_json', side_effect=OSError('synthetic write refusal')):
            self.assertEqual(self.call(CANCEL_GROUP, selection)[0], 503)
        self.assertEqual(before, self.hub.path.read_bytes())
        self.assertEqual(self.call(CANCEL_GROUP, selection), (200, {'version': 1, 'cancelled': ids}))
        after = self.hub.path.read_bytes()
        self.assertEqual(self.call(CANCEL_GROUP, selection), (200, {'version': 1, 'cancelled': ids}))
        self.assertEqual(after, self.hub.path.read_bytes())
        self.assertEqual(json.loads(after)['requests'][route]['state'], 'cancelled')
        self.assertEqual({item['state'] for item in self.index().values()}, {'cancelled'})
        self.assertEqual(self.call(PATH, {**self.intent, 'request_id': '8'*32})[0], 200)

    def test_handoff_and_verified_signature_block_atomic_group_cancel(self):
        offered = self.offer()
        route = self.queue(offered, 0)
        item = self.index()[offered['request_id']]
        self.assertFalse(item['signing'][0]['handed_off'])
        self.assertTrue(item['cancel_safe'])
        ident, request = self.route(offered, 0)
        self.assertEqual(ident, route)
        item = self.index()[offered['request_id']]
        self.assertTrue(item['signing'][0]['handed_off'])
        self.assertFalse(item['cancel_safe'])
        prepared = self.next_offer()
        selection = self.selection(prepared['request_id'], offered['request_id'])
        before = self.hub.path.read_bytes()
        code, result = self.call(CANCEL_GROUP, selection)
        self.assertEqual((code, result['code']), (409, 'group_cancel_unsafe'))
        self.assertEqual(before, self.hub.path.read_bytes())
        with self.assertRaises(ValueError):
            self.deliver(ident, request, self.packet(offered, 0, self.keys[1]))
        self.assertEqual(self.index()[offered['request_id']]['signing'][0]['state'], 'pending')
        self.deliver(ident, request, self.packet(offered, 0))
        item = self.index()[offered['request_id']]
        self.assertEqual(item['signing'][0]['state'], 'complete')
        self.assertEqual(item['state'], 'signing')
        self.assertEqual(self.call(CANCEL_GROUP, selection)[0], 409)

    def test_broadcast_txid_only_after_verified_receipt(self):
        from agent_hub import digest
        from agent_protocol import MINIMUM
        from workflow_diagnostics import reference
        node = self.hub.registry.register('02:00:00:00:00:24', 'synthetic-broadcaster',
                                          {'version': 1, 'methods': []}, MINIMUM)
        broadcaster = node['node_id']
        from desktop_workflow_v2 import SEND
        self.enterContext(patch('desktop_workflow_v2.live_broadcasters',return_value=[
            {'node_id': broadcaster, 'hostname': 'Fixture Send'}]))

        def exchange(items):
            return self.hub.exchange(node['connection_token'], {
                'version': 1, 'known_vaults': [], 'outbox': items,
                'capabilities': [SEND],
            }, MINIMUM)

        row = self.offer()
        for index in range(2):
            ident, req = self.route(row, index)
            self.deliver(ident, req, self.packet(row, index))
        current = self.call(self.uri)[1]
        final = current['signed_transaction']
        self.assertEqual(self.call(self.uri + '/send', {
            **self.bindings(row), 'node_id': broadcaster,
            'final_hash': hashlib.sha256(bytes.fromhex(final)).hexdigest(),
        })[0], 200)
        pending = self.index()[row['request_id']]['broadcast']
        self.assertEqual(pending, {'node_id': broadcaster, 'state': 'pending',
                                   'handed_off': False, 'txid': None})
        ident, req = next((k, r) for k, r in self.hub.read()['requests'].items()
                          if r['kind'] == 'broadcast_transaction')
        self.assertTrue(any('desktop_workflow' in proposal for proposal in exchange([])['proposals']))
        receipt = {'request_hash': ident, 'status': 'broadcast', 'txid': req['txid']}
        item = {'kind':'broadcast_result', 'payload':receipt}
        item['id'] = digest(item)
        with patch.object(self.hub, 'rpc', return_value='invalid'):
            with self.assertRaises(ValueError):
                exchange([item])
        self.assertIsNone(self.index()[row['request_id']]['broadcast']['txid'])
        with patch.object(self.hub, 'rpc', return_value=final):
            self.assertIn(item['id'], exchange([item])['accepted'])
        diagnostics = self.hub.registry.diagnostic_log.text()
        for label in ('broadcast_queued', 'broadcast_result_rejected', 'broadcast_result_accepted'):
            line = next(value for value in diagnostics.splitlines() if ' · ' + label + ' · ' in value)
            self.assertIn('approval_ref=' + reference('approval', ident), line)
            self.assertIn('workflow_ref=' + reference('workflow', row['request_id']), line)
        for forbidden in (req['txid'], final, ident, row['request_id']):
            self.assertNotIn(forbidden, diagnostics)
        current = self.index()[row['request_id']]
        self.assertEqual(current['state'], 'broadcast')
        self.assertEqual(current['broadcast']['txid'], req['txid'])
        self.assertTrue(current['broadcast']['handed_off'])
        self.assertEqual(self.call(CANCEL_GROUP, self.selection(row['request_id']))[0], 409)

    def test_missing_route_and_restored_uncertainty_cannot_cancel(self):
        row = self.offer()
        route = self.queue(row, 0)
        with self.hub.edit() as state:
            state['requests'].pop(route)
        item = self.index()[row['request_id']]
        self.assertTrue(item['signing_incomplete'])
        self.assertFalse(item['cancel_safe'])
        self.assertEqual(self.call(CANCEL_GROUP, self.selection(row['request_id']))[0], 409)
        with self.hub.edit() as state:
            stored = next(iter(state[JOBS].values()))
            stored.update(routes=[], reservation_uncertain=True, cancelled=True)
        item = self.index()[row['request_id']]
        self.assertEqual(item['state'], 'cancelled')
        self.assertTrue(item['signing_incomplete'])
        self.assertEqual(self.call(CANCEL_GROUP, self.selection(row['request_id']))[0], 409)

    def test_signer_log_correlates_two_endpoints_and_redacts_payload(self):
        from agent_hub import digest
        from agent_protocol import MINIMUM
        from workflow_diagnostics import reference

        registry = self.hub.registry
        node = registry.register('02:00:00:00:00:23', 'synthetic-signer',
                                 {'version': 1, 'methods': []}, MINIMUM)
        self.signers[0]['id'] = node['node_id']
        row = self.offer()
        approval = self.queue(row, 0)
        self.assertEqual(self.queue(row, 0), approval)
        self.assertEqual(self.queue(row, 0), approval)

        def exchange(items):
            return self.hub.exchange(node['connection_token'], {
                'version': 1, 'known_vaults': [], 'outbox': items,
                'capabilities': ['desktop_workflow_sign_v2', 'partial_signing'],
            }, MINIMUM)

        self.assertTrue(any('desktop_workflow' in proposal for proposal in exchange([])['proposals']))
        self.assertTrue(any('desktop_workflow' in proposal for proposal in exchange([])['proposals']))
        invalid = 'synthetic-private-payload-must-not-be-in-log'
        valid = self.packet(row, 0)

        def item(packet):
            value = {'kind': 'partial_sign_result',
                     'payload': {'request_hash': approval, 'status': 'signed', 'psbt': packet}}
            return {**value, 'id': digest(value)}

        invalid_item = item(invalid)
        for _ in range(2):
            with self.assertRaises(ValueError):
                exchange([invalid_item])
        valid_item = item(valid)
        for _ in range(2):
            self.assertIn(valid_item['id'], exchange([valid_item])['accepted'])
        registry.protocol_error('/agent/v2/exchange', ValueError(invalid))
        diagnostics = registry.diagnostic_log.text()
        workflow_ref = hashlib.sha256(
            ('wallaby-workflow-diagnostic-v1/' + row['request_id']).encode('ascii')).hexdigest()[:16]
        approval_ref = hashlib.sha256(
            ('wallaby-approval-diagnostic-v1/' + approval).encode('ascii')).hexdigest()[:16]
        self.assertEqual(workflow_ref, reference('workflow', row['request_id']))
        self.assertEqual(approval_ref, reference('approval', approval))
        for event in ('sign_queued', 'sign_retry', 'agent_handoff',
                      'sign_result_rejected', 'sign_result_accepted'):
            records = [line for line in diagnostics.splitlines() if ' · ' + event + ' · ' in line]
            self.assertEqual(len(records), 1, event)
            self.assertIn('UTC', records[0])
            self.assertIn('workflow_ref=' + workflow_ref, records[0])
            self.assertIn('approval_ref=' + approval_ref, records[0])
            self.assertIn('elapsed_ms=', records[0])
        self.assertIn('reason=result_validation', diagnostics)
        self.assertIn('reason=verified', diagnostics)
        for forbidden in (invalid, valid, row['psbt'], row['request_id'], approval,
                          row['transaction_hash'], node['node_id'], node['connection_token']):
            # Presence logs carry an old display prefix, never a full routing or connection ID.
            self.assertNotIn(forbidden, diagnostics)
