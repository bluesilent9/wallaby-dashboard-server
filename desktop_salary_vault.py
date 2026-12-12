"""One opaque Desktop salary plan per authenticated account."""
import hashlib
import json
import re

from desktop_template_vault import MAX_VAULTS, VaultError, authenticated_account, binary, envelope, fields, revision

PATH = '/api/client/v1/salary-vault'
MIGRATE = PATH + '/migrate'


def marker(account):
    value = account.get('generation', account['record'])
    return hashlib.sha256(value.encode('ascii')).hexdigest()


def validate_plans(plans, users):
    if not isinstance(plans, dict) or len(plans) > MAX_VAULTS:
        raise ValueError('Invalid saved salary vault collection.')
    for uid, plan in plans.items():
        if not re.fullmatch('[0-9a-f]{32}', uid) or users is not None and uid not in users:
            raise ValueError('Salary plan belongs to an unknown account.')
        fields(plan, {'revision', 'envelope', 'credential'})
        revision(plan['revision'], 1)
        envelope(plan['envelope'])
        if not isinstance(plan['credential'], str) or not re.fullmatch('[0-9a-f]{64}', plan['credential']):
            raise ValueError('Invalid saved salary plan credential binding.')


def legacy_plan(auth, uid):
    from salary_builder import validate
    from storage import storage_lock
    path = auth.path.parent / 'salary-builder.json'
    with storage_lock(auth.config):
        try:
            with path.open('rb') as stream:
                raw = stream.read(16 * 1024 * 1024 + 1)
        except FileNotFoundError:
            return None
    try:
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError('Salary plan is over the legacy storage limit.')
        row = json.loads(raw).get(uid)
        if row is not None:
            validate({uid: row}, {uid})
            revision(row['revision'])
    except (ValueError, TypeError, AttributeError, RecursionError, KeyError) as exc:
        raise VaultError(503, 'Saved legacy salary plan is unavailable.') from exc
    return row if row and row['started'] else None


def snapshot(state, plan, legacy, current):
    return {
        'version': 1, 'server_id': state['server_id'],
        'revision': plan['revision'] if plan else 0, 'envelope': plan['envelope'] if plan else None,
        'legacy_revision': legacy['revision'] if legacy else None,
        'recovery_required': bool(plan and plan['credential'] != current),
    }


def require_fresh(login, now):
    if now - login.get('proved_at', float('-inf')) >= 120:
        raise VaultError(428, 'Sign in again before migrating or recovering the salary plan.')


def validate_wrap(wrap):
    fields(wrap, {'salt', 'nonce', 'ciphertext'})
    binary(wrap['salt'], 16, 16)
    binary(wrap['nonce'], 24, 24)
    binary(wrap['ciphertext'], 48, 48)


def put(state, uid, expected, value, current):
    plans = state.setdefault('salary_plans', {})
    if uid not in plans and len(plans) >= MAX_VAULTS:
        raise VaultError(503, 'The salary vault collection is full.')
    plan = {'revision': revision(expected + 1, 1), 'envelope': value, 'credential': current}
    plans[uid] = plan
    state['version'] = 3
    return plan


def rotate(state, uid, supplied, new_account):
    plan = state.get('salary_plans', {}).get(uid)
    if not plan:
        if supplied is not None:
            raise VaultError(409, 'The salary plan revision changed.')
        return
    if supplied is None:
        raise VaultError(409, 'Use a Desktop that can rewrap the encrypted salary plan.')
    fields(supplied, {'expected_revision', 'wrap'})
    expected = revision(supplied['expected_revision'])
    if expected != plan['revision'] or plan['credential'] != marker(state['users'][uid]):
        raise VaultError(409, 'Reload or recover the salary plan before changing your password.')
    wrap = supplied['wrap']
    validate_wrap(wrap)
    if wrap['salt'] == plan['envelope']['wrap']['salt']:
        raise ValueError('Password change requires a fresh salary key wrap.')
    put(state, uid, expected, {**plan['envelope'], 'wrap': wrap}, marker(new_account))


def request(auth, session, token, path, value):
    from password_auth import auth_lock
    with auth.lock, auth_lock(auth.path):
        try:
            uid, login, now, state, _ = authenticated_account(auth, session, token)
        except VaultError:
            raise
        except (ValueError, RecursionError) as exc:
            raise VaultError(503, 'Saved salary authentication is unavailable.') from exc
        current = marker(state['users'][uid])
        plan = state.get('salary_plans', {}).get(uid)
        legacy = legacy_plan(auth, uid) if not plan else None
        previous = snapshot(state, plan, legacy, current)
        if path == MIGRATE:
            require_fresh(login, now)
            fields(value, {'expected_revision', 'legacy_revision'})
            if revision(value['expected_revision']) != 0 or not legacy or revision(value['legacy_revision']) != legacy['revision']:
                raise VaultError(409, 'The legacy salary plan has changed or is already encrypted.')
            login['salary_migration_revision'] = legacy['revision']
            return {'version': 1, 'server_id': state['server_id'],
                    'legacy_revision': legacy['revision'], 'inputs': legacy['inputs']}
        if value is None:
            return previous

        fields(value, {'action', 'expected_revision', 'legacy_revision', 'envelope'})
        expected = revision(value['expected_revision'])
        legacy_expected = value['legacy_revision']
        if legacy_expected is not None:
            revision(legacy_expected)
        if expected != previous['revision'] or legacy_expected != previous['legacy_revision']:
            raise VaultError(409, 'The salary plan revision changed.')
        proposed = value['envelope']
        envelope(proposed)
        action = value['action']
        if action == 'save':
            if legacy:
                require_fresh(login, now)
                if login.get('salary_migration_revision') != legacy_expected:
                    raise VaultError(409, 'Read the legacy salary plan before encrypting it.')
            if previous['recovery_required']:
                raise VaultError(409, 'Recover the salary plan before editing it.')
            if plan and any(proposed[key] != plan['envelope'][key] for key in ('vault_id', 'wrap')):
                raise ValueError('Salary edits must retain the existing key wrap.')
        elif action in ('replace', 'rewrap'):
            require_fresh(login, now)
            if not previous['recovery_required']:
                raise VaultError(409, 'Salary recovery is unavailable for this credential generation.')
            old = plan['envelope']
            if proposed['wrap']['salt'] == old['wrap']['salt']:
                raise ValueError('Salary recovery requires a fresh key wrap.')
            same_id = proposed['vault_id'] == old['vault_id']
            same_data = proposed['data'] == old['data']
            if same_id != (action == 'rewrap') or same_data != (action == 'rewrap'):
                raise ValueError('Salary recovery envelope does not match the selected action.')
        else:
            raise ValueError('Unknown salary vault operation.')
        plan = put(state, uid, expected, proposed, current)
        auth.save(state)
        login.pop('salary_migration_revision', None)
        return snapshot(state, plan, None, current)
