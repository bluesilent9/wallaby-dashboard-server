"""Desktop pre-login chooser data, optional birthdays and existing boundaries."""
import copy,http.client,json,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
from launch_wallaby_wallet_server import create_server
from preferences import FamilyStore

class AccountChooser(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.config=self.root/'config.cfg';store=FamilyStore(self.config)
  store.save_user('Dated user','green',revision=0,date_of_birth='03/03/1993');store.save_user('Undated user','blue',revision=1)
  self.saved=store.snapshot();self.server,self.pool=create_server(self.root/'sessions',0,self.config,ipv6=False);self.pool.nodes.health.closed=True
  threading.Thread(target=self.server.serve_forever,daemon=True).start();self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown);self.session=self.pool.create()
 def get(self,headers=None,token=True):
  h={'X-Session-Token':self.session.token} if token else {};h.update(headers or {});c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5);c.request('GET','/api/family',headers=h);r=c.getresponse();out=r.status,dict(r.getheaders()),json.loads(r.read());c.close();return out
 def test_prelogin_stored_date_is_exact_and_absent_date_is_omitted(self):
  before=self.config.read_bytes();status,h,data=self.get();self.assertEqual(status,200);self.assertEqual(h['Cache-Control'],'no-store');self.assertIsNone(data['user'])
  dated,undated=data['users'];self.assertEqual(dated['date_of_birth'],'03/03/1993');self.assertNotIn('date_of_birth',undated);self.assertEqual(data['users'],self.saved['users']);self.assertEqual(self.config.read_bytes(),before)
 def test_prelogin_allowlist_still_excludes_other_account_and_profile_data(self):
  saved=copy.deepcopy(self.saved)
  for u in saved['users']:u.update(password='NEVER-RETURN',credential_record='NEVER-RETURN',hidden_profile='NEVER-RETURN')
  saved['private_profile']='NEVER-RETURN'
  with patch('launch_wallaby_wallet_server.FamilyStore.snapshot',return_value=saved):data=self.get()[2]
  self.assertNotIn('NEVER-RETURN',json.dumps(data));self.assertEqual(set(data['users'][0]),{'id','name','colour','gender','date_of_birth'});self.assertEqual(set(data['users'][1]),{'id','name','colour','gender'});self.assertEqual(data['ownership'],[]);self.assertEqual(data['descriptors'],{'wallets':[]});self.assertEqual(data['builders'],{})
 def test_session_and_host_origin_boundaries_still_apply(self):
  self.assertEqual(self.get(token=False)[0],403)
  for headers in ({'X-Session-Token':'invalid'},{'Host':'attacker.invalid'},{'Origin':'https://attacker.invalid'}):self.assertEqual(self.get(headers=headers)[0],403)
 def test_authenticated_family_account_records_are_unchanged(self):
  self.session.user_id=self.saved['users'][0]['id'];status,_,data=self.get();self.assertEqual(status,200);self.assertEqual(data['user'],self.saved['users'][0]);self.assertEqual(data['users'],self.saved['users']);self.assertEqual(FamilyStore(self.config).snapshot(),self.saved)
if __name__=='__main__':unittest.main()
