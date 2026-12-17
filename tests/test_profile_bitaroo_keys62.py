"""Bitaroo API keys are passphrase protected in an actual profile archive."""
import base64
import json
from pathlib import Path

from bitaroo_credentials import BitarooStore
from bitaroo_api_sync import LedgerStore, PATH
from profile_archive import ProfileArchive, run
from profile_bitaroo_keys import BackupPassphraseRequired, FILENAME, HEADER
from test_bitaroo_api_sync import ClientsHTTP, KEY


class BackupHTTP(ClientsHTTP):
    def test_backup_has_encrypted_keys_and_restore_rechecks_only_active_slots(self):
        import http.client
        import tempfile
        self.pool.bitaroo_sync.busy=lambda:True
        self.assertEqual(self.call(self.alice,PATH,{'kind':'personal','api_key':KEY,'enabled':True})[0],200)
        manager=ProfileArchive(self.pool.preferences_path)
        server_id=self.pool.auth.read()['server_id']
        store=BitarooStore(self.pool.preferences_path)
        self.addCleanup(store.path.unlink,missing_ok=True)
        keys=store.read(server_id)
        keys[self.bob_id]={'smsf':{'key':'Dormant.example-synthetic','generation':'a'*32}}
        store.save(server_id,keys)
        self.assertEqual(self.call(self.alice,'/api/profile/save')[0],428)
        passphrase='Fixture profile passphrase for AES-GCM'
        headers={'X-Session-Token':self.alice,HEADER:base64.urlsafe_b64encode(passphrase.encode()).decode().rstrip('=')}
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=20)
        try:
            conn.request('GET','/api/profile/save',headers=headers)
            response=conn.getresponse()
            backup=response.read()
        finally:conn.close()
        self.assertEqual(response.status,200)
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        archive=root/'profile.7z'
        archive.write_bytes(backup)
        extracted=root/'extracted'
        run(['x','-y','-o'+str(extracted),str(archive)])
        envelope=json.loads((extracted/FILENAME).read_text())
        self.assertEqual(set(envelope),{'version','nonce','salt','ciphertext'})
        for file in extracted.rglob('*'):
            if file.is_file():
                self.assertNotIn(KEY.encode(),file.read_bytes())
                self.assertNotIn(b'Dormant.example-synthetic',file.read_bytes())
        config=root/'config.cfg'
        restored=ProfileArchive(config)
        with self.assertRaises(BackupPassphraseRequired):
            restored.load('profile.7z',backup)
        with self.assertRaisesRegex(ValueError,'Wrong Bitaroo backup passphrase'):
            restored.load('profile.7z',backup,'This is a wrong passphrase')
        self.assertFalse(config.exists())
        restored.load('profile.7z',backup,passphrase)
        self.assertEqual(BitarooStore(config).read(server_id),keys)
        accounts=LedgerStore(config).read()['accounts']
        self.assertEqual(accounts[self.alice_id]['state'],'pending')
        self.assertFalse(accounts.get(self.bob_id+':smsf',{}).get('activated'))
        self.assertEqual(BitarooStore(config).path.stat().st_mode & 0o777,0o600)
        self.assertEqual(BitarooStore(config).root.stat().st_mode & 0o777,0o700)
        self.assertEqual(store.read(server_id),keys)
