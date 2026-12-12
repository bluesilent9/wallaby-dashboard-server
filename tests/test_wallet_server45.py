"""Client inventory over both loopback listeners with disposable keys and accounts."""
import base64
import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest

from client_inventory import AGENT_PRESENCE, NAMESPACE, PATH, PRESENCE
from enroll_wallet_account import STRETCH, Tunnel, enroll, opaque
from launch_wallaby_wallet_server import create_server
from node_health import classify
from nodes import create_agent_server
from preferences import FamilyStore
from setup_signatures import canonical


class ClientsHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        config = cls.root / 'config.cfg'
        store = FamilyStore(config)
        store.save_user('Synthetic Alice', 'green', revision=0)
        users = store.save_user('Synthetic Bob', 'blue', revision=1)['users']
        cls.alice_id, cls.bob_id = (row['id'] for row in users)
        cls.server, cls.pool = create_server(cls.root / 'work', 0, config, ipv6=False)
        cls.pool.nodes.health.closed = True
        cls.agent = create_agent_server(cls.pool.nodes, 0, cls.pool.profile_gate, ipv6=False)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.agent.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.addClassCleanup(cls.agent.close)
        cls.password = 'Fixture only 17!'
        for user in (cls.alice_id, cls.bob_id):
            enroll(Tunnel(cls.server.server_port), user=user, name=None, password=cls.password)
        cls.alice, cls.bob = [cls.login(uid) for uid in (cls.alice_id, cls.bob_id)]
        cls.key, cls.other_key = (cls.root / name for name in ('device-key', 'other-key'))
        for key in (cls.key, cls.other_key):
            subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)],
                           check=True)

    @classmethod
    def login(cls, uid):
        tunnel = Tunnel(cls.server.server_port)
        tunnel.token = tunnel.request('/api/session', {})['token']
        start = opaque('startLogin', password=cls.password)
        challenge = tunnel.request('/api/auth/start', {
            'user_id': uid, 'mode': 'login', 'request': start['startLoginRequest'],
        })
        result = opaque(
            'finishLogin', password=cls.password,
            identifiers={'client': uid, 'server': challenge['server_identity']},
            keyStretching=STRETCH, clientLoginState=start['clientLoginState'],
            loginResponse=challenge['response'])
        return tunnel.request('/api/auth/finish', {
            'id': challenge['id'], 'request': result['finishLoginRequest'],
        })['session_token']

    def setUp(self):
        self.registry = self.pool.nodes
        self.registry.reset()
        self.clock = self.registry.clock

    def call(self, token, path, body=None, *, agent=False, headers=None):
        port = self.agent.server_port if agent else self.server.server_port
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        request_headers = {'Content-Type': 'application/json'}
        if agent:
            request_headers.update({'X-Wallaby-Agent': '1', 'X-Wallaby-Agent-Version': '2.0.0~dev133'})
            if token:
                request_headers['Authorization'] = 'Bearer ' + token
        elif token:
            request_headers['X-Session-Token'] = token
        request_headers.update(headers or {})
        try:
            connection.request('GET' if body is None else 'POST', path,
                               None if body is None else json.dumps(body), request_headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def proof(self, challenge, key, *, host='fixture-laptop', mac='02:00:00:00:00:10'):
        self.assertEqual(challenge['namespace'], NAMESPACE)
        message = dict(challenge['message'], hostname=host, mac=mac, client_version='1.0.0~dev31')
        signature = subprocess.run(
            ['/usr/bin/ssh-keygen', '-Y', 'sign', '-f', str(key), '-n', NAMESPACE],
            input=canonical(message), capture_output=True, check=True).stdout
        public = ' '.join(key.with_suffix('.pub').read_text().split()[:2])
        return {'action': 'register', 'proof': {'message': message, 'public_key': public,
                                                 'signature': base64.b64encode(signature).decode()}}

    def register(self, token, key, agent=False, **metadata):
        path = AGENT_PRESENCE if agent else PRESENCE
        status, challenge = self.call(token, path, {'action': 'challenge'}, agent=agent)
        self.assertEqual(status, 200)
        status, result = self.call(token, path, self.proof(challenge, key, **metadata), agent=agent)
        self.assertEqual(status, 200, result)
        return result['device_id']

    def node(self, mac='02:00:00:00:00:10', hostname='fixture-laptop'):
        status, result = self.call(None, '/agent/v1/register', {
            'hostname': hostname, 'mac': mac, 'rpc': {'version': 1, 'methods': ['getblockchaininfo']},
        }, agent=True)
        self.assertEqual(status, 200)
        return result['connection_token'], result['node_id']

    def rows(self, token=None):
        status, result = self.call(token or self.alice, PATH)
        self.assertEqual(status, 200)
        return result['clients']

    def test_auth_and_read_only_shape(self):
        self.assertEqual(self.call(None, PATH)[0], 403)
        bootstrap = Tunnel(self.server.server_port).request('/api/session', {})['token']
        self.assertEqual(self.call(bootstrap, PATH)[0], 403)
        self.assertEqual(self.call(bootstrap, PRESENCE, {'action': 'challenge'})[0], 403)
        self.assertEqual(self.call(None, AGENT_PRESENCE, {'action': 'challenge'}, agent=True)[0], 403)
        self.assertEqual(self.call(self.alice, PATH, headers={'Origin': 'https://fixture.invalid'})[0], 403)
        self.assertEqual(self.call(self.alice, PATH + '?anything=1')[0], 400)
        self.assertEqual(self.call(self.alice, PATH, {})[0], 405)
        self.assertEqual(self.call(self.alice, '/api/client/v1/capabilities')[1]['clients_inventory_version'], 1)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.pool.mobile.path.exists())

    def test_merge_by_key_then_require_validated_core_health_for_node_controls(self):
        ident = self.register(self.alice, self.key)
        token, node_id = self.node()
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.register(token, self.key, agent=True), ident)
        item, = self.rows()
        self.assertEqual((item['id'], item['node_id']), (ident, node_id))
        self.assertFalse(item['node_rpc_verified'])
        self.assertEqual(item['kind'], 'desktop')
        self.assertEqual(item['client_version'], '1.0.0~dev31')
        self.assertEqual(item['agent_version'], '2.0.0~dev133')
        self.registry.health.values[token] = classify({'chain': 'main', 'blocks': 4, 'headers': 5})
        item, = self.rows()
        self.assertTrue(item['node_rpc_verified'])
        self.assertEqual(item['kind'], 'node')
        self.assertFalse(item['node_ready'])
        self.assertTrue(item['last_seen_utc'].endswith('Z'))
        self.registry.health.values[token]['checked_at'] -= 61
        self.assertFalse(self.rows()[0]['node_rpc_verified'])
        self.assertEqual(self.call(token, '/agent/v1/disconnect', {}, agent=True)[0], 200)
        self.assertEqual(self.rows()[0]['kind'], 'desktop')
        self.assertEqual(self.rows(self.bob), [])
        new, _ = self.node()
        self.assertEqual(self.register(new, self.key, agent=True), ident)

    def test_metadata_cannot_merge_or_authorise(self):
        desktop = self.register(self.alice, self.key)
        token, _ = self.node()
        node = self.register(token, self.other_key, agent=True)
        self.assertNotEqual(desktop, node)
        self.assertEqual({row['id'] for row in self.rows()}, {desktop, node})
        self.assertEqual({row['id'] for row in self.rows(self.bob)}, {node})

    def test_proof_scope_replay_and_heartbeat(self):
        challenge = self.call(self.alice, PRESENCE, {'action': 'challenge'})[1]
        proof = self.proof(challenge, self.key)
        self.assertEqual(self.call(self.bob, PRESENCE, proof)[0], 409)
        self.assertEqual(self.call(self.alice, PRESENCE, proof)[0], 200)
        self.assertEqual(self.call(self.alice, PRESENCE, proof)[0], 409)
        self.assertEqual(self.call(self.alice, PRESENCE, {'action': 'heartbeat'})[0], 200)
        self.assertEqual(self.call(self.alice, PRESENCE, {'action': 'leave'})[0], 200)
        self.assertEqual(self.call(self.alice, PRESENCE, {'action': 'heartbeat'})[0], 409)
        challenge = self.call(self.alice, PRESENCE, {'action': 'challenge'})[1]
        tampered = self.proof(challenge, self.key)
        tampered['proof']['message']['client_version'] = '1.0.0~dev99'
        self.assertEqual(self.call(self.alice, PRESENCE, tampered)[0], 400)
        self.assertEqual(self.rows(), [])

    def test_shared_clone_key_disables_controls(self):
        first, _ = self.node()
        second, _ = self.node(mac='02:00:00:00:00:11', hostname='second-fixture')
        self.register(first, self.key, agent=True)
        self.register(second, self.key, agent=True)
        for token in (first, second):
            self.registry.health.values[token] = classify({'chain': 'main', 'blocks': 7, 'headers': 7})
        item, = self.rows()
        self.assertIsNone(item['node_id'])
        self.assertFalse(item['node_rpc_verified'])

    def test_presence_expires_and_old_client_protocol_still_works(self):
        self.register(self.alice, self.key)
        token, node_id = self.node()
        self.assertEqual(self.call(token, '/agent/v1/heartbeat', {}, agent=True)[0], 200)
        with self.registry.clients.lock:
            next(iter(self.registry.clients.registrations.values()))['seen'] -= 46
        item, = self.rows()
        self.assertEqual(item['id'], 'node-' + node_id)
        self.assertIsNone(item['client_version'])
        self.assertEqual(self.rows(self.bob), [item])
        with self.registry.lock:
            self.registry.connections[token]['seen'] -= 46
        self.assertEqual(self.rows(), [])

    def test_mobile_is_account_scoped_and_requires_current_login(self):
        mobile = self.pool.mobile
        device_id = 'a' * 64
        token = 'synthetic-mobile'
        mobile.save({'version': 1, 'server_id': 'b' * 64, 'devices': {
            device_id: {'name': 'Fixture phone', 'user_id': self.alice_id, 'revoked': False},
        }})
        now = time.time()
        mobile.sessions[token] = {'user_id': self.alice_id, 'device_id': device_id,
                                  'seen': now, 'expires': now + 300}
        try:
            self.assertEqual(self.rows(), [])
            mobile.sessions[token]['account_authenticated_until'] = now + 150
            with self.pool.auth.lock:
                self.pool.auth.logins['mobile:' + token] = {
                    **self.pool.auth.logins[self.alice], 'expires': time.monotonic() + 150,
                }
            item, = self.rows()
            self.assertEqual((item['kind'], item['hostname'], item['mac']), ('mobile', 'Fixture phone', None))
            self.assertFalse(item['node_rpc_verified'])
            self.assertEqual(self.rows(self.bob), [])
            self.pool.auth.release_login('mobile:' + token)
            self.assertEqual(self.rows(), [])
        finally:
            mobile.reset()
            mobile.path.unlink(missing_ok=True)
