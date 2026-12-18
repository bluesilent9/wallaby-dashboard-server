"""New saves round-trip read-only keys without a password; older archives still restore."""
import base64
import json
import os
from pathlib import Path

from bitaroo_credentials import BitarooStore, MAX_STORE
from bitaroo_api_sync import LedgerStore, PATH
from profile_archive import ProfileArchive, run
from profile_bitaroo_keys import BackupPassphraseRequired, CONTEXT, FILENAME, derive
from test_bitaroo_api_sync import ClientsHTTP, KEY


def seal_legacy(path,keys,active,server_id,passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt,nonce=os.urandom(16),os.urandom(12)
    payload=json.dumps({'keys':keys,'active':active},separators=(',',':')).encode()
    if len(payload)>MAX_STORE:
        raise ValueError('The Bitaroo key backup exceeds its size limit.')
    cipher=AESGCM(derive(passphrase,salt)).encrypt(nonce,payload,CONTEXT+server_id.encode('ascii'))
    encode=lambda data:base64.b64encode(data).decode('ascii')
    path.write_text(json.dumps({'version':1,'salt':encode(salt),'nonce':encode(nonce),
                                'ciphertext':encode(cipher)},separators=(',',':')),encoding='utf-8')
    path.chmod(0o600)


class BackupHTTP(ClientsHTTP):
    def test_passwordless_export_and_legacy_restore(self):
        import http.client
        import tempfile
        self.pool.bitaroo_sync.busy=lambda:True
        self.assertEqual(self.call(self.alice,PATH,{'kind':'personal','api_key':KEY,'enabled':True})[0],200)
        server_id=self.pool.auth.read()['server_id']
        store=BitarooStore(self.pool.preferences_path)
        self.addCleanup(store.path.unlink,missing_ok=True)
        keys=store.read(server_id)
        keys[self.bob_id]={'smsf':{'key':'Dormant.example-synthetic','generation':'a'*32}}
        store.save(server_id,keys)
        passphrase='Fixture profile passphrase for AES-GCM'
        self.assertEqual(self.call(None,'/api/profile/save')[0],403)
        headers={'X-Session-Token':self.alice}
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
        payload=json.loads((extracted/FILENAME).read_text())
        self.assertEqual(payload,{'version':2,'keys':keys,'active':[self.alice_id]})
        self.assertFalse((extracted/'.bitaroo-private').exists())
        self.assertEqual(extracted.joinpath('data/password-auth.json').read_bytes(),self.pool.auth.path.read_bytes())
        for file in extracted.rglob('*'):
            if file.is_file() and file.name!=FILENAME:
                self.assertNotIn(KEY.encode(),file.read_bytes())
                self.assertNotIn(b'Dormant.example-synthetic',file.read_bytes())
        plain=root/'plain'
        plain.mkdir()
        plain_config=plain/'config.cfg'
        ProfileArchive(plain_config).load('profile.7z',backup)
        self.assertEqual(BitarooStore(plain_config).read(server_id),keys)
        self.assertEqual(BitarooStore(plain_config).path.stat().st_mode & 0o777,0o600)
        plain_ledger=LedgerStore(plain_config).read()['accounts']
        self.assertEqual(plain_ledger[self.alice_id]['state'],'pending')
        self.assertFalse(plain_ledger.get(self.bob_id+':smsf',{}).get('activated'))
        self.assertEqual(store.read(server_id),keys)

        # Construct the old on-disk format independently of the new save path.
        from profile_archive import digest
        seal_legacy(extracted/FILENAME,keys,[self.alice_id],server_id,passphrase)
        manifest=extracted/'profile.json'
        value=json.loads(manifest.read_text())
        value['files'][FILENAME]=digest(extracted/FILENAME)
        manifest.write_text(json.dumps(value))
        legacy=root/'legacy.7z'
        run(['a','-t7z',str(legacy),'.'],cwd=extracted)
        backup=legacy.read_bytes()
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
