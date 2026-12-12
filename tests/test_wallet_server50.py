"""Server 50 node diagnostics and durable terminal signing denial."""
from unittest.mock import patch

from agent_hub import digest
from client_inventory import AGENT_PRESENCE
from desktop_workflow_index import CANCEL_GROUP, PENDING
from desktop_workflow_v2 import PATH, SIGN, TERMINAL_DECLINE, has_possible_approval
import test_wallet_server40 as cancellation
import test_wallet_server48 as diagnostics


class ProtectedNodeLogs(diagnostics.RemoteLogsHTTP):
    def test_signed_out_node_requires_signed_capability_and_exact_connection(self):
        own = self.advertise_logs(self.alice, self.key)
        token, _ = self.node()
        self.assertEqual(self.remote(self.alice, 'targets')[1]['targets'], [])
        self.assertEqual(self.register(token, self.key, agent=True), own)
        self.assertEqual(self.remote(self.alice, 'targets')[1]['targets'], [])
        path = '/agent/v1/remote-logs'
        self.assertEqual(self.call(token, path, {'action': 'poll'}, agent=True)[0], 403)
        self.assertEqual(self.call(token, '/agent/v1/disconnect', {}, agent=True)[0], 200)
        token, _ = self.node()
        status, challenge = self.call(token, AGENT_PRESENCE, {'action': 'challenge'}, agent=True)
        self.assertEqual(status, 200)
        # Use the ordinary signed proof builder with the node's advertised opt-in.
        import base64
        import subprocess
        from setup_signatures import canonical
        from client_inventory import NAMESPACE
        proof = self.proof(challenge, self.other_key)
        message = proof['proof']['message']
        message.update(remote_logs_version=1)
        signature = subprocess.run(
            ['/usr/bin/ssh-keygen', '-Y', 'sign', '-f', str(self.other_key), '-n', NAMESPACE],
            input=canonical(message), capture_output=True, check=True).stdout
        proof['proof']['signature'] = base64.b64encode(signature).decode()
        status, registered = self.call(token, AGENT_PRESENCE, proof, agent=True)
        self.assertEqual(status, 200, registered)
        target = registered['device_id']
        self.assertNotEqual(own, target)
        item, = self.remote(self.alice, 'targets')[1]['targets']
        self.assertEqual(item['device_id'], target)
        bob = self.login(self.bob_id)
        self.assertEqual(self.advertise_logs(bob, self.other_key), target)
        self.assertEqual(self.remote(bob, 'start', device_id=target)[0], 409)
        self.assertEqual(self.call(bob, '/api/logout', {})[0], 200)
        bob = self.login(self.bob_id)
        self.addCleanup(lambda: self.call(bob, '/api/logout', {}))
        request = self.start(target)
        self.assertEqual(self.call(token, path, {'action': 'start', 'device_id': own}, agent=True)[0], 403)
        status, polled = self.call(token, path, {'action': 'poll'}, agent=True)
        self.assertEqual(status, 200, polled)
        self.assertEqual(polled['requests'][0]['request_id'], request)
        submit = {'action': 'submit', 'request_id': request,
                  'events': [{'operation': 'reconnect', 'outcome': 'restored'}]}
        self.assertEqual(self.remote(bob, **submit)[0], 409)
        self.assertEqual(self.call(token, path, submit, agent=True)[0], 200)
        self.assertEqual(self.call(token, path, submit, agent=True)[0], 409)
        self.assertIn('reconnect · restored',
                      self.remote(self.alice, 'result', request_id=request)[1]['text'])
        self.now += 61
        request = self.start(target)
        self.assertEqual(self.call(token, '/agent/v1/disconnect', {}, agent=True)[0], 200)
        self.assertEqual(self.remote(self.alice, 'targets')[1]['targets'], [])
        self.assertEqual(self.remote(self.alice, 'result', request_id=request)[0], 409)


class TerminalDenial(cancellation.CancelAndReprepare):
    def terminal_exchange(self, token, item=None):
        return self.hub.exchange(token, {
            'version': 1, 'outbox': [item] if item else [], 'known_vaults': [],
            'capabilities': [SIGN, 'partial_signing', TERMINAL_DECLINE],
        })

    def test_pinned_denial_cancel_and_reprepare_after_restart(self):
        bound, token = self.agent_route()
        device = {'id': 'd'*64}
        with patch.object(self.hub.registry.clients, 'node_connection', return_value=device):
            self.assertTrue(any('desktop_workflow' in p for p in self.terminal_exchange(token)['proposals']))
        approval, = self.hub.read()['requests']
        status, outcome = self.call(self.uri+'/cancel', bound)
        self.assertEqual((status, outcome['code']), (409, 'cancellation_uncertain'))
        item = {'kind': 'partial_sign_result', 'payload': {
            'request_hash': approval, 'status': 'denied', 'terminal_unattempted': True}}
        item['id'] = digest(item)
        with patch.object(self.hub.registry.clients, 'node_connection', return_value={'id': 'e'*64}):
            with self.assertRaises(ValueError):
                self.terminal_exchange(token, item)
        self.assertFalse(self.call(PENDING)[1]['workflows'][0]['cancel_safe'])
        with patch.object(self.hub.registry.clients, 'node_connection', return_value=device):
            self.assertIn(item['id'], self.terminal_exchange(token, item)['accepted'])
        self.reopen_ledger()
        pending = self.call(PENDING)[1]['workflows'][0]
        self.assertEqual(pending['signing'][0]['state'], 'denied')
        self.assertTrue(pending['cancel_safe'])
        select = {'confirmed': True, 'request_ids': [pending['request_id']]}
        self.assertEqual(self.call(CANCEL_GROUP, select)[0], 200)
        self.assertEqual(self.call(CANCEL_GROUP, select)[0], 200)
        self.assertTrue(self.hub.read()['requests'][approval]['terminal_unattempted'])
        self.assertEqual(self.call(PATH, self.new)[0], 200)

    def test_other_possible_signatures_keep_reservation(self):
        row = {'routes': ['declined', 'other']}
        requests = {
            'declined': {'state': 'denied', 'terminal_unattempted': True, 'delivered': True},
            'other': {'state': 'pending', 'delivered': True},
        }
        self.assertTrue(has_possible_approval(row, requests))
        requests['other']['state'] = 'denied'
        self.assertTrue(has_possible_approval(row, requests))
        requests['other']['terminal_unattempted'] = True
        self.assertFalse(has_possible_approval(row, requests))
        self.assertTrue(has_possible_approval({**row, 'proofs': ['fixture']}, requests))
        self.assertTrue(has_possible_approval({**row, 'broadcast': {'state': 'pending'}}, requests))
