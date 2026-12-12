"""Connected device metadata, independent of wallet, relay and RPC authority."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import threading
import time

from setup_signatures import fingerprint, verify

PATH = '/api/client/v1/clients'
PRESENCE = PATH + '/presence'
AGENT_PRESENCE = '/agent/v1/client-presence'
NAMESPACE = 'wallaby-wallet-clients-v1'
HEARTBEAT = 15
TIMEOUT = 45
MAX_SCOPES = 288


class InventoryError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def timestamp(age=0):
    return datetime.fromtimestamp(time.time() - max(0, age), timezone.utc).isoformat(
        timespec='seconds').replace('+00:00', 'Z')


def read_request(handler):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('Duplicate client presence field.')
        return value

    lengths = handler.headers.get_all('Content-Length', [])
    if (handler.headers.get_content_type() != 'application/json'
            or handler.headers.get_all('Transfer-Encoding') or len(lengths) != 1
            or not re.fullmatch(r'[0-9]{1,4}', lengths[0]) or not 0 < int(lengths[0]) <= 4096):
        raise ValueError('Expected a bounded length-delimited JSON request.')
    length = int(lengths[0])
    body = handler.rfile.read(length)
    if len(body) != length:
        raise ValueError('Incomplete client presence request.')
    return json.loads(body, object_pairs_hook=unique)


class ClientInventory:
    def __init__(self, config, clock=time.monotonic):
        self.config = config
        self.clock = clock
        self.lock = threading.Lock()
        self.challenges = {}
        self.registrations = {}
        self.rates = {}
        self.verifiers = threading.BoundedSemaphore(4)

    def reset(self):
        with self.lock:
            self.challenges.clear()
            self.registrations.clear()
            self.rates.clear()

    def _prune(self, now):
        self.challenges = {key: row for key, row in self.challenges.items() if now < row[1]}
        self.registrations = {
            key: row for key, row in self.registrations.items() if now - row['seen'] < TIMEOUT or key[0] == 'node'
        }
        self.rates = {key: row for key, row in self.rates.items() if now - row[0] < 60}

    def _challenge(self, scope, role, now):
        if scope not in self.challenges and len(self.challenges) >= MAX_SCOPES:
            raise InventoryError(429, 'Too many pending device registrations.')
        for key, limit in ((scope, 8), (None, 512)):
            start, count = self.rates.get(key, (now, 0))
            if count >= limit or key not in self.rates and len(self.rates) >= 1025:
                raise InventoryError(429, 'Retry device registration shortly.')
            self.rates[key] = (start, count + 1)
        message = {
            'protocol': 'wallaby-clients', 'version': 1, 'role': role,
            'challenge': secrets.token_hex(32),
        }
        self.challenges[scope] = (message, now + TIMEOUT)
        return {'message': message, 'namespace': NAMESPACE, 'expires_in_seconds': TIMEOUT}

    def dispatch(self, role, token, authorize, data):
        principal = authorize()
        scope = (role, token, principal)
        action = data.get('action') if isinstance(data, dict) else None
        if action == 'register':
            if set(data) != {'action', 'proof'}:
                raise ValueError('Invalid device registration fields.')
            return self._register(scope, authorize, data['proof'])
        if not isinstance(data, dict) or set(data) != {'action'}:
            raise ValueError('Invalid device presence fields.')
        with self.lock:
            now = self.clock()
            self._prune(now)
            if action == 'challenge':
                return self._challenge(scope, role, now)
            if role != 'desktop' or action not in ('heartbeat', 'leave'):
                raise ValueError('Invalid device presence action.')
            if action == 'leave':
                self.challenges.pop(scope, None)
                self.registrations.pop(scope, None)
            else:
                row = self.registrations.get(scope)
                if row is None:
                    raise InventoryError(409, 'Register this Desktop connection again.')
                row['seen'] = now
            return {'ok': True}

    def _register(self, scope, authorize, proof):
        from nodes import identity

        if not isinstance(proof, dict) or set(proof) != {'message', 'public_key', 'signature'}:
            raise ValueError('Invalid device proof.')
        message = proof['message']
        with self.lock:
            self._prune(self.clock())
            pending = self.challenges.pop(scope, None)
        if pending is None:
            raise InventoryError(409, 'Request a new device challenge.')
        expected, deadline = pending
        metadata = {'hostname', 'mac', 'client_version'}
        supports_logs = isinstance(message, dict) and 'remote_logs_version' in message
        if supports_logs:
            if type(message['remote_logs_version']) is not int or message['remote_logs_version'] != 1:
                raise ValueError('Unsupported remote diagnostics capability.')
            metadata.add('remote_logs_version')
        if (not isinstance(message, dict) or set(message) != set(expected) | metadata
                or type(message['version']) is not int or any(message[k] != v for k, v in expected.items())):
            raise InventoryError(409, 'Device proof does not match the current challenge.')
        mac, host = identity(message['mac'] if message['mac'] is not None else '02:00:00:00:00:00',
                             message['hostname'])
        if message['mac'] not in (None, mac):
            raise ValueError('Use a canonical MAC address.')
        version = message['client_version']
        if not isinstance(version, str) or not re.fullmatch(r'[0-9][0-9A-Za-z.~+-]{0,47}', version):
            raise ValueError('Invalid installed Client version.')
        public_key = proof['public_key']
        fingerprint(public_key)
        if not self.verifiers.acquire(blocking=False):
            raise InventoryError(429, 'Retry device registration shortly.')
        try:
            verify(self.config, proof, public_key, NAMESPACE)
        finally:
            self.verifiers.release()
        if authorize() != scope[2] or self.clock() >= deadline:
            raise InventoryError(409, 'Request a new device challenge.')
        device = 'desktop-' + hashlib.sha256(public_key.encode('ascii')).hexdigest()
        with self.lock:
            now = self.clock()
            self._prune(now)
            if scope not in self.registrations and len(self.registrations) >= MAX_SCOPES:
                raise InventoryError(429, 'Device inventory is full.')
            prior = self.registrations.get(scope)
            if prior and prior['id'] != device:
                raise InventoryError(409, 'Reconnect before changing this installation identity.')
            unchanged = prior and prior['remote_logs'] == supports_logs
            self.registrations[scope] = {
                'id': device, 'public_key': public_key, 'hostname': host, 'mac': message['mac'],
                'client_version': version, 'seen': now, 'remote_logs': supports_logs,
                'incarnation': prior['incarnation'] if unchanged else secrets.token_hex(16),
                'registered_at': prior['registered_at'] if unchanged else now,
            }
        return {'device_id': device, 'heartbeat_seconds': HEARTBEAT}

    def node_connection(self, token, node):
        with self.lock:
            row = self.registrations.get(('node', token, node))
            return dict(row) if row else None

    def desktop_connections(self):
        with self.lock:
            self._prune(self.clock())
            return {(token, uid): dict(row)
                    for (role, token, uid), row in self.registrations.items()
                    if role == 'desktop'}

    def forget_node(self, token, node):
        with self.lock:
            scope = ('node', token, node)
            self.challenges.pop(scope, None)
            self.registrations.pop(scope, None)

    def snapshot(self, uid, desktop_tokens, nodes, mobiles):
        now = self.clock()
        with self.lock:
            bindings = {
                scope: dict(row) for scope, row in self.registrations.items()
                if now - row['seen'] < TIMEOUT or scope[0] == 'node'
            }
        cards = {}
        for (role, token, principal), row in bindings.items():
            if role == 'desktop' and principal == uid and token in desktop_tokens:
                card = cards.get(row['id'])
                if card is None or row['seen'] > card[0]:
                    cards[row['id']] = (row['seen'], device_card(
                        row['id'], 'desktop', row, timestamp(now - row['seen']), desktop_signed_in=True))
        groups = defaultdict(list)
        for node in nodes:
            binding = bindings.get(('node', node['token'], node['id']))
            device = binding['id'] if binding else 'node-' + node['id']
            groups[device].append((node, binding))
        for device, claims in groups.items():
            node, binding = max(claims, key=lambda pair: pair[0]['last_seen'])
            unique = len(claims) == 1 and node['unique']
            kind = 'node' if unique and node['rpc_verified'] else 'desktop'
            card = device_card(device, kind, binding or node, node['last_seen_utc'])
            if unique:
                card.update(node_id=node['id'], node_rpc_verified=node['rpc_verified'], node_ready=node['ready'])
            card['agent_version'] = node['agent_version'] if len(claims) == 1 else None
            prior = cards.get(device)
            if prior:
                desktop_card = prior[1]
                card['desktop_signed_in'] = True
                card['client_version'] = desktop_card['client_version'] or card['client_version']
                card['last_seen_utc'] = max(card['last_seen_utc'], desktop_card['last_seen_utc'])
            cards[device] = (0, card)
        for row in mobiles:
            device = 'mobile-' + row['id']
            cards[device] = (0, device_card(device, 'mobile', row, row['last_seen_utc']))
        return {'version': 1, 'clients': [cards[key][1] for key in sorted(cards)]}


def device_card(ident, kind, metadata, seen, *, desktop_signed_in=False):
    return {
        'id': ident, 'kind': kind, 'hostname': metadata['hostname'], 'mac': metadata.get('mac'),
        'client_version': metadata.get('client_version'), 'agent_version': None,
        'last_seen_utc': seen, 'node_id': None, 'node_rpc_verified': False, 'node_ready': False,
        'desktop_signed_in': desktop_signed_in,
    }
