"""Minimal account-scoped Desktop status and atomic unsigned group cancellation."""
from datetime import datetime, timezone

from desktop_preparation import hex_string
from desktop_template_vault import VaultError, authenticated_account, fields
from desktop_workflow_v2 import (
    JOBS, MAX_JOBS, PATH, WorkflowConflict, cancel_review, has_possible_approval,
    broadcast_view, workflow_state,
)
from password_auth import auth_lock

PENDING = PATH + '/pending'
CANCEL_GROUP = PATH + '/cancel-group'
MAX_BODY = 4096
MAX_SIGNING_ROUTES = 256


def summary(row, requests):
    route_ids = row['routes']
    signing = []
    for key in route_ids[-MAX_SIGNING_ROUTES:]:
        route = requests.get(key)
        if route is not None:
            signing.append({
                'request_hash': key,
                'node_id': route['node_id'],
                'state': route['state'],
                'handed_off': route.get('delivered') is True,
            })

    stored_broadcast = broadcast_view(row, requests)
    broadcast = stored_broadcast
    if broadcast:
        route = requests.get(broadcast['request_hash'])
        completed = broadcast['state'] == 'complete'
        broadcast = {
            'node_id': broadcast['node_id'],
            'state': broadcast['state'],
            'handed_off': True if completed else route.get('delivered') is True if route else None,
            'txid': broadcast['txid'] if completed else None,
        }

    return {
        'request_id': row['intent']['request_id'],
        'state': workflow_state(row, stored_broadcast),
        'expires_utc': datetime.fromtimestamp(row['expires'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'cancel_safe': not row.get('cancelled') and not has_possible_approval(row, requests),
        'cancellation_requested': bool(row.get('cancel_requested')),
        'signing': signing,
        'signing_incomplete': (len(signing) != len(route_ids)
                               or bool(row.get('reservation_uncertain') and not route_ids and not broadcast)),
        'broadcast': broadcast,
    }


def configured_scope(auth, session, token):
    uid, _, _, state, _ = authenticated_account(auth, session, token)
    server_id = state['server_id']
    return server_id, f'{server_id}:{uid}:'


def list_pending(hub, auth, session, token):
    with auth.lock, auth_lock(auth.path):
        server_id, scope = configured_scope(auth, session, token)
        state = hub.read()
    rows = [row for key, row in state.get(JOBS, {}).items()
            if key.startswith(scope) and not row.get('compacted')]
    rows.sort(key=lambda row: (-row['expires'], row['intent']['request_id']))
    return {
        'version': 1,
        'server_id': server_id,
        'workflows': [summary(row, state['requests']) for row in rows[:MAX_JOBS]],
    }


def cancel_group(hub, auth, session, token, value):
    fields(value, {'confirmed', 'request_ids'})
    identifiers = value['request_ids']
    if (value['confirmed'] is not True or not isinstance(identifiers, list)
            or not 1 <= len(identifiers) <= MAX_JOBS
            or not all(hex_string(identifier, 32) for identifier in identifiers)
            or len(set(identifiers)) != len(identifiers)):
        raise ValueError('Invalid Desktop cancellation selection.')

    with auth.lock, auth_lock(auth.path), hub.edit() as state:
        _, scope = configured_scope(auth, session, token)
        jobs = state.get(JOBS, {})
        selected = [jobs.get(scope + identifier) for identifier in identifiers]
        if any(row is None or row.get('compacted') for row in selected):
            raise VaultError(404, 'A selected Desktop workflow is unavailable.')
        if any(has_possible_approval(row, state['requests']) for row in selected):
            raise WorkflowConflict('group_cancel_unsafe',
                                   'A selected transaction may have reached a signer or broadcast node. Review its status.')
        for row in selected:
            cancel_review(state, row)
    return {'version': 1, 'cancelled': identifiers}


DELETE_PENDING = PATH + '/delete-pending'
WITHDRAWALS = 'desktop_workflow_withdrawals'
WITHDRAW_CAP = 'desktop_workflow_withdraw_v1'
WITHDRAW_RECEIPT = 'desktop_workflow_withdrawn'
MAX_WITHDRAWALS = 32768


def delete_pending(hub, auth, session, token, value):
    """Erase the attempt while retaining only immutable replay and delivery fences."""
    from desktop_workflow_v2 import MARKER

    fields(value, {'request_id'})
    ident = value['request_id']
    if not hex_string(ident, 32):
        raise ValueError('Invalid Desktop workflow identifier.')
    with auth.lock, auth_lock(auth.path), hub.edit() as state:
        _, account = configured_scope(auth, session, token)
        scope = account + ident
        jobs = state.get(JOBS, {})
        row = jobs.get(scope)
        if not row or row.get('compacted') and not row.get('deleted'):
            raise VaultError(404, 'Desktop transaction workflow not found.')
        if not row.get('deleted'):
            if (row.get('broadcast') or {}).get('state') == 'complete':
                raise WorkflowConflict('broadcast_complete', 'This transaction has a verified broadcast receipt.')
            requests = state['requests']
            approval_ids = [key for key, approval in requests.items() if approval.get(MARKER) == scope]
            withdrawals = state.setdefault(WITHDRAWALS, {})
            handed_off = {key: {'node_id': requests[key]['node_id']}
                          for key in approval_ids if requests[key].get('delivered') is True}
            if len(withdrawals) + len(handed_off) > MAX_WITHDRAWALS:
                raise WorkflowConflict('workflow_capacity', 'The withdrawal ledger is full.')
            withdrawals.update(handed_off)
            for key in approval_ids:
                del requests[key]
            jobs[scope] = {'compacted': True, 'deleted': True}
    return {'version': 1, 'deleted': ident}


def withdrawn(state, node, payload):
    approval = payload.get('request_hash') if isinstance(payload, dict) else None
    if hex_string(approval, 64):
        row = state.get(WITHDRAWALS, {}).get(approval)
        if row and row['node_id'] == node:
            return row
    return None


def acknowledge_withdrawal(state, node, payload):
    fields(payload, {'request_hash'})
    row = withdrawn(state, node, payload)
    if row is None:
        raise ValueError('This node has no such workflow withdrawal.')
    row['acknowledged'] = True


def withdrawal_proposals(state, node):
    proposals = []
    for key, row in state.get(WITHDRAWALS, {}).items():
        if row['node_id'] == node and not row.get('acknowledged'):
            proposals.append({'kind': 'desktop_workflow_withdraw', 'version': 1, 'request_hash': key})
            if len(proposals) == 16:
                break
    return proposals
