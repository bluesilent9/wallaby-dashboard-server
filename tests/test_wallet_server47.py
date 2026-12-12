"""Encrypted Bitaroo login vault HTTP, persistence and archive regressions."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from bitaroo_credentials import BitarooStore, CREDENTIALS
from bitaroo_login_vault import PREFIX, SUITE, records, DIRECTORY
from profile_archive import ProfileArchive
from test_wallet_server45 import ClientsHTTP as InventoryFixture

PERSONAL = PREFIX + '/personal'
SMSF = PREFIX + '/smsf'


def b64(byte, size):
    return base64.urlsafe_b64encode(bytes([byte]) * size).decode().rstrip('=')


def envelope(byte=1):
    return {'suite':SUITE,'salt':b64(byte,16),'nonce':b64(byte,12),'ciphertext':b64(byte,96)}


class LoginVaultHTTP(InventoryFixture):
    def setUp(self):
        super().setUp()
        directory = self.pool.auth.path.parent / DIRECTORY
        for path in directory.glob('*.json'):
            path.unlink()

    def save(self, token=None, path=PERSONAL, revision=0, payload=None):
        return self.call(token or self.alice,path,{'action':'save','expected_revision':revision,
                                                   'envelope':payload or envelope()})

    def delete(self, revision, path=PERSONAL):
        return self.call(self.alice,path,{'action':'delete','expected_revision':revision})

    def test_scope_revision_and_idempotent_delete(self):
        caps = self.call(self.alice,'/api/client/v1/capabilities')[1]
        self.assertEqual(caps['bitaroo_login_vault_version'],1)
        self.assertNotIn('bitaroo_export_version',caps)
        self.assertEqual(self.save()[1]['revision'],1)
        self.assertEqual(self.save(path=SMSF,payload=envelope(2))[1]['revision'],1)
        for target in (PERSONAL,SMSF):
            self.assertIsNone(self.call(self.bob,target)[1]['envelope'])
        self.assertEqual(self.save()[0],409)
        self.assertEqual(self.delete(0)[0],409)
        self.assertEqual(self.delete(1)[1]['revision'],2)
        self.assertEqual(self.delete(2)[1]['revision'],2)
        self.assertIsNone(self.call(self.alice,PERSONAL)[1]['envelope'])
        self.assertEqual(self.call(self.alice,SMSF)[1]['envelope'],envelope(2))
        self.assertEqual(self.save(revision=0)[0],409)
        self.assertEqual(self.save(revision=2)[1]['revision'],3)

    def test_envelope_and_http_boundary(self):
        self.assertEqual(self.call(None,PERSONAL)[0],403)
        self.assertEqual(self.call(self.alice,PERSONAL+'?account=smsf')[0],400)
        self.assertEqual(self.call(self.alice,PREFIX+'/other')[0],404)
        self.assertEqual(self.call(self.alice,PERSONAL,headers={'Origin':'http://localhost'})[0],403)
        for extra in ('email','password','totp','cookie','token'):
            self.assertEqual(self.save(payload={**envelope(), extra:'SYNTHETIC-NOT-A-VAULT'})[0],400)
        self.assertEqual(self.save(payload={**envelope(),'ciphertext':b64(4,4097)})[0],400)
        self.assertEqual(self.save(payload={**envelope(),'nonce':b64(2,12)+'='})[0],400)
        self.assertEqual(self.call(self.alice,PERSONAL,{'action':'save','expected_revision':0,
                                                       'envelope':envelope(),'user_id':self.bob_id})[0],400)
        self.assertNotIn('SYNTHETIC-NOT-A-VAULT',self.pool.nodes.log_text())
        self.assertEqual(self.call(self.alice,PERSONAL)[1]['revision'],0)

    def test_concurrent_compare_and_swap_and_storage_failure(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes=list(executor.map(lambda byte:self.save(payload=envelope(byte))[0],(1,2)))
        self.assertEqual(sorted(outcomes),[200,409])
        saved=self.call(self.alice,PERSONAL)[1]
        with patch('bitaroo_login_vault.durable_json',side_effect=OSError('synthetic write outage')):
            self.assertEqual(self.save(revision=1,payload=envelope(3))[0],503)
        self.assertEqual(self.call(self.alice,PERSONAL)[1],saved)

    def test_backup_round_trip_and_restore_rejects_deleted_slot_rollback(self):
        self.assertEqual(self.save()[0],200)
        self.assertEqual(self.save(path=SMSF,payload=envelope(2))[0],200)
        config=self.pool.preferences_path
        server_id=self.pool.auth.read()['server_id']
        legacy=BitarooStore(config)
        fake_key='SyntheticLegacy.fake-secret-example'
        legacy.save(server_id,{self.alice_id:{'personal':{'key':fake_key,'generation':'a'*32}}})
        self.addCleanup(legacy.path.unlink,missing_ok=True)
        profile=ProfileArchive(config)
        old=profile.save()
        self.assertEqual(self.delete(1)[0],200)
        with self.assertRaisesRegex(ValueError,'roll back a Bitaroo'):
            profile.load('profile.7z',old)
        self.assertIsNone(self.call(self.alice,PERSONAL)[1]['envelope'])
        current=profile.save()
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        restored=root/'config.cfg'
        ProfileArchive(restored).load('profile.7z',current)
        saved=records(root/'data'/DIRECTORY,server_id,{self.alice_id,self.bob_id})
        self.assertEqual(saved[self.alice_id,'personal']['revision'],2)
        self.assertIsNone(saved[self.alice_id,'personal']['envelope'])
        self.assertEqual(saved[self.alice_id,'smsf']['envelope'],envelope(2))
        self.assertEqual(BitarooStore(restored).read(server_id),{})
        self.assertEqual(legacy.read(server_id)[self.alice_id]['personal']['key'],fake_key)

    def test_legacy_export_retired_cleanup_is_explicit(self):
        legacy=BitarooStore(self.pool.preferences_path)
        sid=self.pool.auth.read()['server_id']
        row={'key':'SyntheticLegacy.fake-secret-example','generation':'a'*32}
        legacy.save(sid,{self.alice_id:{'personal':row,'smsf':row},self.bob_id:{'smsf':row}})
        self.addCleanup(legacy.path.unlink,missing_ok=True)
        self.assertTrue(self.call(self.alice,CREDENTIALS)[1]['accounts']['personal']['configured'])
        self.assertFalse(self.call(self.bob,CREDENTIALS)[1]['accounts']['personal']['configured'])
        self.assertEqual(self.call(self.alice,CREDENTIALS,{'action':'save','account':'personal','key':row['key']})[0],400)
        self.assertEqual(self.call(self.alice,'/api/client/v1/bitaroo/export',{'account':'personal'})[0],404)
        response=self.call(self.alice,CREDENTIALS,{'action':'delete','account':'personal'})
        self.assertEqual(response[0],200)
        self.assertNotIn(row['key'],json.dumps(response))
        self.assertEqual(legacy.read(sid),{self.alice_id:{'smsf':row},self.bob_id:{'smsf':row}})
