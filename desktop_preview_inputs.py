"""Diagram-independent, provisional public funding evidence for Desktop."""
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import secrets
import threading
import time

from builder_history import planning_history
from descriptor_store import DescriptorStore
from desktop_template_vault import authenticated_account
from fee_planner import checked_coins, dust_limit
from node_chain import NodeChain, RegistryRPC, NodeDataUnavailable
from ownership import canonical_snapshot
from password_auth import auth_lock
from preferences import FamilyStore, resource_id
from unsigned_psbt import public_change_candidate
from wallet_lifecycle import extinct_ids

PATH = '/api/client/v1/transaction-preview-inputs'
MAX_AGE = 60
MAX_WALLETS = 64
MAX_PER_WALLET = 512
MAX_COINS = 4096
MAX_NODES = 16
MAX_SATS = 2_100_000_000_000_000
MAX_RAW_HEX_BYTES = 16 * 1024 * 1024


class PreviewRPC(RegistryRPC):
    def __init__(self, registry, nodes, deadline):
        super().__init__(registry, priority=40)
        self.sources = nodes
        self.deadline = deadline
        self.raw_budget = MAX_RAW_HEX_BYTES

    def nodes(self):
        return self.sources

    def call(self, node, method, params=None, wallet=None):
        remaining = self.deadline - time.monotonic()
        if remaining < 1:
            raise NodeDataUnavailable('Funding preview reached its read deadline.')
        row = self.registry.rpc.call(node, method, params or [], wallet,
                                     timeout_seconds=min(6, remaining), consume=True, priority=self.priority)
        if row['state'] != 'succeeded':
            raise NodeDataUnavailable('A funding preview observation was unavailable.')
        if method in ('gettransaction', 'getrawtransaction'):
            value = row['result']
            raw = value.get('hex') if isinstance(value, dict) else value
            if not isinstance(raw, str) or len(raw)>self.raw_budget:
                raise NodeDataUnavailable('Funding preview reached its raw transaction data limit.')
            self.raw_budget -= len(raw)
        return row['result']

    def tip(self):
        tips = set()
        for node in self.sources:
            info = self.call(node['id'], 'getblockchaininfo')
            height, block = info.get('blocks'), info.get('bestblockhash')
            if (info.get('chain') != 'main' or info.get('initialblockdownload')
                    or type(height) is not int or not 0 <= height <= 10_000_000
                    or info.get('headers') != height
                    or not isinstance(block, str) or not re.fullmatch('[0-9a-f]{64}', block)):
                raise NodeDataUnavailable('No synchronised funding preview tip.')
            tips.add((height, block))
        if len(tips) != 1:
            raise NodeDataUnavailable('Funding sources disagree on the current tip.')
        height, block = tips.pop()
        return {'height': height, 'hash': block}


def wallet_inputs(store, history, client, wallet, salt, seen):
    uid = resource_id('descriptor', wallet['id'])
    result = {'wallet_id': uid, 'status': 'unavailable', 'available_sats': None,
              'locked_sats': None, 'change_script_bytes': None, 'change_dust_sats': None,
              'coins': []}
    try:
        inputs, locked = checked_coins(client, wallet, set(), MAX_PER_WALLET)
    except (ValueError, KeyError, OSError, TypeError):
        return result
    coins = []
    for coin in sorted(inputs, key=lambda row: (-row['value'], row['txid'], row['vout'])):
        ident = (coin['txid'], coin['vout'])
        facts = coin['value'], coin['weight'], coin['witness']
        if not (type(facts[0]) is int and 0 < facts[0] <= MAX_SATS
                and type(facts[1]) is int and 164 <= facts[1] <= 400_000 and type(facts[2]) is bool):
            return result
        if ident in seen and seen[ident] != facts:
            raise NodeDataUnavailable('Funding sources disagree about an overlapping input.')
        seen[ident] = facts
        opaque = hashlib.sha256(salt + f'{ident[0]}:{ident[1]}'.encode('ascii')).hexdigest()[:32]
        coins.append({'id': opaque, 'sats': facts[0], 'weight': facts[1], 'witness': facts[2]})
    available = sum(coin['sats'] for coin in coins)
    if not 0 <= locked <= MAX_SATS - available:
        return result
    result.update(status='ready', available_sats=available, locked_sats=locked, coins=coins)
    try:
        change = public_change_candidate(store, history, wallet['id'])[0]
    except (ValueError, KeyError, TypeError):
        return result
    result.update(change_script_bytes=len(change.data), change_dust_sats=dust_limit(change))
    return result


def collect(session, started):
    config = session.preferences_path
    store = DescriptorStore(config).read()
    family = FamilyStore(config).snapshot()
    users = {row['id'] for row in family['users']}
    owned = {row['id'] for row in canonical_snapshot(config, family)['ownership']
             if row.get('kind') == 'descriptor' and row.get('confirmed')
             and not row.get('external') and row.get('owner_id') in users}
    extinct = extinct_ids(config)
    wallets = sorted((row for row in store['wallets'] if not row.get('extinct') and row['id'] not in extinct
                      and resource_id('descriptor', row['id']) in owned), key=lambda row: row['id'])
    if len(wallets) > MAX_WALLETS:
        raise NodeDataUnavailable('Too many funding wallets for a bounded preview.')
    registry = session.node_registry
    sources = {source['node_id'] for wallet in wallets for source in wallet.get('node_sources', [])}
    nodes = [node for node in registry.presence()['nodes'] if node['rpc_ready']
             and node.get('blockchain',{}).get('state') == 'ready'
             and (not sources or node['id'] in sources)]
    if not 1 <= len(nodes) <= MAX_NODES:
        raise NodeDataUnavailable('No bounded set of ready funding nodes.')
    rpc = PreviewRPC(registry, nodes, started + 45)
    tip = rpc.tip()
    try:
        history = planning_history(session, store)
    except ValueError:
        history = {}
    client = NodeChain(rpc, store)
    salt, seen = secrets.token_bytes(32), {}
    rows, count = [], 0
    for wallet in wallets:
        row = wallet_inputs(store, history, client, wallet, salt, seen)
        rows.append(row)
        count += len(row['coins'])
        if count > MAX_COINS:
            raise NodeDataUnavailable('Funding preview exceeded its coin limit.')
    if rpc.tip() != tip:
        raise NodeDataUnavailable('Funding preview changed or exceeded its bounds.')
    return tip, rows


def file_stamp(path):
    try:
        st = path.stat()
        return st.st_ino, st.st_mtime_ns, st.st_size
    except FileNotFoundError:
        return None


class PreviewInputs:
    """One background read at a time. Cached evidence is scoped to the live profile."""
    def __init__(self):
        self.lock = threading.Lock()
        self.entry = None
        self.running = False

    def get(self, auth, session, token):
        with auth.lock, auth_lock(auth.path):
            _, _, _, state, credential = authenticated_account(auth, session, token)
            server_id = state['server_id']
        config = Path(session.preferences_path)
        registry = session.node_registry
        with registry.lock:
            ready = registry.ready_for_builders(refresh=False)
            tokens = tuple(sorted((token, registry.health.values.get(token,{}).get('blocks',-1),
                                   registry.health.values.get(token,{}).get('bestblockhash') or '')
                                  for token in registry.connections))
        key = (server_id, file_stamp(config), file_stamp(config.with_name('descriptors.cfg')),
               file_stamp(registry.hub.path), tokens)
        # Node data are shown only while a synchronised Server-side Agent is available.
        with self.lock:
            now = time.monotonic()
            response = {'version': 1, 'server_id': server_id, 'state': 'unavailable',
                        'observed_utc': None, 'age_seconds': None, 'max_age_seconds': MAX_AGE,
                        'tip': None, 'wallets': []}
            if ready:
                entry = self.entry
                if entry and entry[0] == key and entry[4] is not None and 0 <= now-entry[1] < MAX_AGE:
                    _, started, observed, _, (tip, rows) = entry
                    response.update(state='ready', observed_utc=observed, age_seconds=int(now-started),
                                    tip=tip, wallets=rows)
                elif not entry or entry[0] != key or now-entry[3] >= 5:
                    response['state'] = 'checking'
                    if not self.running:
                        self.running = True
                        threading.Thread(target=self.refresh, args=(session,key,now), daemon=True,
                                         name='desktop-funding-preview').start()
        with auth.lock, auth_lock(auth.path):
            if authenticated_account(auth, session, token)[4] != credential:
                from desktop_template_vault import VaultError
                raise VaultError(409,'The account credential changed. Sign in again.')
        return response

    def refresh(self, session, key, started):
        observed = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
        value = None
        try:
            value = collect(session, started)
        except (ValueError, KeyError, OSError, TypeError, RecursionError):
            pass
        finally:
            with self.lock:
                self.entry = key, started, observed, time.monotonic(), value
                self.running = False
