"""Private Desktop drafts are opaque and independent of all builder workspaces."""
import hashlib
import json
import os
import re

from desktop_template_vault import (
    MAX_BODY, VaultError, authenticated_account, binary, fields, revision,
)

PATH = '/api/client/v1/transaction-draft'
DIRECTORY = 'desktop-drafts'


def validate_draft(draft):
    if draft is not None:
        fields(draft, {'nonce', 'ciphertext'})
        binary(draft['nonce'], 24, 24)
        binary(draft['ciphertext'], 18, 1_048_592)


def read_record(path, server_id):
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_BODY + 1)
    except FileNotFoundError:
        return None
    if len(raw) > MAX_BODY:
        raise ValueError('Saved private draft exceeds the size limit.')
    row = json.loads(raw)
    fields(row, {'server_id', 'revision', 'draft'})
    if row['server_id'] != server_id:
        raise ValueError('Saved private draft belongs to a different server.')
    revision(row['revision'], 1)
    validate_draft(row['draft'])
    return row


def records(directory, server_id, users=None):
    """Validate the bounded directory before accepting an archive."""
    if not directory.exists():
        return {}
    if not directory.is_dir():
        raise ValueError('Invalid private draft directory.')
    result = {}
    for path in directory.iterdir():
        if path.name.endswith('.tmp'):
            continue  # Interrupted atomic writes are excluded from archives.
        uid = path.stem
        if (len(result) >= 128 or not path.is_file() or path.suffix != '.json'
                or not re.fullmatch('[0-9a-f]{32}', uid)
                or not server_id or (users is not None and uid not in users)):
            raise ValueError('Invalid saved private draft account.')
        row = read_record(path, server_id)
        fingerprint = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
        result[uid] = (row['revision'], fingerprint)
    return result


def request(auth, session, token, value):
    from password_auth import auth_lock, durable_json
    with auth.lock, auth_lock(auth.path):
        uid, _, _, state, _ = authenticated_account(auth, session, token)
        if value is not None:
            fields(value, {'expected_revision', 'draft'})
            expected = revision(value['expected_revision'])
            validate_draft(value['draft'])
        server_id = state['server_id']
        directory = auth.path.parent / DIRECTORY
        path = directory / (uid + '.json')
        try:
            row = read_record(path, server_id)
        except (ValueError, RecursionError) as exc:
            raise VaultError(503, 'Saved private draft is unavailable.') from exc
        absent = row is None
        if absent:
            row = {'server_id': server_id, 'revision': 0, 'draft': None}
        if value is not None:
            if expected != row['revision']:
                raise VaultError(409, 'The private draft revision changed.')
            row = {'server_id': server_id, 'revision': revision(expected + 1, 1),
                   'draft': value['draft']}
            if absent:
                directory.mkdir(mode=0o700, exist_ok=True)
                parent_fd = os.open(directory.parent, os.O_DIRECTORY)
                try:
                    os.fsync(parent_fd)
                finally:
                    os.close(parent_fd)
            durable_json(path, row)
        return {'version': 1, **row}
