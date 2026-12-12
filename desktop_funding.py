"""Fresh Core evidence for a Desktop v2 preparation, scoped to its funding wallets."""
import re
import time
from decimal import InvalidOperation

from node_chain import NodeChain, NodeDataUnavailable, RegistryRPC, satoshis
from node_wallets import NodeWalletLoader

MAX_MONITORS = 24
MAX_WALLET_COINS = 512
BUDGET_SECONDS = 30
RPC_ERRORS = (ValueError, OSError, KeyError, TypeError, AttributeError, InvalidOperation)


class FundingRefusal(ValueError):
    messages = {
        'funding_node_unavailable': "Connect a synchronised Bitcoin node that holds the funding wallet's monitor.",
        'funding_policy_unavailable': "Connected nodes could not verify the funding wallet's current public policies. Check the wallet monitors and run discovery.",
        'funding_view_changed': 'Current node data changed or disagrees. Refresh the funding view and review the payment again.',
        'funding_inputs_unavailable': 'A selected input is no longer confirmed and unspent. Refresh balances and review the payment again.',
        'funding_parent_unavailable': "A selected input's previous transaction is unavailable. Connect a node that retains that wallet transaction.",
        'funding_change_unavailable': 'The current public change policy could not be verified. Refresh the funding wallet and retry.',
        'funding_plan_invalid': 'The payment could not be funded with confirmed spendable outputs under the reviewed fee and change limits.',
        'review_destination_changed': 'The receiving address or vault policy changed or could not be verified. Review the destination again.',
        'review_ownership_required': 'Confirm ownership for the selected funding wallet before preparing.',
        'review_invalid': 'The reviewed payment or fee fields were invalid. Reopen the payment diagram and review it again.',
    }

    def __init__(self, code):
        self.code = code
        super().__init__(self.messages[code])


class FundingRPC(RegistryRPC):
    def __init__(self, registry):
        super().__init__(registry)
        self.deadline = time.monotonic() + BUDGET_SECONDS
        self.sources = [node for node in registry.presence()['nodes']
                        if node['connected'] and node.get('rpc_ready')]

    def nodes(self):
        return self.sources

    def call(self, node, method, params=None, wallet=None):
        remaining = self.deadline - time.monotonic()
        if remaining < 1:
            raise NodeDataUnavailable('Desktop funding read deadline.')
        row = self.registry.rpc.call(node, method, params or [], wallet,
                                     timeout_seconds=min(6, remaining), consume=True, priority=0)
        if row['state'] != 'succeeded':
            raise NodeDataUnavailable('A current funding observation was unavailable.')
        return row['result']


def policy_key(row):
    return NodeWalletLoader.descriptor_key(row['desc']), row.get('internal') is True


def cursor(row):
    value = row.get('next_index', row.get('next', 0))
    if type(value) is not int or not 0 <= value < 2**31:
        raise ValueError('Invalid current change cursor.')
    return value


class FundingEvidence(NodeChain):
    def __init__(self, registry, catalog):
        self.funding_rpc = FundingRPC(registry)
        super().__init__(self.funding_rpc, catalog)
        tips = {}
        for node in self.funding_rpc.sources:
            try:
                info = self.rpc.call(node['id'], 'getblockchaininfo')
                height, best = info['blocks'], info['bestblockhash']
                if (info['chain'] == 'main' and info.get('initialblockdownload') is False
                        and type(height) is int and height > 0 and info['headers'] == height
                        and isinstance(best, str) and re.fullmatch('[0-9a-f]{64}', best)):
                    tips[node['id']] = (height, best)
            except RPC_ERRORS:
                continue
        if not tips:
            raise FundingRefusal('funding_node_unavailable')
        self.height = max(height for height, _ in tips.values())
        best_blocks = {best for height, best in tips.values() if height == self.height}
        if len(best_blocks) != 1:
            raise FundingRefusal('funding_view_changed')
        self.best = best_blocks.pop()
        self.funding_rpc.sources = [node for node in self.funding_rpc.sources
                                    if tips.get(node['id']) == (self.height, self.best)]

    def wallet_unspent(self, wallet):
        expected = {policy_key(row): row for row in wallet['raw']['descriptors']}
        nodes = {node['id'] for node in self.funding_rpc.sources}
        replicas = {(row['node_id'], row['wallet_name']): row for row in wallet.get('node_sources', [])
                    if row['node_id'] in nodes}
        if not replicas:
            raise FundingRefusal('funding_node_unavailable')
        if len(replicas) > MAX_MONITORS:
            raise FundingRefusal('funding_policy_unavailable')
        coverage, current, coins, hints = set(), {}, {}, {}
        for (node, name), source in replicas.items():
            try:
                info = self.rpc.call(node, 'getwalletinfo', [], name)
                processed = info.get('lastprocessedblock')
                if info['scanning'] is not False or processed is not None and (
                        processed.get('hash') != self.best or processed.get('height') != self.height):
                    continue
                live = self.rpc.call(node, 'listdescriptors', [False], name)['descriptors']
                policies = {policy_key(row): row for row in live}
                if not policies or not policies.keys() <= expected.keys():
                    continue
                cursors = {key: cursor(row) for key, row in policies.items() if row['active'] is True}
                rows = self.rpc.call(node, 'listunspent', [1, 9999999, [], True], name)
                if not isinstance(rows, list) or len(rows) > MAX_WALLET_COINS:
                    continue
            except RPC_ERRORS:
                continue
            coverage.update(policies)
            for key, index in cursors.items():
                current[key] = max(current.get(key, 0), index)
            policy_scripts = {key[0] for key in policies}
            for row in rows:
                try:
                    parents = row.get('parent_descs')
                    if (row.get('solvable') is True and parents is not None and
                            (not isinstance(parents,list) or not any(
                                NodeWalletLoader.descriptor_key(parent) in policy_scripts for parent in parents))):
                        raise ValueError('Unexpected ownership policy.')
                    key = (row['txid'], row['vout'])
                    if (not isinstance(key[0], str) or not re.fullmatch('[0-9a-f]{64}', key[0])
                            or type(key[1]) is not int or not 0 <= key[1] < 2**32
                            or not isinstance(row['scriptPubKey'], str)
                            or type(row['confirmations']) is not int):
                        raise ValueError('Invalid Core UTXO.')
                    prior = coins.get(key)
                    if prior and (satoshis(prior['amount']), prior['scriptPubKey']) != (
                            satoshis(row['amount']), row['scriptPubKey']):
                        raise ValueError('Core monitors disagree.')
                except RPC_ERRORS:
                    raise FundingRefusal('funding_view_changed') from None
                if not prior or row.get('solvable') and not prior.get('solvable'):
                    coins[key] = row
                hints.setdefault(key[0], []).append(source)
        if not expected or coverage != expected.keys() or len(coins) > MAX_WALLET_COINS:
            raise FundingRefusal('funding_policy_unavailable')
        self.hints.update(hints)
        for key, index in current.items():
            row = expected[key]
            if row.get('active') is True:
                row['next_index'] = max(cursor(row), index)
        # Restrict change derivation to an active internal policy observed live.
        for key, row in expected.items():
            if row.get('internal') is True and key not in current:
                row['active'] = False
        return list(coins.values())

    def verify_selected(self, rows):
        for coin in rows:
            observed = False
            for node in self.funding_rpc.sources:
                try:
                    reply = self.rpc.call(node['id'], 'gettxout', [coin['txid'], coin['vout'], True])
                except RPC_ERRORS:
                    continue
                if reply is None:
                    raise FundingRefusal('funding_inputs_unavailable')
                try:
                    if reply['bestblock'] != self.best:
                        raise ValueError('Tip changed.')
                    if (type(reply['confirmations']) is not int or reply['confirmations'] < 1
                            or type(reply['coinbase']) is not bool
                            or reply['coinbase'] and reply['confirmations'] < 101):
                        raise FundingRefusal('funding_inputs_unavailable')
                    if (satoshis(reply['value']), reply['scriptPubKey']['hex']) != (coin['value'], coin['script']):
                        raise ValueError('Outpoint facts changed.')
                except FundingRefusal:
                    raise
                except RPC_ERRORS:
                    raise FundingRefusal('funding_view_changed') from None
                observed = True
            if not observed:
                raise FundingRefusal('funding_node_unavailable')

    def load_parents(self, selected):
        for coin in selected:
            try:
                parent = self.transaction(coin['txid'])
            except RPC_ERRORS:
                raise FundingRefusal('funding_parent_unavailable') from None
            if (coin['vout'] >= len(parent.vout)
                    or (parent.vout[coin['vout']].value, parent.vout[coin['vout']].script_pubkey.data.hex())
                    != (coin['value'], coin['script'])):
                raise FundingRefusal('funding_view_changed')
            coin['raw_tx'] = parent.serialize().hex()

    def coins(self, wallets, sources):
        from fee_planner import LiveCoins, checked_coins

        result = LiveCoins()
        seen = set()
        for uid in sorted(sources):
            wallet = wallets.get(uid)
            if wallet is None:
                raise FundingRefusal('review_ownership_required')
            try:
                coins, locked = checked_coins(self, wallet, seen, MAX_WALLET_COINS, defer_parent=True)
            except FundingRefusal:
                raise
            except RPC_ERRORS:
                raise FundingRefusal('funding_policy_unavailable') from None
            result[uid] = coins
            result.availability[uid] = {'available_sats': str(sum(c['value'] for c in coins)),
                                        'locked_sats': str(locked)}
        return result
