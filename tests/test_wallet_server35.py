"""Private draft CAS, durability and profile replacement boundaries."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_template_vault import MAX_REVISION, VaultError
from desktop_transaction_draft import DIRECTORY, request
from password_auth import PasswordAuth, durable_json
from preferences import FamilyStore
from profile_archive import ProfileArchive
import test_wallet_server34 as fixture


class DraftPersistence(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.VaultPersistence()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.auth = self.fixture.auth
        self.path = self.auth.path.parent / DIRECTORY / (self.fixture.uid + '.json')
        self.cipher = self.fixture.vault['data']

    def call(self, value=None):
        return request(self.auth, self.fixture.session, self.fixture.token, value)

    def write(self, revision, draft):
        return self.call({'expected_revision':revision,'draft':draft})

    def test_conflict_and_clear_survive_fresh_store_read(self):
        self.assertEqual(self.call()['revision'],0)
        self.write(0,self.cipher)
        cleared=self.write(1,None)
        self.auth=PasswordAuth(self.fixture.config)
        self.auth.logins.update(self.fixture.auth.logins)
        self.assertEqual(self.call(),cleared)
        self.assertEqual(cleared['revision'],2)
        with self.assertRaises(VaultError) as err:self.write(1,self.cipher)
        self.assertEqual(err.exception.status,409)
        self.assertEqual(self.call(),cleared)

    def test_validation_overflow_failed_write_and_revoked_credentials(self):
        first=self.write(0,self.cipher)
        for invalid in (True,-1,MAX_REVISION+1):
            with self.assertRaises(ValueError):self.write(invalid,self.cipher)
        with self.assertRaises(ValueError):self.write(1,{**self.cipher,'extra':0})
        with self.assertRaises(ValueError):self.write(1,{**self.cipher,'nonce':self.cipher['nonce']+'='})
        with patch('password_auth.os.replace',side_effect=OSError('injected')), self.assertRaises(OSError):
            self.write(1,None)
        self.assertEqual(self.call(),first)
        durable_json(self.path,{k:v for k,v in {**first,'revision':MAX_REVISION}.items() if k!='version'})
        with self.assertRaises(ValueError):self.write(MAX_REVISION,None)
        before=self.path.read_bytes()
        PasswordAuth(self.fixture.config).reset_account(self.fixture.uid)
        with self.assertRaises(VaultError):self.write(MAX_REVISION,None)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)

    def test_archive_preserves_cipher_and_rejects_rollback_of_clear(self):
        archive=ProfileArchive(self.fixture.config)
        self.write(0,self.cipher)
        old=archive.save()
        cleared=self.write(1,None)
        with self.assertRaisesRegex(ValueError,'roll back'):
            archive.load('profile.7z',old)
        self.assertEqual(self.call(),cleared)
        with tempfile.TemporaryDirectory() as root:
            config=Path(root)/'config.cfg'
            FamilyStore(config)
            ProfileArchive(config).load('profile.7z',archive.save())
            restored=PasswordAuth(config)
            restored.logins.update(self.auth.logins)
            result=request(restored,self.fixture.session,self.fixture.token,None)
            self.assertEqual(result,cleared)
