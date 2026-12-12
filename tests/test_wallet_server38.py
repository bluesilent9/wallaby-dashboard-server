"""Keep abandoned HTTP replies separate from request/approval outcomes."""
from contextlib import closing
from inspect import getclosurevars
import http.client
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from agent_protocol import MINIMUM
from desktop_workflow_v2 import PATH
from nodes import NodeRegistry, create_agent_server


class InterruptedReply(unittest.TestCase):
    def interrupt_once(self, handler, monitor, source, operation, request):
        attempts = []
        send_response = handler.send_response
        end_headers = handler.end_headers

        def record(reply, status, *args, **kwargs):
            attempts.append(status)
            return send_response(reply, status, *args, **kwargs)

        def broken(reply):
            raise BrokenPipeError('fixture: HTTP client left before the response was written')

        with patch.object(handler, 'send_response', record), patch.object(handler, 'end_headers', broken):
            with self.assertRaises(http.client.RemoteDisconnected):
                request()
        self.assertEqual(attempts, [200])
        logged = [line for line in monitor.text().splitlines()
                  if f'{source} · {operation} ·' in line]
        self.assertEqual(len(logged), 1)
        self.assertIn('status_intended=200 · outcome=reply_interrupted', logged[0])
        self.assertIn('profile_gate_wait_ms=', logged[0])
        self.assertNotIn('fixture:', logged[0])

    def test_agent_poll_closes_after_failed_reply_and_keeps_node_session(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        registry = NodeRegistry(Path(root) / 'config.cfg')
        agent = create_agent_server(registry, port=0, ipv6=False)
        agent.start()
        self.addCleanup(agent.close)
        registered = registry.register('02:00:00:00:00:01','fixture-node',
                                       {'version':1,'methods':['getblockchaininfo']}, MINIMUM)
        handler = getclosurevars(agent.start).nonlocals['listeners'][0].RequestHandlerClass

        def poll():
            with closing(http.client.HTTPConnection('127.0.0.1', agent.server_port, timeout=3)) as conn:
                conn.request('POST','/agent/v1/poll','{"wait_seconds":0}',{
                    'Content-Type':'application/json', 'X-Wallaby-Agent':'1',
                    'Authorization':'Bearer '+registered['connection_token']})
                with conn.getresponse() as reply:
                    reply.read()
                    return reply.status

        self.interrupt_once(handler,registry.diagnostic_log,'Agent HTTP','poll',poll)
        self.assertNotIn(registered['connection_token'],registry.diagnostic_log.text())
        self.assertEqual(poll(), 200)

    def test_desktop_prepare_timeout_keeps_same_review_and_logs_no_workflow_id(self):
        from test_wallet_server37 import Payday
        fixture = Payday()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        group = fixture.gateway.server
        registry = fixture.gateway.pool.nodes
        handler = getclosurevars(group.serve_forever).nonlocals['listeners'][0].RequestHandlerClass

        self.interrupt_once(handler, registry.diagnostic_log, 'Desktop workflow HTTP', 'prepare',
                            lambda:fixture.call(PATH, fixture.intent))
        self.assertNotIn(fixture.intent['request_id'],registry.diagnostic_log.text())
        status, recovered = fixture.call(fixture.uri)
        self.assertEqual(status, 200)
        self.assertEqual(recovered['state'], 'prepared')
        self.assertFalse(fixture.hub.read()['requests'])
        self.assertEqual(fixture.call(PATH, fixture.intent), (200, recovered))
