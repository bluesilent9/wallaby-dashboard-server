"""Opaque envelope validation and account-scoped transactions."""
import base64
import json
import re
import secrets
import time

MAX_BODY = 1_440_000
MAX_REVISION = 2**53 - 1
MAX_VAULTS = 128
PATH = '/api/client/v1/template-vault'


class VaultError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def fields(value, keys):
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError('Invalid template vault fields.')


def revision(value, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_REVISION:
        raise ValueError('Invalid template vault revision.')
    return value


def binary(value, low, high):
    if (not isinstance(value, str) or not 4*low//3 <= len(value) <= (4*high+2)//3
            or not re.fullmatch(r'[A-Za-z0-9_-]+', value)):
        raise ValueError('Invalid template vault encoding.')
    raw = base64.urlsafe_b64decode(value + '='*(-len(value)%4)) if len(value)%4 != 1 else b''
    if not low <= len(raw) <= high or base64.urlsafe_b64encode(raw).decode().rstrip('=') != value:
        raise ValueError('Invalid template vault encoding.')


def envelope(value):
    fields(value, {'vault_id', 'wrap', 'data'})
    if not isinstance(value['vault_id'], str) or not re.fullmatch('[0-9a-f]{32}', value['vault_id']):
        raise ValueError('Invalid template vault identifier.')
    wrap, data = value['wrap'], value['data']
    fields(wrap, {'salt', 'nonce', 'ciphertext'})
    fields(data, {'nonce', 'ciphertext'})
    binary(wrap['salt'], 16, 16)
    binary(wrap['nonce'], 24, 24)
    binary(wrap['ciphertext'], 48, 48)
    binary(data['nonce'], 24, 24)
    binary(data['ciphertext'], 18, 1_048_592)


def validate_vaults(vaults, users):
    if not isinstance(vaults, dict) or len(vaults) > MAX_VAULTS:
        raise ValueError('Invalid saved template vault collection.')
    for uid, vault in vaults.items():
        if not re.fullmatch('[0-9a-f]{32}', uid) or users is not None and uid not in users:
            raise ValueError('Template vault belongs to an unknown account.')
        fields(vault, {'revision', 'envelope'})
        revision(vault['revision'], 1)
        envelope(vault['envelope'])


def parse_body(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('Duplicate template vault field.')
        return result
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique)


def current_binding(state, uid):
    row = state['users'].get(uid) if state else None
    return (state['server_id'], row.get('generation'), row['record']) if row else None


def snapshot(state, uid):
    return {'version': 1, 'server_id': state['server_id'], 'password_change': True,
            'vault': state.get('template_vaults', {}).get(uid)}


def rewrite(state, uid, expected, proposed, *, password_change):
    current = state.get('template_vaults', {}).get(uid)
    if expected != (current['revision'] if current else 0):
        raise VaultError(409, 'The template vault revision changed.')
    if proposed is None:
        if current or not password_change:
            raise ValueError('An encrypted template vault is required.')
        return
    if password_change and not current:
        raise ValueError('There is no existing template vault to rewrap.')
    if current:
        previous = current['envelope']
        if proposed['vault_id'] != previous['vault_id']:
            raise ValueError('The template vault identifier cannot change.')
        wrap_changed = proposed['wrap'] != previous['wrap']
        data_changed = proposed['data'] != previous['data']
        if wrap_changed and (data_changed or proposed['wrap']['salt'] == previous['wrap']['salt']):
            raise ValueError('Rewrapping requires a fresh salt and unchanged encrypted data.')
        if password_change and not wrap_changed:
            raise ValueError('Password change requires a fresh vault wrap.')
    vaults = state.setdefault('template_vaults', {})
    if not current and len(vaults) >= MAX_VAULTS:
        raise ValueError('The template vault collection is full.')
    vaults[uid] = {'revision': revision(expected+1, 1), 'envelope': proposed}
    state['version'] = max(2, state['version'])


def authenticated_account(auth, session, token):
    """Verify the workspace and current credential while both auth locks are held."""
    uid = session.user_id
    login = auth.logins.get(token)
    now = time.monotonic()
    if (not getattr(session, 'password_authenticated', False) or session.token != token
            or not login or login['uid'] != uid or login['expires'] <= now
            or not session.user()):
        raise VaultError(401, 'Log in with your account password first.')
    state = auth.read()
    binding = current_binding(state, uid)
    if not binding or login.get('binding') != binding:
        raise VaultError(409, 'The account credential changed. Sign in again.')
    return uid, login, now, state, binding


def request(auth, session, token, path, value=None):
    from password_auth import LIMIT, SUITE, auth_lock, opaque, wire
    if path == PATH:
        action = 'read' if value is None else 'write'
    else:
        action = {PATH+'/password/'+name: name for name in ('begin', 'prove', 'commit')}.get(path)
        if action is None or value is None:
            raise VaultError(404, 'Unknown template vault endpoint.')
    with auth.lock, auth_lock(auth.path):
        uid, login, now, state, binding = authenticated_account(auth, session, token)
        if action == 'read':
            return snapshot(state, uid)
        if action == 'write':
            fields(value, {'expected_revision', 'envelope'})
            envelope(value['envelope'])
            rewrite(state, uid, revision(value['expected_revision']), value['envelope'], password_change=False)
            auth.save(state)
            return snapshot(state, uid)

        if now-login.get('proved_at', float('-inf')) >= 120:
            raise VaultError(428, 'Sign in again before changing the account password.')
        expected_fields = {'begin': {'request'}, 'prove': {'id', 'record', 'request'},
                           'commit': {'id', 'request', 'expected_revision', 'envelope'}}
        keys=expected_fields[action]
        fields(value, keys | {'salary_plan'} if action=='commit' and 'salary_plan' in value else keys)
        wire(value['request'])
        auth.throttle(uid, token, purpose="password-change")
        auth.changes = {key: row for key, row in auth.changes.items() if row['expires'] > now}
        if action != 'begin':
            ident = value['id']
            challenge = auth.changes.get(ident) if isinstance(ident, str) and len(ident) <= 64 else None
            if not challenge or challenge['token'] != token or challenge['uid'] != uid:
                raise ValueError('Password change expired. Start again.')
            del auth.changes[ident]
            if challenge['next'] != action:
                raise ValueError('Invalid password change step.')
            if challenge['binding'] != binding:
                raise VaultError(409, 'The account credential changed. Sign in again.')

        params = {'serverSetup': state['setup'], 'userIdentifier': uid}
        ids = {'client': uid, 'server': state['server_id']}
        if action == 'begin':
            if len(auth.changes) >= LIMIT:
                raise VaultError(429, 'Too many pending password changes.')
            result = opaque('register', dict(params, registrationRequest=value['request']))
            next_step, response, extra = 'prove', result['registrationResponse'], {}
        elif action == 'prove':
            record = wire(value['record'])
            result = opaque('start', dict(params, registrationRecord=record,
                          startLoginRequest=value['request'], identifiers=ids))
            next_step, response = 'commit', result['loginResponse']
            extra = {'record': record, 'state': result['serverLoginState']}
        else:
            expected = revision(value['expected_revision'])
            if value['envelope'] is not None:
                envelope(value['envelope'])
            opaque('finish', {'serverLoginState': challenge['state'],
                              'finishLoginRequest': value['request'], 'identifiers': ids})
            rewrite(state, uid, expected, value['envelope'], password_change=True)
            from desktop_salary_vault import rotate
            account = {'record': challenge['record'], 'suite': SUITE, 'generation': secrets.token_hex(16)}
            rotate(state, uid, value.get('salary_plan'), account)
            state['users'][uid] = account
            auth.save(state)
            auth.revoke_account(uid, except_token=token)
            login.update(binding=current_binding(state, uid))
            login.pop('proved_at', None)
            return snapshot(state, uid)

        ident = secrets.token_urlsafe(32)
        auth.changes[ident] = dict(extra, token=token, uid=uid, binding=binding,
                                   expires=min(now+120, login['proved_at']+120), next=next_step)
        return {'id': ident, 'response': response, 'server_id': state['server_id'], 'user_id': uid}
