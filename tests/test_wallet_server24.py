"""Shared readiness, complete-only CGT publication and transaction-owned vaults."""
import copy,json,tempfile,unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from types import SimpleNamespace
from preferences import FamilyStore,resource_id,MissingOwnership,resolve_ownership
from ownership import ownership_class,canonical_snapshot
from descriptor_store import DescriptorStore
from descriptor_snapshot import shared_history
from report_store import ReportStore

class OwnershipAndReports(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.config=Path(self.tmp.name)/'config.cfg';FamilyStore(self.config)
 def test_saved_assignment_is_available_under_exact_original_source_name(self):
  user={'id':'u','name':'Owner'};rid=resource_id('descriptor','wid');record={'id':rid,'kind':'descriptor','source':'wid','name':'Friendly wallet','owner_id':'u','confirmed':True,'smsf':False,'external':False}
  core=SimpleNamespace(WalletOwnership=type('Base',(),{'PERSONAL':'personal','EXTERNAL':'external'}));inventory=[{'id':rid,'kind':'descriptor','source':'wid','name':'Friendly wallet','source_name':'Logical wallet','core_source_name':'Signer node account'}]
  cls,_,_=ownership_class(core,{'users':[user],'ownership':[record]},user,inventory);own=cls();self.assertEqual(own._ask_wallet_status('Signer node account'),'personal');self.assertEqual(own._ask_wallet_status('Logical wallet'),'personal')
  with self.assertRaisesRegex(MissingOwnership,'No recorded ownership identity'):own._ask_wallet_status('Unrecognised source')
 def test_missing_assignment_diagnostic_names_resource_and_does_not_guess(self):
  with self.assertRaisesRegex(MissingOwnership,'resource=descriptor; name=Missing wallet; saved=False'):
   resolve_ownership({'users':[{'id':'u'}],'ownership':[]},[{'id':resource_id('descriptor','x'),'kind':'descriptor','name':'Missing wallet'}])
 def test_conflicting_alias_owners_fail_closed(self):
  a,b=resource_id('descriptor','a'),resource_id('descriptor','b');p=self.config.with_name('data')/'builder-resource-aliases.json';p.parent.mkdir(exist_ok=True);p.write_text(json.dumps({a:b}))
  snapshot={'users':[{'id':'u'},{'id':'v'}],'ownership':[{'id':a,'source':'a','kind':'descriptor','name':'First','owner_id':'u','confirmed':True},{'id':b,'source':'b','kind':'descriptor','name':'Second','owner_id':'v','confirmed':True}]}
  with self.assertRaisesRegex(MissingOwnership,'Conflicting recorded owners'):canonical_snapshot(self.config,snapshot)
 def test_history_refresh_is_skipped_inside_thirty_minutes_only(self):
  catalog={'wallets':[]};fp=DescriptorStore.fingerprint(catalog);now=datetime.now(timezone.utc);calls=[]
  def scan():calls.append(1);return {'catalog_fingerprint':fp,'wallets':[],'transactions':{},'coverage':[],'timestamp_basis':'blocktime','source':'fixture','scanned_utc':now.isoformat()}
  shared_history(self.config,catalog,scan,now=now)
  _,reused=shared_history(self.config,catalog,scan,now=now+timedelta(minutes=29,seconds=59));self.assertTrue(reused);self.assertEqual(len(calls),1)
  # A fresh scan timestamp belongs to its completion time.
  def later():v=scan();v['scanned_utc']=(now+timedelta(minutes=30)).isoformat();return v
  _,reused=shared_history(self.config,catalog,later,now=now+timedelta(minutes=30));self.assertFalse(reused);self.assertEqual(len(calls),2)

 def test_ownership_check_reuses_only_same_assignments_catalog_and_fresh_chain(self):
  from ownership_refresh import check,current
  from datetime import datetime,timedelta,timezone
  catalog={'wallets':[]};check(self.config,catalog);stamp=FamilyStore(self.config).snapshot()['automatic_ownership_check']['completed_utc'];now=datetime.fromisoformat(stamp)
  with patch('ownership_refresh.fresh_history',return_value={'complete':True}):
   self.assertTrue(current(self.config,catalog,now+timedelta(minutes=29,seconds=59)));self.assertFalse(current(self.config,catalog,now+timedelta(minutes=30)))
   with FamilyStore(self.config).transaction() as data:data['users'].append({'id':'new','name':'Changed'})
   self.assertFalse(current(self.config,catalog,now+timedelta(seconds=1)))
  with patch('ownership_refresh.fresh_history',return_value=None):self.assertFalse(current(self.config,catalog,now))

class SourceQuestionFlow(unittest.TestCase):
 def fixture(self):
  from worker import load_core
  from decimal import Decimal as D
  c=load_core();stamp=datetime(2025,8,1,tzinfo=timezone.utc);reports=c.ReportSet()
  row=c.BitarooRow(stamp,'Deposit',D('1'),D('1'),'BTC','BTC FY26.pdf',1);reports.btc_rows=[row]
  own=c.WalletOwnership('Owner');engine=c.Engine('Owner',2025,{},reports,ownership=own)
  return c,engine,row,c.LedgerEvent(stamp,'bitaroo_deposit_validation',(None,row))
 def test_unmatched_deposit_asks_source_then_external_answer_records_real_acquisition(self):
  from decimal import Decimal as D
  c,e,row,event=self.fixture()
  with patch('builtins.input',return_value='n') as question,patch.object(c.Engine,'market_price',return_value=D('100')):
   e.process_event(event)
  self.assertEqual(question.call_count,1);self.assertEqual(e.qty('Bitaroo'),D('1'));self.assertEqual(e.holdings['Bitaroo'][0].cost,D('100'));self.assertTrue(e.holdings['Bitaroo'][0].basis_known);self.assertFalse(hasattr(e,'review'))
 def test_supplied_wallet_source_is_resolved_before_prompt_even_after_movement(self):
  from decimal import Decimal as D
  for already_moved in (False,True):
   c,e,row,event=self.fixture();w=c.WalletTx('Recorded source',1,c.tax_date(row.dt),D('-1'),D('0'),D('0'),'')
   e.wallets={'Recorded source':[w]};e.ownership.wallet_statuses['Recorded source']=e.ownership.PERSONAL
   if already_moved:e.processed_wallet.add(w.ref)
   with patch('builtins.input') as question,patch.object(c,'lookup_transaction_online',return_value=None):e.process_event(event)
   question.assert_not_called();self.assertIn(w.ref,e.validated_wallet);self.assertEqual(e.qty('Bitaroo'),0)
 def test_supplied_exchange_purchase_is_resolved_before_prompt(self):
  from decimal import Decimal as D
  c,e,row,event=self.fixture();purchase=c.OtherExchangeRow(c.tax_date(row.dt),D('-100'),D('1'),'AUD','Recorded exchange','exchange.ods',2);e.other_exchange_rows=[purchase]
  with patch('builtins.input') as question,patch.object(c.Engine,'other_exchange_aud_value',return_value=(D('100'),D('100'),'statement')):e.process_event(event)
  question.assert_not_called();self.assertIn(purchase.ref,e.matched_other_exchange_deposits);self.assertEqual(e.qty('Bitaroo'),D('1'));self.assertEqual(e.holdings['Bitaroo'][0].cost,D('100'))
 def test_owned_unmatched_deposit_stops_only_after_source_answer(self):
  c,e,row,event=self.fixture()
  with patch('builtins.input',return_value='y') as question,self.assertRaises(c.MissingWalletDataError):e.process_event(event)
  self.assertEqual(question.call_count,1);self.assertFalse(e.events);self.assertEqual(e.qty('Bitaroo'),0)
 def test_ledger_failure_is_not_misdiagnosed_as_missing_user_data(self):
  from decimal import Decimal as D
  c,e,row,event=self.fixture()
  with patch('builtins.input') as question,self.assertRaisesRegex(RuntimeError,'tracing failure, not a determination') as caught:
   e._take('Bitaroo',D('1'),'fixture disposal',c.tax_date(row.dt))
  self.assertNotIsInstance(caught.exception,c.MissingWalletDataError);question.assert_not_called();self.assertFalse(e.events)

class InlinePolicy(unittest.TestCase):
 def setUp(self):
  import test_build72
  self.f=test_build72.Refresh();self.f.setUp();self.addCleanup(self.f.doCleanups);self.hub=self.f.hub;self.config=self.f.f.config;self.user=self.f.f.user;self.work=self.f.work;self.source=self.f.f.rid;self.target=self.f.dest['id']
 def configure(self,height=1000100,target=None):
  from vault_refresh import configure
  return configure(self.hub,self.user,self.source,target or self.target,{'date':'2026-12-01','zone':'UTC','heightDraft':str(height),'result':{'height':height}})
 def test_configure_stays_in_transaction_and_sends_no_policy_request(self):
  from builder_destinations import Destinations
  from vault_refresh import proposed
  result=self.configure();state=self.work.read();self.assertNotIn('wallet',state['workspaces']);self.assertIn('policy',state['workspaces']);tx=state['workspaces']['transaction'];self.assertEqual(tx['draft']['edges'][0]['to'],result['destination']);self.assertFalse(any(r.get('kind')=='wallet_policy_refresh' for r in self.hub.read()['requests'].values()))
  dest=Destinations(self.config).get(result['destination']);self.assertEqual(dest['index'],Destinations(self.config).get(self.target)['index']);self.assertEqual(proposed(self.config,state['workspaces']['policy'])['address'],result['address'])
 def test_repeated_edit_keeps_reserved_index_and_private_keys(self):
  from builder_destinations import Destinations
  from policy_accounts import keys
  first=self.configure();second=self.configure(1000200,first['destination']);a=Destinations(self.config).get(first['destination']);b=Destinations(self.config).get(second['destination']);self.assertEqual(a['index'],b['index']);self.assertNotEqual(a['address'],b['address']);self.assertEqual(keys({'descriptors':a['descriptors']}),keys({'descriptors':b['descriptors']}))
 def test_cancel_configuration_restores_original_receive_card_without_touching_amount(self):
  from vault_refresh import cancel
  before=copy.deepcopy(self.work.owned(self.user,'transaction')['draft']);self.configure();cancel(self.hub,self.user);self.assertEqual(self.work.owned(self.user,'transaction')['draft'],before);self.assertNotIn('policy',self.work.read()['workspaces'])
 def test_profile_validation_accepts_transaction_owned_configuration(self):
  from builder_workspace import validate
  self.configure();validate(self.work.read(),{self.user})
 def test_new_plain_address_is_allowed_for_an_unfunded_ordinary_wallet(self):
  from builder_destinations import Destinations
  # Enrichment does not invent UTXOs for the second receiving card.
  d=Destinations(self.config);catalog={'wallets':[{'id':self.source,'kind':'descriptor','funded_vault':False,'btc':'1'}]};result=d.enrich(catalog,[self.source,self.target]);new=next(w for w in result['wallets'] if w['id']==self.target);self.assertTrue(new['new_address']);self.assertEqual(new['btc'],'0');self.assertFalse(new['can_send'])
