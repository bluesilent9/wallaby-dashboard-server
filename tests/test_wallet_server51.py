"""Automatic sharing routes only to active, authenticated peer devices."""
import http.client
import tempfile
from pathlib import Path
import threading

from enroll_wallet_account import Tunnel
from launch_wallaby_wallet_server import create_server
from test_wallet_server48 import RemoteLogsHTTP


class AutomaticDiagnostics(RemoteLogsHTTP):
    def test_newest_channel_wins_without_moving_queued_request(self):
        own, target = self.pair()
        old_request = self.start(target)
        newer = self.login(self.bob_id)
        self.addCleanup(lambda: self.call(newer, '/api/logout', {}))
        self.assertEqual(self.advertise_logs(newer, self.other_key), target)
        self.assertEqual(self.remote(newer, 'poll')[1]['requests'], [])
        self.assertEqual(self.remote(self.bob, 'poll')[1]['requests'][0]['request_id'], old_request)
        self.now += 61
        recent_request = self.start(target)
        self.assertEqual(self.remote(self.bob, 'poll')[1]['requests'], [])
        self.assertEqual(self.remote(newer, 'poll')[1]['requests'][0]['request_id'], recent_request)
        self.assertEqual(self.remote(newer, 'submit', request_id=recent_request, events=[])[0], 200)
        self.assertEqual(self.remote(self.alice, 'result', request_id=recent_request)[1]['status'], 'ready')

    def test_foreign_server_cannot_use_requester_session(self):
        _, target = self.pair()
        request = self.start(target)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        foreign, pool = create_server(root/'work', 0, root/'config.cfg', ipv6=False)
        pool.nodes.health.closed = True
        self.addCleanup(foreign.server_close)
        self.addCleanup(foreign.shutdown)
        threading.Thread(target=foreign.serve_forever, daemon=True).start()
        foreign_token = Tunnel(foreign.server_port).request('/api/session', {})['token']
        self.assertEqual(self.remote(foreign_token, 'result', request_id=request)[0], 403)
        conn = http.client.HTTPConnection('127.0.0.1',foreign.server_port,timeout=4)
        self.addCleanup(conn.close)
        body = '{"action":"result","request_id":"' + request + '"}'
        conn.request('POST','/api/client/v1/remote-logs',body,
                     {'X-Session-Token':self.alice,'Content-Type':'application/json'})
        self.assertEqual(conn.getresponse().status,403)
