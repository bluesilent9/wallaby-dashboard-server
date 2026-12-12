"""Persistence and rejection regressions for the Desktop encrypted vault."""
import base64
import copy
import os
from pathlib import Path
import secrets
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop_template_vault import PATH, VaultError, current_binding, request
from password_auth import PasswordAuth, SUITE
from preferences import FamilyStore
from profile_archive import ProfileArchive


class VaultPersistence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root/'config.cfg'
        family = FamilyStore(self.config)
        self.uid = family.save_user('Example', 'green', revision=0)['users'][0]['id']
        self.auth = PasswordAuth(self.config)
        self.token = 'fixture-token'
        self.session = SimpleNamespace(password_authenticated=True, token=self.token,
                                       user_id=self.uid, user=lambda: {'id': self.uid})
        self.auth.save({'version': 1, 'server_id': 'a'*64, 'setup': 'fake-setup',
                        'users': {self.uid: {'suite': SUITE, 'record': 'fake-record'}}})
        self.auth.admit_login(self.token, self.uid)
        self.login = self.auth.logins[self.token]
        self.login.update(binding=current_binding(self.auth.read(), self.uid), proved_at=time.monotonic())
        self.vault = {'vault_id':'b'*32,'wrap':{'salt':self.binary(16),'nonce':self.binary(24),'ciphertext':self.binary(48)},
                      'data':{'nonce':self.binary(24),'ciphertext':self.binary(18)}}
        self.call(PATH, {'expected_revision': 0, 'envelope': self.vault})

    @staticmethod
    def binary(size):
        return base64.urlsafe_b64encode(secrets.token_bytes(size)).decode().rstrip('=')

    def call(self, path, value=None):
        return request(self.auth,self.session,self.token,path,value)

    def rewrap(self):
        new = copy.deepcopy(self.vault)
        new['wrap']['salt'] = self.binary(16)
        return new

    def test_atomic_failure_and_restart(self):
        before = self.auth.path.read_bytes()
        path = PATH+'/password/commit'
        proof = {'id':'fixture','request':'fake-proof','expected_revision':1,'envelope':self.rewrap()}
        for failure in ('replace','directory-sync'):
            with self.subTest(failure=failure):
                self.auth.changes['fixture'] = {'token':self.token,'uid':self.uid,'next':'commit',
                                                'expires':time.monotonic()+30,'binding':self.login['binding'],
                                                'record':'candidate-record','state':'fixture-proof-state'}
                real_sync = os.fsync
                def fail_second_sync(fd):
                    if os.path.isdir(f'/proc/self/fd/{fd}') and not fail_second_sync.failed:
                        fail_second_sync.failed = True
                        raise OSError('injected directory sync error')
                    real_sync(fd)
                fail_second_sync.failed = False
                injection = (patch('password_auth.os.replace',side_effect=OSError('injected rename error'))
                             if failure=='replace' else patch('password_auth.os.fsync',side_effect=fail_second_sync))
                with patch('password_auth.opaque'), injection, self.assertRaises(OSError):
                    self.call(path,proof)
                self.assertEqual(self.auth.path.read_bytes(),before)
                self.assertEqual(PasswordAuth(self.config).read()['template_vaults'][self.uid]['revision'],1)
                self.assertNotIn('fixture',self.auth.changes)

    def test_freshness_bound_and_generation_recheck(self):
        self.login['proved_at'] -= 121
        with self.assertRaises(VaultError) as cm:self.call(PATH+'/password/begin',{'request':'fake-proof'})
        self.assertEqual(cm.exception.status,428)
        PasswordAuth(self.config).reset_account(self.uid)
        with self.assertRaises(VaultError):self.call(PATH,{'expected_revision':1,'envelope':self.vault})
        self.assertFalse(self.auth.touch_login(self.token))
        self.assertEqual(self.auth.read()['template_vaults'][self.uid]['envelope'],self.vault)

    def test_rejects_invalid_cas_payloads_without_mutating(self):
        before = self.auth.path.read_bytes()
        new = self.rewrap()
        new['data']['nonce'] = self.binary(24)
        bad_id = {**self.vault,'vault_id':'f'*32}
        bad_encoding = copy.deepcopy(self.vault)
        bad_encoding['wrap']['salt'] += '='
        for expected, blob in ((True,self.vault),(0,self.vault),(1,new),(1,bad_id),(1,bad_encoding),(1,None)):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                self.call(PATH,{'expected_revision':expected,'envelope':blob})
        self.assertEqual(before,self.auth.path.read_bytes())

    def test_profile_backup_preserves_pair_and_rejects_unrelated_import(self):
        source = ProfileArchive(self.config)
        backup = source.save()
        target_config = self.root/'restored/config.cfg'
        FamilyStore(target_config)
        ProfileArchive(target_config).load('profile.7z',backup)
        self.assertEqual(PasswordAuth(target_config).read(),self.auth.read())
        outsider = self.root/'other/config.cfg'
        FamilyStore(outsider).save_user('Other account','blue',revision=0)
        with self.assertRaisesRegex(ValueError,'remove an existing account'):
            source.load('profile.7z',ProfileArchive(outsider).save())
        self.assertEqual(PasswordAuth(target_config).read(),self.auth.read())
