"""Real served vault dependencies and projection-only distributor funds."""
import copy,http.client,re,tempfile,threading,unittest
from pathlib import Path
from launch_wallaby_wallet_server import create_server
from reporting import render_html
from salary_planning import evaluate
from test_build24 import ctx,inputs,wallet
ROOT=Path(__file__).resolve().parents[1]
class Assets(unittest.TestCase):
 def test_live_and_export_bundle_put_vault_dependencies_before_builder(self):
  for html in (render_html(),render_html({'financial_year':'2027–28'})):
   estimator=html.index('window.WallabyVaultEstimator=');inline=html.index('window.WallabyInlineVault=');builder=html.index('window.WallabyBuilder=')
   self.assertLess(estimator,inline);self.assertLess(inline,builder)
   self.assertNotIn('src="/assets/inline_vault.js"',html);self.assertNotIn('src="/assets/vault_estimator.js"',html)
 def test_actual_http_serves_every_declared_script_including_inline_vault(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);server,pool=create_server(root/'sessions',0,root/'config.cfg',ipv6=False);pool.nodes.health.closed=True
   thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
   try:
    for path in sorted(set(re.findall(r'<script[^>]+src="([^"]+)"',(ROOT/'index.html').read_text())+['/assets/inline_vault.js'])):
     connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5);connection.request('GET',path);response=connection.getresponse();body=response.read();connection.close()
     self.assertEqual(response.status,200,path);self.assertIn('javascript',response.getheader('Content-Type'),path)
     if path=='/assets/inline_vault.js':self.assertIn(b'window.WallabyInlineVault=',body)
   finally:server.shutdown();server.server_close();thread.join(3)
class Salary(unittest.TestCase):
 def test_distributor_balance_never_enters_any_projection_or_tax_calculation(self):
  for owner in ('a','b'):
   with self.subTest(owner=owner):
    empty=ctx([wallet(),wallet('distributor','0',owner=owner,cost='0')]);funded=copy.deepcopy(empty)
    funded['wallets'][1].update(btc='999',cash_aud='700000',cost_basis_aud=None,planning_lots=[])
    original=copy.deepcopy(funded);value=inputs(distribution_id='distributor',target_age=40,base_pay='5000')
    before=evaluate(empty,value);after=evaluate(funded,value)
    self.assertTrue(before['tax_complete']);self.assertEqual(before,after);self.assertEqual(funded,original)
    self.assertEqual([r['id'] for r in after['sources']],['source'])
    self.assertTrue(all(r['id']=='source' for day in after['funding_paydays'] for r in day['sources']))
 def test_distributor_cannot_also_be_a_selected_source(self):
  with self.assertRaisesRegex(ValueError,'different from every funding source'):evaluate(ctx(),inputs(distribution_id='source'))
if __name__=='__main__':unittest.main()
