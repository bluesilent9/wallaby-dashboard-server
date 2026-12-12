"""Authenticated ciphertext storage for Bitaroo Desktop logins."""
import os
import re

from desktop_template_vault import VaultError, authenticated_account, binary, fields, parse_body, revision
from password_auth import auth_lock, durable_json

DIRECTORY = 'bitaroo-login-vault'
PREFIX = '/api/client/v1/bitaroo/login-vault'
ACCOUNTS = ('personal', 'smsf')
ROUTES = {f'{PREFIX}/{account}': account for account in ACCOUNTS}
MAX_BODY = 8192
SUITE = 'argon2id-aes256gcm-v1'
NAME = re.compile(r'([0-9a-f]{32})\.(personal|smsf)\.json')


def validate_envelope(envelope):
    fields(envelope, {'suite', 'salt', 'nonce', 'ciphertext'})
    if envelope['suite'] != SUITE:
        raise ValueError('Unsupported Bitaroo vault suite.')
    binary(envelope['salt'], 16, 16)
    binary(envelope['nonce'], 12, 12)
    binary(envelope['ciphertext'], 17, 4096)


def read_record(path, server_id, uid, account):
    try:
        with path.open('rb') as handle:
            raw = handle.read(MAX_BODY + 1)
    except FileNotFoundError:
        return None
    if len(raw) > MAX_BODY:
        raise ValueError('Saved Bitaroo vault exceeds the size limit.')
    row = parse_body(raw)
    fields(row, {'server_id', 'user_id', 'account', 'revision', 'envelope'})
    if (row['server_id'], row['user_id'], row['account']) != (server_id, uid, account):
        raise ValueError('Saved Bitaroo vault scope does not match.')
    revision(row['revision'], 1)
    if row['envelope'] is not None:
        validate_envelope(row['envelope'])
    return row


def records(directory, server_id, users=None):
    if not directory.exists():
        return {}
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('Invalid Bitaroo vault directory.')
    result = {}
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file():
            raise ValueError('Invalid Bitaroo vault record.')
        if path.name.endswith('.tmp'):
            continue
        match = NAME.fullmatch(path.name)
        if not match or not server_id or len(result) >= 256:
            raise ValueError('Invalid Bitaroo vault account.')
        uid, account = match.groups()
        if users is not None and uid not in users:
            raise ValueError('Bitaroo vault belongs to an unknown account.')
        row = read_record(path, server_id, uid, account)
        if row is None:
            raise ValueError('Bitaroo vault changed during validation.')
        result[uid, account] = row
    return result


def validate_restore(live, restored):
    for scope, old in live.items():
        incoming = restored.get(scope)
        if (incoming is None or old['server_id'] != incoming['server_id']
                or incoming['revision'] < old['revision']
                or incoming['revision'] == old['revision'] and incoming != old):
            raise ValueError('This profile would remove or roll back a Bitaroo login vault.')


def mutation(value):
    action = value.get('action')
    if action == 'save':
        fields(value, {'action', 'expected_revision', 'envelope'})
        validate_envelope(value['envelope'])
    elif action == 'delete':
        fields(value, {'action', 'expected_revision'})
    else:
        raise ValueError('Invalid Bitaroo vault operation.')
    return revision(value['expected_revision']), value.get('envelope')


def request(auth, session, token, account, value):
    if value is not None:
        expected, envelope = mutation(value)
    with auth.lock, auth_lock(auth.path):
        uid, _, _, state, _ = authenticated_account(auth, session, token)
        server_id = state['server_id']
        directory = auth.path.parent / DIRECTORY
        path = directory / f'{uid}.{account}.json'
        try:
            row = read_record(path, server_id, uid, account)
        except (ValueError, OSError, RecursionError) as exc:
            raise VaultError(503, 'Saved Bitaroo login vault is unavailable.') from exc
        if row is None:
            row = {'server_id': server_id, 'user_id': uid, 'account': account,
                   'revision': 0, 'envelope': None}
        if value is not None:
            if expected != row['revision']:
                raise VaultError(409, 'The Bitaroo login vault revision changed. Reload the slot.')
            if envelope is not None or row['envelope'] is not None:
                if not directory.exists():
                    directory.mkdir(mode=0o700)
                    parent = os.open(directory.parent, os.O_DIRECTORY)
                    try:
                        os.fsync(parent)
                    finally:
                        os.close(parent)
                if not path.exists():
                    try:
                        current = records(directory, server_id)
                    except (ValueError, OSError, RecursionError) as exc:
                        raise VaultError(503, 'Bitaroo login vault storage is unavailable.') from exc
                    if len(current) >= 256:
                        raise VaultError(503, 'The Bitaroo login vault collection is full.')
                row = {**row, 'revision': revision(expected + 1, 1), 'envelope': envelope}
                durable_json(path, row)
        return {'version': 1, **row}
