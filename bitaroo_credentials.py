"""Status and explicit deletion of pre-existing Bitaroo API keys."""
import json
import os
import re
import stat

from desktop_template_vault import authenticated_account
from password_auth import auth_lock, durable_json
from storage import storage_lock

PRIVATE_DIRECTORY = '.bitaroo-private'
CREDENTIALS = '/api/client/v1/bitaroo/credentials'
ACCOUNTS = ('personal', 'smsf')
MAX_STORE = 256 * 1024
KEY_FORMAT = re.compile(r'[!-~]{1,128}\.[!-~]{1,384}')


def private_path(path, directory):
    info = path.lstat()
    match = stat.S_ISDIR if directory else stat.S_ISREG
    if not match(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise OSError('Bitaroo credential storage permissions are invalid.')


class BitarooStore:
    def __init__(self, config):
        self.config = config
        self.root = config.parent / PRIVATE_DIRECTORY
        self.path = self.root / 'credentials.json'

    def read(self, server_id):
        try:
            private_path(self.root, directory=True)
            private_path(self.path, directory=False)
            with self.path.open('rb') as handle:
                raw = handle.read(MAX_STORE + 1)
        except FileNotFoundError:
            return {}
        if len(raw) > MAX_STORE:
            raise ValueError('Bitaroo credential store exceeds the size limit.')
        value = json.loads(raw)
        if (not isinstance(value, dict) or set(value) != {'version', 'server_id', 'users'}
                or type(value['version']) is not int or value['version'] != 1
                or not isinstance(value['server_id'], str) or not re.fullmatch(r'[0-9a-f]{64}', value['server_id'])
                or not isinstance(value['users'], dict) or len(value['users']) > 128):
            raise ValueError('Invalid Bitaroo credential storage.')
        for uid, slots in value['users'].items():
            if not re.fullmatch(r'[0-9a-f]{32}', uid) or not isinstance(slots, dict) or set(slots) - set(ACCOUNTS):
                raise ValueError('Invalid Bitaroo credential slot.')
            for row in slots.values():
                if (not isinstance(row, dict) or set(row) != {'key', 'generation'}
                        or not isinstance(row['key'], str) or not KEY_FORMAT.fullmatch(row['key'])
                        or not isinstance(row['generation'], str)
                        or not re.fullmatch(r'[0-9a-f]{32}', row['generation'])):
                    raise ValueError('Invalid Bitaroo credential record.')
        return value['users'] if value['server_id'] == server_id else {}

    def save(self, server_id, users):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_path(self.root, directory=True)
        durable_json(self.path, {'version': 1, 'server_id': server_id, 'users': users})


def status(slots):
    return {'version': 1, 'accounts': {account: {'configured': account in slots} for account in ACCOUNTS}}


def request(auth, session, token, data):
    if data is not None and (set(data) != {'action', 'account'} or data['action'] != 'delete'
                             or data['account'] not in ACCOUNTS):
        raise ValueError('Only explicit legacy key deletion is available.')
    store = BitarooStore(auth.config)
    with auth.lock, auth_lock(auth.path), storage_lock(store.config):
        uid, _, _, state, _ = authenticated_account(auth, session, token)
        server_id = state['server_id']
        try:
            saved = store.read(server_id)
            slots = saved.get(uid, {})
            if data is not None and slots.pop(data['account'], None) is not None:
                if not slots:
                    saved.pop(uid)
                store.save(server_id, saved)
        except (ValueError, OSError, RecursionError) as exc:
            from desktop_template_vault import VaultError
            raise VaultError(503, 'The legacy Bitaroo key store is unavailable.') from exc
        return status(slots)
