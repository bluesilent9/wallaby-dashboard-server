"""Renamed wallet labels must not collide with their retained original labels."""
import sys,copy,tempfile,unittest
from pathlib import Path
from decimal import Decimal as D
from datetime import datetime,timezone
from unittest.mock import patch
from types import SimpleNamespace
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from preferences import FamilyStore,resource_id,resolve_ownership,MissingOwnership
from ownership_refresh import check,current
from worker import load_core
from family_tax import FamilyCalculation

class RenamedWallets(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.config=Path(self.temp.name)/'config.cfg';self.store=FamilyStore(self.config)
  self.store.save_user('Owner','green',revision=self.store.snapshot()['revision']);self.user=self.store.snapshot()['users'][0]
  self.catalog={'wallets':[{'id':'old','name':'treasury','extinct':True},{'id':'new','name':'Treasury Node Australia - Signer'}]}
  self.records=[{'id':resource_id('descriptor',w['id']),'kind':'descriptor','source':w['id'],'name':'Treasury','dashboard_name':label,'dashboard_name_history':[{'old_name':'Treasury','new_name':label,'changed_utc':'2026-11-01T00:00:00Z'}],'owner_id':self.user['id'],'external':False,'smsf':False,'confirmed':True} for w,label in zip(self.catalog['wallets'],['Treasury Wallet (2022 - 2026)','Treasury Wallet'])]
  with self.store.transaction() as data:data['ownership']=copy.deepcopy(self.records)
 def inventory(self):return [{'id':resource_id('descriptor',w['id']),'kind':'descriptor','source':w['id'],'name':w['name']} for w in self.catalog['wallets']]
 def test_resolver_uses_current_names_without_mutating_originals(self):
  snapshot=self.store.snapshot();before=copy.deepcopy(snapshot);result=resolve_ownership(snapshot,self.inventory())
  self.assertEqual([r['name'] for r in result.values()],[r['dashboard_name'] for r in self.records]);self.assertEqual(snapshot,before)
  self.assertEqual(set(result),{r['id'] for r in self.records})
 def test_automatic_check_accepts_known_renames_and_preserves_rename_history(self):
  before=self.store.snapshot()['ownership'];check(self.config,self.catalog)
  self.assertEqual(self.store.snapshot()['ownership'],before)
  with patch('ownership_refresh.fresh_history',return_value={'complete':True}):self.assertTrue(current(self.config,self.catalog))
 def test_same_original_names_do_not_merge_different_owners(self):
  snapshot=self.store.snapshot();snapshot['users'].append({'id':'other','name':'Other'});snapshot['ownership'][1]['owner_id']='other'
  result=resolve_ownership(snapshot,self.inventory());self.assertEqual([r['owner_id'] for r in result.values()],[self.user['id'],'other'])
 def test_raw_source_aliases_cannot_change_the_owner_after_renaming(self):
  from ownership import apply_ownership
  snapshot=self.store.snapshot();snapshot['users'].append({'id':'other','name':'Other'});snapshot['ownership'][1]['owner_id']='other'
  c=load_core();c.FAMILY_ACCOUNT_USERS=[];c.DESCRIPTOR_WALLETS={w['name']:w['id'] for w in self.catalog['wallets']};c.DESCRIPTOR_SNAPSHOT=self.catalog
  wallets={w['name']:[] for w in self.catalog['wallets']};own,_=apply_ownership(c,snapshot,self.user,wallets,[],require_bitaroo=False)
  self.assertEqual(own._ask_wallet_status('treasury'),own.PERSONAL);self.assertEqual(own._ask_wallet_status('Treasury Node Australia - Signer'),own.EXTERNAL)
  self.assertEqual(own._ask_wallet_status('Treasury Wallet (2022 - 2026)'),own.PERSONAL);self.assertEqual(own._ask_wallet_status('Treasury Wallet'),own.EXTERNAL)
  self.assertEqual(self.store.snapshot()['ownership'],self.records)
 def test_genuine_current_name_collision_still_identifies_each_resource(self):
  snapshot=self.store.snapshot();snapshot['ownership'][1]['dashboard_name']=snapshot['ownership'][0]['dashboard_name']
  with self.assertRaises(MissingOwnership) as caught:resolve_ownership(snapshot,self.inventory())
  self.assertIn('old',str(caught.exception));self.assertIn('new',str(caught.exception))
 def test_saved_source_label_stays_strict_for_historical_spreadsheets(self):
  snapshot=self.store.snapshot();snapshot['ownership']=[dict(self.records[0],id='source',kind='wallet',source='source',name='Original',dashboard_name='Other')]
  with self.assertRaisesRegex(MissingOwnership,'source label mismatch'):resolve_ownership(snapshot,[{'id':'source','kind':'wallet','name':'Other'}])
 def test_full_annual_calculation_keeps_old_and_new_wallets_separate(self):
  c=load_core();snapshot=self.store.snapshot();now=datetime(2026,7,1,tzinfo=timezone.utc)
  def row(tx,day,sats,address='fixture'):
   return {'txid':tx*64,'utc':'2025-08-'+str(day).zfill(2)+'T00:00:00Z','sats':sats,'fee_sats':0,'fee_only':False,'address':address,'output_index':0}
  chain={'wallets':[dict(self.catalog['wallets'][0],records=[row('a',1,100000),row('b',2,-40000),row('c',3,-10000,'external')],pending_btc='0'),dict(self.catalog['wallets'][1],records=[row('b',2,40000)],pending_btc='0')],'transactions':{}}
  calc=FamilyCalculation(c,chain,{}, {self.user['id']:{'directory':None,'reports':c.ReportSet()}},[],snapshot,{},SimpleNamespace(profile=None),lambda *a,**k:None,lambda *a:[],now=now)
  with patch('builtins.input',return_value='n'),patch.object(c,'lookup_transaction_online',return_value=None),patch.object(c,'lookup_transaction_input_addresses',return_value=[]),patch.object(c.Engine,'market_price',return_value=D('100000')):
   summary,report,engine=calc.replay(self.user,2025,{}, {},D(0),now,serialise=True)
  self.addCleanup(engine.close_observer)
  self.assertEqual(engine.qty('Treasury Wallet (2022 - 2026)'),D('.0005'));self.assertEqual(engine.qty('Treasury Wallet'),D('.0004'))
  self.assertEqual(engine.ownership.descriptor_wallet_ids,{'Treasury Wallet (2022 - 2026)':'old','Treasury Wallet':'new'})
  self.assertEqual(set(engine.wallets),{'Treasury Wallet (2022 - 2026)','Treasury Wallet'});self.assertTrue(report['events'])
  self.assertEqual(self.store.snapshot()['ownership'],self.records);self.assertFalse(hasattr(engine,'review'))

if __name__=='__main__':unittest.main()
