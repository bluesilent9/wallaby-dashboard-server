"""After-sharing salary figures and exact-node restoration availability."""
import copy,unittest
from decimal import Decimal as D
from unittest.mock import patch
from salary_graph import allocate,gross_salaries,clean_graph
from wallet_retirement import restore_status
from wallet_lifecycle import request_restore
import test_build90 as lifecycle_fixtures

class Salaries(unittest.TestCase):
 def plan(self,people,edges=(),tax='200'):
  inputs={'people':people,'allocations':list(edges),'asset_base_id':'a','asset_multiple':'0','asset_enabled':False}
  result=allocate(D('800'),inputs,[{'id':p['id'],'name':p['id']} for p in people]);gross_salaries(result,D(tax));return result
 def test_onward_sharing_subtracted_from_both_figures(self):
  r=self.plan([{'id':'a','target':'800','multiplier':'1'},{'id':'b','target':'0','multiplier':'1'},{'id':'c','target':'0','multiplier':'1'}],[{'from':'a','to':'b','share':'50'},{'from':'b','to':'c','share':'25'}])
  self.assertEqual([(D(p['gross_salary_aud']),D(p['retained_aud'])) for p in r['people']],[(D(500),D(400)),(D(375),D(300)),(D(125),D(100))])
 def test_automatic_zero_target_and_multiplier(self):
  r=self.plan([{'id':'a','target':'100','multiplier':'2'},{'id':'b','target':'0','multiplier':'1'}]);self.assertEqual([D(p['gross_salary_aud']) for p in r['people']],[D(250),D(750)])
 def test_surplus_keeps_its_tax_share(self):
  r=self.plan([{'id':'a','target':'200','multiplier':'1'}]);self.assertEqual(D(r['people'][0]['gross_salary_aud']),D(250))
 def test_unknown_salary_stays_unknown(self):
  r={'people':[{'retained_aud':None}]};gross_salaries(r,None);self.assertIsNone(r['people'][0]['gross_salary_aud'])
 def test_blank_values_normalize(self):
  p,_=clean_graph({'people':[{'id':'a','target':'','multiplier':''}]},lambda value,*args:D(value));self.assertEqual(p,[{'id':'a','target':'0','multiplier':'1'}])

class RestoreControls(unittest.TestCase):
 def setUp(self):
  self.f=lifecycle_fixtures.Lifecycle();self.f.setUp();self.addCleanup(self.f.doCleanups);self.hub=self.f.hub;self.key=self.f.key;self.node=self.f.a;self.user=self.f.f.user
 def status(self):return restore_status(self.hub,self.hub.read()['requests'][self.key],self.node)
 def test_online_original_is_available(self):self.assertTrue(self.status()['can_restore'])
 def test_missing_original_and_archive_are_not_available(self):
  wallet=self.hub.inventories[self.node]['wallets'][0];wallet['archive_id']='loaded-disc';self.assertFalse(self.status()['can_restore']);self.assertIn('not detected',self.status()['restore_block_reason'])
 def test_offline_takes_precedence_and_request_is_rejected_without_mutation(self):
  self.hub.registry.connections.clear();before=self.hub.read();self.assertEqual(self.status()['restore_block_reason'],'Node offline')
  with self.assertRaisesRegex(ValueError,'Node offline'):request_restore(self.hub,self.user,self.key,True,node_id=self.node)
  self.assertEqual(self.hub.read(),before)
 def test_unverified_inventory_is_disabled(self):
  self.hub.inventories[self.node].update(loaded_complete=False,complete=False);self.assertIn('not been verified',self.status()['restore_block_reason'])
 def test_unassigned_node_is_rejected(self):
  with self.assertRaisesRegex(ValueError,'assigned'):request_restore(self.hub,self.user,self.key,True,node_id='invented')
 def test_deleted_original_is_disabled_even_with_lingering_inventory(self):
  root=self.hub.read()['requests'][self.key]
  with patch('wallet_retirement.latest_delete',return_value={'result':{'wallet_deleted':True}}):
   self.assertEqual(self.status()['restore_block_reason'],'Original wallet already deleted')
   with self.assertRaisesRegex(ValueError,'already deleted'):request_restore(self.hub,self.user,self.key,True,node_id=self.node)
 def test_global_restore_without_node_remains_supported(self):
  self.hub.registry.connections.clear()
  with patch('wallet_lifecycle.advance_restore'):self.assertTrue(request_restore(self.hub,self.user,self.key,True)['restoring'])
if __name__=='__main__':unittest.main()
