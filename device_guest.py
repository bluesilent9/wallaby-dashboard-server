"""Limited public-chain and service-diagnostic access for enrolled Desktop keys."""
from contextlib import contextmanager
import hashlib
import json
import re
import secrets
import threading
import time

from desktop_template_vault import VaultError, authenticated_account, current_binding
from password_auth import auth_lock, durable_json
from setup_signatures import fingerprint, verify

PATH = '/api/client/v1/device-guest'
MEMPOOL = PATH + '/mempool'
# Public-chain only: this listener is reachable via local access or the existing SSH forward.
PUBLIC_MEMPOOL = '/api/client/v1/pinned-tunnel-mempool'
LOGS = PATH + '/logs'
ROUTES = (PATH, MEMPOOL, LOGS, PUBLIC_MEMPOOL)
NAMESPACE = 'wallaby-wallet-device-guest-v1'
FILE = 'desktop-guest-devices.json'
DEVICE = re.compile(r'desktop-[0-9a-f]{64}')
TXID = re.compile(r'[0-9a-fA-F]{64}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
CHALLENGE_SECONDS = 30
TOKEN_SECONDS = 900
MAX_DEVICES = 256


def device_id(key):
    fingerprint(key)
    return 'desktop-' + hashlib.sha256(key.encode('ascii')).hexdigest()


def binding_id(binding):
    # Legacy OPAQUE records may predate the credential-generation field.
    return hashlib.sha256(json.dumps(binding, separators=(',', ':')).encode()).hexdigest()


class DeviceGuest:
    def __init__(self, auth, registry, clock=time.monotonic):
        self.auth = auth
        self.registry = registry
        self.path = auth.path.with_name(FILE)
        self.clock = clock
        self.lock = threading.Lock()
        self.verifiers = threading.BoundedSemaphore(4)
        self.lookups = threading.BoundedSemaphore(4)
        self.challenges = {}
        self.tokens = {}
        self.rates = {}

    @contextmanager
    def state(self):
        # All device grants are checked against the current OPAQUE generation.
        with self.auth.lock, auth_lock(self.auth.path), self.lock:
            state = self.auth.read()
            if not state:
                raise VaultError(403, 'This installation is not enrolled.')
            now = self.clock()
            self.challenges = {k: v for k, v in self.challenges.items() if v[1] > now}
            self.tokens = {k: v for k, v in self.tokens.items() if v[2] > now}
            self.rates = {k: v for k, v in self.rates.items() if now - v[0] < 60}
            yield state, now

    def read(self):
        try:
            with self.path.open('rb') as file:
                raw = file.read(192 * 1024 + 1)
        except FileNotFoundError:
            return {}
        if len(raw) > 192 * 1024:
            raise ValueError('Invalid saved guest devices.')
        value = json.loads(raw)
        if set(value) != {'version', 'devices'} or value['version'] != 1:
            raise ValueError('Invalid saved guest devices.')
        devices = value['devices']
        if not isinstance(devices, dict) or len(devices) > MAX_DEVICES:
            raise ValueError('Invalid saved guest devices.')
        return devices

    def save(self, devices):
        durable_json(self.path, {'version': 1, 'devices': devices}, sort_keys=True)

    def current(self, row, state):
        if not row:
            return False
        binding = current_binding(state, row['account'])
        return binding and row['binding'] == binding_id(binding)

    def rate(self, key, now, limit):
        start, count = self.rates.get(key, (now, 0))
        if count >= limit or (key not in self.rates and len(self.rates) >= 4096):
            raise VaultError(429, 'Device guest request limit reached. Retry shortly.')
        self.rates[key] = (start, count + 1)

    def enroll(self, session, token):
        if session is None:
            raise VaultError(403, 'Sign in and register this installation first.')
        with self.state() as (state, _):
            uid, _, _, _, binding = authenticated_account(self.auth, session, token)
            registered = self.registry.clients.desktop_connections().get((token, uid))
            if not registered:
                raise VaultError(403, 'Sign in and register this installation first.')
            key = registered['public_key']
            ident = device_id(key)
            devices = {k: row for k, row in self.read().items() if self.current(row, state)}
            record = {'account': uid, 'binding': binding_id(binding), 'public_key': key}
            if devices.get(ident) != record:
                if ident not in devices and len(devices) >= MAX_DEVICES:
                    raise VaultError(429, 'The guest device enrollment limit was reached.')
                devices[ident] = record
                self.save(devices)
                self.challenges.pop(ident, None)
            return {'version': 1, 'device_id': ident}

    def challenge(self, ident):
        if not isinstance(ident, str) or not DEVICE.fullmatch(ident):
            raise ValueError('Invalid device identifier.')
        with self.state() as (state, now):
            self.rate(('challenge', None), now, 512)
            row = self.read().get(ident)
            if not self.current(row, state):
                raise VaultError(403, 'This installation is not enrolled.')
            prior = self.challenges.get(ident)
            if prior and prior[2] == row:
                message, deadline, _ = prior
            else:
                self.rate(('challenge', ident), now, 8)
                message = {'protocol': 'wallaby-device-guest', 'version': 1, 'device_id': ident,
                           'challenge': secrets.token_hex(32)}
                deadline = now + CHALLENGE_SECONDS
                self.challenges[ident] = (message, deadline, row)
            return {'version': 1, 'message': message, 'namespace': NAMESPACE,
                    'expires_in_seconds': max(1, int(deadline - now))}

    def prove(self, proof):
        if not isinstance(proof, dict) or set(proof) != {'message', 'public_key', 'signature'}:
            raise ValueError('Invalid device proof.')
        ident = device_id(proof['public_key'])
        if not self.verifiers.acquire(blocking=False):
            raise VaultError(429, 'Device verification is busy. Retry shortly.')
        try:
            with self.state() as (state, now):
                self.rate(('proof', None), now, 512)
                pending = self.challenges.get(ident)
                if (not pending or proof['message'] != pending[0]
                        or not isinstance(proof['message'], dict)
                        or type(proof['message']['version']) is not int):
                    raise VaultError(403, 'Request a current device challenge.')
                self.rate(('proof', ident), now, 8)
                _, deadline, row = pending
                if row['public_key'] != proof['public_key'] or not self.current(row, state):
                    raise VaultError(403, 'This installation is not enrolled.')
            try:
                verify(self.registry.config, proof, row['public_key'], NAMESPACE)
            except ValueError:
                raise VaultError(403, 'Device proof was refused.') from None
            with self.state() as (state, now):
                if (now >= deadline or self.challenges.get(ident) != pending
                        or self.read().get(ident) != row or not self.current(row, state)):
                    raise VaultError(403, 'Request a current device challenge.')
                self.challenges.pop(ident)
                for token, entry in list(self.tokens.items()):
                    if entry[0] == ident:
                        self.tokens.pop(token)
                token = secrets.token_urlsafe(32)
                self.tokens[token] = (ident, row, now + TOKEN_SECONDS)
            return {'version': 1, 'guest_token': token, 'expires_in_seconds': TOKEN_SECONDS}
        finally:
            self.verifiers.release()

    def authorize(self, token, operation):
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise VaultError(403, 'An authenticated guest device is required.')
        with self.state() as (state, now):
            guest = self.tokens.get(token)
            if not guest:
                raise VaultError(403, 'An authenticated guest device is required.')
            ident, row, _ = guest
            if not self.current(row, state) or self.read().get(ident) != row:
                self.tokens.pop(token)
                raise VaultError(403, 'An authenticated guest device is required.')
            limit = {'snapshot': 30, 'track': 8, 'logs': 4}[operation]
            self.rate((operation, ident), now, limit)

    def request(self, path, value, session=None, session_token=None, guest_token=None, fees=None):
        if not isinstance(value, dict):
            raise ValueError('Invalid guest device request.')
        action = value.get('action')
        if path == PATH:
            if action == 'enroll' and set(value) == {'action'}:
                return self.enroll(session, session_token)
            if action == 'challenge' and set(value) == {'action', 'device_id'}:
                return self.challenge(value['device_id'])
            if action == 'prove' and set(value) == {'action', 'proof'}:
                return self.prove(value['proof'])
        if path == LOGS and not value:
            self.authorize(guest_token, 'logs')
            return {'version': 1, 'text': self.registry.diagnostic_log.guest_text()}
        if path == PUBLIC_MEMPOOL:
            if session is not None or session_token is not None or guest_token is not None:
                raise ValueError('Public Mempool does not accept account credentials.')
            if action == 'snapshot' and set(value) == {'action'}:
                self.limit_public(action, 180)
                return public_snapshot(fees.snapshot(), self.registry.client_status()['node_connected'])
            if action == 'track' and set(value) == {'action', 'txid'}:
                txid = value['txid']
                if not isinstance(txid, str) or not TXID.fullmatch(txid):
                    raise ValueError('Invalid Bitcoin transaction ID.')
                self.limit_public(action, 30)
                return self.track(txid.lower(), fees.busy)
        if path == MEMPOOL:
            if action == 'snapshot' and set(value) == {'action'}:
                self.authorize(guest_token, action)
                return public_snapshot(fees.snapshot(), self.registry.client_status()['node_connected'])
            if action == 'track' and set(value) == {'action', 'txid'}:
                self.authorize(guest_token, action)
                txid = value['txid']
                if not isinstance(txid, str) or not TXID.fullmatch(txid):
                    raise ValueError('Invalid Bitcoin transaction ID.')
                return self.track(txid.lower(), fees.busy)
        raise ValueError('Invalid guest device operation.')

    def limit_public(self, action, limit):
        # This budget is global across connections, not based on spoofable HTTP identities.
        with self.lock:
            now = self.clock()
            key = ('public_mempool', action)
            previous = self.rates.get(key)
            if previous and now - previous[0] >= 60:
                self.rates.pop(key, None)
            self.rate(key, now, limit)

    def track(self, txid, busy):
        if busy() or not self.lookups.acquire(blocking=False):
            raise VaultError(503, 'Public transaction lookup is busy. Retry shortly.')
        try:
            deadline = time.monotonic() + 8
            candidates = self.registry.client_inventory_nodes()
            for node in (n for n in candidates if n['ready']):
                if time.monotonic() >= deadline:
                    break
                state = self.public_call(node['id'], 'getmempoolentry', [txid], deadline)
                if isinstance(state, dict):
                    return {'txid': txid, 'status': 'mempool'}
                tx = self.public_call(node['id'], 'getrawtransaction', [txid, True], deadline)
                if (isinstance(tx, dict) and tx.get('txid') == txid
                        and type(tx.get('confirmations')) is int and tx['confirmations'] > 0
                        and isinstance(tx.get('blockhash'), str) and TXID.fullmatch(tx['blockhash'])):
                    block = self.public_call(node['id'], 'getblockheader', [tx['blockhash'], True], deadline)
                    if (isinstance(block, dict) and block.get('hash') == tx['blockhash']
                            and type(block.get('height')) is int and block['height'] >= 0
                            and type(block.get('confirmations')) is int and block['confirmations'] > 0):
                        return {'txid': txid, 'status': 'confirmed', 'block_height': block['height'],
                                'block_hash': block['hash']}
            raise VaultError(503, 'The public transaction is unavailable from the connected nodes.')
        finally:
            self.lookups.release()

    def public_call(self, node, method, params, deadline):
        budget = min(3, deadline - time.monotonic())
        if budget <= 0:
            return None
        try:
            reply = self.registry.rpc.call(node, method, params, timeout_seconds=budget,
                                           consume=True, priority=10)
        except (ValueError, OSError):
            return None
        return reply.get('result') if reply.get('state') == 'succeeded' else None


def public_snapshot(snapshot, connected):
    # Project known scalar fields only. Never return RPC errors, source
    # hostnames or logs, even when Core has returned diagnostic text.
    groups = {
        'rates': ('label', 'sat_per_vbyte'),
        'projected_blocks': ('index', 'vsize', 'weight', 'tx_count', 'fees_sats', 'median_rate',
                             'minimum_rate', 'maximum_rate', 'estimated_minutes'),
        'recent_blocks': ('hash', 'height', 'timestamp', 'size', 'weight', 'tx_count'),
    }
    def public_value(key, value):
        if key == 'label':
            return value in ('No Priority', 'Low Priority', 'Medium Priority', 'High Priority')
        if key == 'hash':
            return isinstance(value, str) and bool(TXID.fullmatch(value))
        if key in ('sat_per_vbyte', 'median_rate', 'minimum_rate', 'maximum_rate'):
            return isinstance(value, str) and bool(re.fullmatch(r'[0-9]{1,14}(?:\.[0-9]{1,32})?', value))
        return value is None or type(value) is int and -10**16 <= value <= 10**16

    result = {group: [{key: row[key] for key in fields
                       if key in row and public_value(key, row[key])}
                      for row in snapshot.get(group, [])[:8] if isinstance(row, dict)]
              for group, fields in groups.items()}
    for key in ('tip_height', 'mempool_transactions', 'cache_seconds'):
        if type(snapshot.get(key)) is int and public_value(key, snapshot[key]):
            result[key] = snapshot[key]
    for key in ('cached', 'stale', 'loading', 'waiting'):
        if type(snapshot.get(key)) is bool:
            result[key] = snapshot[key]
    stamp = snapshot.get('retrieved_utc')
    if isinstance(stamp, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', stamp):
        result['retrieved_utc'] = stamp
    progress = snapshot.get('projection_progress')
    if (isinstance(progress, dict) and all(type(progress.get(key)) is int
            and public_value(key, progress[key]) for key in ('received', 'total'))):
        result['projection_progress'] = {key: progress[key] for key in ('received', 'total')}
    for key, message in (('projection_error', 'Pending block estimates are unavailable.'),
                         ('block_error', 'Mined block data is unavailable.'),
                         ('warning', 'Mempool data is updating or unavailable.')):
        if snapshot.get(key):
            result[key] = message
    return dict(result, node_connected=connected, source='Bitcoin Core')
