"""Fixed-field transaction diagnostics shared by Desktop and Agent routes."""
import hashlib
import re
import time

_EVENTS = {
    'prepare_retry', 'sign_queued', 'sign_retry', 'broadcast_queued', 'broadcast_retry',
    'agent_handoff', 'sign_result_accepted', 'sign_result_rejected',
    'broadcast_result_accepted', 'broadcast_result_rejected',
    'agent_registration', 'agent_reconnected', 'agent_disconnected',
    'agent_connection_expired', 'agent_token_rejected', 'agent_exchange_rejected',
    'agent_registration_rejected', 'agent_relay_rejected', 'agent_relay_registered',
    'agent_relay_registration_rejected',
}
_REASONS = {
    'verified', 'agent_denied', 'agent_error', 'result_validation', 'node_verification',
    'drained', 'invalid_request', 'internal_failure', 'connection_unavailable',
}
_HTTP_REASONS = {
    'approval_pending', 'binding_changed', 'broadcast_mode_conflict', 'broadcast_size_limit', 'broadcast_route_conflict', 'broadcaster_unavailable',
    'cancel_unavailable', 'cancellation_uncertain', 'change_cursor_conflict', 'credentials_changed',
    'funding_requirement_unavailable', 'group_cancel_unsafe', 'inputs_held_for_approval',
    'inputs_reserved', 'ownership_changed', 'review_expired', 'review_id_conflict', 'send_not_ready',
    'signatures_complete', 'signer_route_conflict', 'signer_unavailable', 'workflow_capacity',
    'cancelled', 'request_validation', 'workflow_unavailable', 'storage_unavailable',
}


def reference(kind, identifier):
    length = {'workflow': 32, 'approval': 64, 'node': 32}[kind]
    if not isinstance(identifier, str) or not re.fullmatch(f'[0-9a-f]{{{length}}}', identifier):
        return None
    return hashlib.sha256(f'wallaby-{kind}-diagnostic-v1/{identifier}'.encode('ascii')).hexdigest()[:16]


def http_reason(reason):
    from desktop_funding import FundingRefusal
    return reason if reason in _HTTP_REASONS or reason in FundingRefusal.messages else None


def event(log, name, *, workflow=None, approval=None, node=None, reason=None, started=None):
    if name not in _EVENTS or reason is not None and reason not in _REASONS:
        return
    fields = [name]
    refs = []
    for kind, identifier in (('workflow', workflow), ('approval', approval), ('node', node)):
        if identifier is not None:
            ref = reference(kind, identifier)
            if ref is None:
                return
            fields.append(f'{kind}_ref={ref}')
            refs.append(ref)
    if reason:
        fields.append(f'reason={reason}')
    if started is not None:
        fields.append(f'elapsed_ms={round(max(0, time.monotonic() - started) * 1000)}')
    log.workflow_event(tuple([name, *refs, reason]), ' · '.join(fields))
