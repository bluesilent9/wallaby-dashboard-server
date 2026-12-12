"""Installed Desktop capability contract: authenticated, read-only and live."""
import http.client,json,os,subprocess,tempfile,threading,time,unittest
from pathlib import Path
from unittest.mock import patch
from launch_wallaby_wallet_server import create_server
from preferences import FamilyStore
from node_health import classify
from nodes import DISCONNECT_SECONDS
import test_wallet_server2 as password_fixture

PATH='/api/client/v1/capabilities'
class Capabilities(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.config=self.root/'config.cfg'
  family=FamilyStore(self.config);family.save_user('Invented user','green',revision=0);self.uid=family.snapshot()['users'][0]['id']
  self.server,self.pool=create_server(self.root/'sessions',0,self.config,ipv6=False);self.pool.nodes.health.closed=True
  self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
  self.session=self.pool.create();self.session.user_id=self.uid
  # Identity already established at password setup; reads must not recreate it.
  with patch('password_auth.opaque',return_value='invented-server-setup'):self.identity=self.pool.auth.state()['server_id']
 def get(self,path=PATH,token=True,headers=None):
  h={'X-Session-Token':self.session.token} if token else {};h.update(headers or {});c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5);c.request('GET',path,headers=h);r=c.getresponse();result=r.status,dict(r.getheaders()),json.loads(r.read());c.close();return result
 def node(self,ready=None):
  r=self.pool.nodes.register('02:00:00:00:00:11','invented-desktop',{'version':1,'methods':['getblockchaininfo']},'2.0.0~dev106');token=r['connection_token']
  if ready is not None:self.pool.nodes.health.values[token]=classify({'chain':'main','blocks':100 if ready else 90,'headers':100,'initialblockdownload':not ready})
  return token
 def test_exact_contract_and_existing_opaque_identity(self):
  status,headers,data=self.get();self.assertEqual(status,200);self.assertEqual(headers['Content-Type'],'application/json');self.assertEqual(headers['Cache-Control'],'no-store')
  self.assertEqual(data,{'protocol':'wallaby-wallet-client','version':1,'server_id':self.identity,'transaction_preparation_version':1,'transaction_workflow_version':2,'transaction_workflow_index_version':1,'transaction_workflow_auto_send_version':1,'salary_vault_version':1,'transaction_workflow_unconfirmed_cancel':True,'transaction_preview_inputs_version':1,'node_connected':False,'node_ready_for_builders':False})
 def test_workspace_token_without_login_is_not_enough(self):
  self.session.user_id=None;self.assertEqual(self.get()[0],401)
 def test_missing_invalid_and_expired_sessions(self):
  self.assertEqual(self.get(token=False)[0],403);self.assertEqual(self.get(headers={'X-Session-Token':'invalid'})[0],403)
  self.pool.close(self.session.token);self.assertEqual(self.get()[0],403)
 def test_host_origin_checks_still_apply(self):
  for h in ({'Host':'attacker.invalid'},{'Origin':'https://attacker.invalid'},{'Origin':'null'}):self.assertEqual(self.get(headers=h)[0],403)
 def test_unknown_protocol_versions_return_json_errors(self):
  for path in ('/api/client/v2/capabilities','/api/client/v1/unknown'):
   status,headers,data=self.get(path);self.assertEqual(status,404);self.assertEqual(headers['Content-Type'],'application/json');self.assertIn('error',data)
 def test_connected_syncing_is_distinct_from_ready(self):
  token=self.node(False);self.assertTrue(self.get()[2]['node_connected']);self.assertFalse(self.get()[2]['node_ready_for_builders'])
  self.pool.nodes.health.values[token]=classify({'chain':'main','blocks':100,'headers':100,'initialblockdownload':False});self.assertTrue(self.get()[2]['node_ready_for_builders'])
 def test_checking_or_stale_health_never_unlocks_builders(self):
  token=self.node();self.assertTrue(self.get()[2]['node_connected']);self.assertFalse(self.get()[2]['node_ready_for_builders'])
  self.node_health=classify({'chain':'main','blocks':100,'headers':100,'initialblockdownload':False});self.node_health['checked_at']=time.monotonic()-61;self.pool.nodes.health.values[token]=self.node_health;self.assertFalse(self.get()[2]['node_ready_for_builders'])
 def test_expired_connection_and_remembered_node_do_not_count(self):
  token=self.node(True);self.pool.nodes.connections[token]['seen']=self.pool.nodes.clock()-DISCONNECT_SECONDS
  data=self.get()[2];self.assertFalse(data['node_connected']);self.assertFalse(data['node_ready_for_builders']);self.assertTrue(self.pool.nodes._read()['nodes'])
 def test_busy_and_conflicting_nodes_never_report_ready(self):
  token=self.node(True);node=self.pool.nodes.connections[token]['node_id'];self.pool.nodes.hub.transfers.busy.add(node)
  self.assertFalse(self.get()[2]['node_ready_for_builders']);self.pool.nodes.hub.transfers.busy.clear()
  self.pool.nodes.register('02:00:00:00:00:11','invented-desktop',{'version':1,'methods':['getblockchaininfo']},'2.0.0~dev106');self.assertFalse(self.get()[2]['node_ready_for_builders'])
 def test_polling_starts_no_work_or_notification_changes(self):
  self.node(True);before={p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()};page=self.session.current_page
  with patch.object(self.pool.nodes.health,'refresh',side_effect=AssertionError('health polling')),patch.object(self.pool.nodes.rpc,'call',side_effect=AssertionError('RPC')),patch.object(self.pool.discovery,'reset',side_effect=AssertionError('discovery')):
   for _ in range(3):self.assertEqual(self.get()[0],200)
  after={p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()};self.assertEqual(before,after);self.assertEqual(page,self.session.current_page)
 def test_absent_auth_identity_is_not_created_by_endpoint(self):
  self.pool.auth.path.unlink();self.assertEqual(self.get()[0],503);self.assertFalse(self.pool.auth.path.exists())
 def test_browser_index_and_assets_are_removed(self):
  for path in ('/','/index.html','/assets/app.js','/assets/password_auth.js'):
   self.assertEqual(self.get(path)[0],404)


class DesktopIntegration(unittest.TestCase):
 @unittest.skipUnless(os.environ.get('WALLABY_DESKTOP_SOURCE'),'Set WALLABY_DESKTOP_SOURCE for installed Desktop adapter integration.')
 def test_actual_desktop_adapter_login_and_capabilities(self):
  f=password_fixture.Passwords();f.setUp();self.addCleanup(f.doCleanups);f.enroll()
  server,pool=create_server(f.root/'sessions',0,f.config);pool.nodes.health.closed=True
  threading.Thread(target=server.serve_forever,daemon=True).start();self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
  script=Path(__file__).with_name('desktop32_integration.py')
  env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')
  r=subprocess.run(['python3',str(script),os.environ['WALLABY_DESKTOP_SOURCE'],str(server.server_port),f.uid,f.password,str(Path(__file__).with_name('opaque_client.cjs'))],env=env,capture_output=True,text=True,timeout=45)
  self.assertEqual(r.returncode,0,r.stdout+r.stderr);self.assertIn('Desktop OPAQUE login and capability validation passed',r.stdout)
if __name__=='__main__':unittest.main()
