"""Known family payday sources remain usable outside the cost-tracing subset."""
import sys,unittest
from pathlib import Path
from datetime import datetime,timezone
from decimal import Decimal as D
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from worker import load_core
from balance_trace import trace_current_basis
from ownership import apply_ownership
from preferences import resource_id

class FamilyPayday(unittest.TestCase):
 def fixture(self,active=None):
  c=load_core();stamp=datetime(2026,10,7,20,3,37);r=c.BitarooRow(stamp,'Deposit',D('.01687617'),D('.01687617'),'BTC','David BTC FY27.pdf',1);reports=c.ReportSet();reports.btc_rows=[r];reports.years={2026:'statement'};reports.start_bal={2026:D(0)}
  w=c.WalletTx('pay_distribution',1,c.tax_date(stamp),-r.amount,D('.000001'),D(0),'',address='david-deposit',txid='a'*64,onchain_output_amount=r.amount)
  c.DESCRIPTOR_WALLETS={'pay_distribution':'distribution-id'};c.DESCRIPTOR_SNAPSHOT={'wallets':[{'id':'distribution-id','name':'pay_distribution'}]};c.FAMILY_ACCOUNT_USERS=[]
  david={'id':'david','name':'David'};marina={'id':'marina','name':'Marina'}
  snapshot={'users':[david,marina],'ownership':[{'id':resource_id('descriptor','distribution-id'),'kind':'descriptor','source':'distribution-id','name':'Pay Distribution Wallet','owner_id':'marina','external':False,'smsf':False,'confirmed':True}]}
  wallets={'pay_distribution':[w]};own,_=apply_ownership(c,snapshot,david,wallets,[],require_bitaroo=False)
  e=c.Engine('David',2026,wallets,reports,ownership=own,active_wallet_rows=active)
  info=c.ChainTxInfo(w.txid,w.fee,[c.ChainTxOutput(0,r.amount,w.address),c.ChainTxOutput(1,D('.003'),'marina-deposit')],[],'fixture node')
  return c,e,r,w,info
 def test_known_marina_source_is_found_outside_active_cost_trace(self):
  c,e,r,w,info=self.fixture(set())
  with patch.object(c,'lookup_transaction_online',return_value=info),patch('builtins.input',side_effect=AssertionError('Known owner must not be questioned')),patch.object(c.Engine,'market_price',return_value=D('100000')):
   e.process_event(c.LedgerEvent(r.dt,'bitaroo_deposit_validation',(0,r)))
  self.assertEqual(e.qty('Bitaroo'),r.amount);self.assertEqual(e.holdings['Bitaroo'][0].cost,r.amount*D('100000'));self.assertEqual(e.qty(w.sheet),0)
  self.assertFalse(e.events);self.assertEqual(e.holdings['Bitaroo'][0].source_ownership_unresolved,False)
 def test_receipt_is_counted_once_when_sender_event_also_replays(self):
  for sender_first in (False,True):
   c,e,r,w,info=self.fixture(None)
   with patch.object(c,'lookup_transaction_online',return_value=info),patch('builtins.input',side_effect=AssertionError('Known owner must not be questioned')),patch.object(c.Engine,'market_price',return_value=D('100000')):
    events=[c.LedgerEvent(r.dt,'bitaroo_deposit_validation',(0,r)),c.LedgerEvent(r.dt,'wallet_to_exchange',w)]
    for event in (events[::-1] if sender_first else events):e.process_event(event)
   self.assertEqual(e.qty('Bitaroo'),r.amount);self.assertEqual(sum(l.cost for l in e.holdings['Bitaroo']),r.amount*D('100000'));self.assertFalse(e.events);self.assertNotIn((w.sheet,w.txid),e.claimed_wallet_fee_txids)
 def test_full_balance_trace_reuses_old_known_payday_and_keeps_only_current_balance(self):
  c,e,r,w,info=self.fixture(None);sale=datetime(2026,10,8,20);later=datetime(2026,11,17,20)
  sold=c.BitarooRow(sale,'Sell Bitcoin',-r.amount,D(0),'BTC',r.source_file,1);latest=c.BitarooRow(later,'Deposit',D('.002'),D('.002'),'BTC',r.source_file,1)
  e.reports.btc_rows += [sold,latest];e.reports.trades=[c.Trade(sale,'sell',r.amount,D('1700'),D(0),r.source_file,0)]
  w2=c.WalletTx(w.sheet,2,c.tax_date(later),-latest.amount,D('.000002'),D(0),'',address='david-deposit',txid='b'*64,onchain_output_amount=latest.amount);e.wallets[w.sheet].append(w2)
  def lookup(txid):return c.ChainTxInfo(txid,D('.000001'),[c.ChainTxOutput(0,r.amount if txid==w.txid else latest.amount,w.address)],[],'fixture node')
  with patch.object(c,'lookup_transaction_online',side_effect=lookup),patch('builtins.input',side_effect=AssertionError('Known family source must not be questioned')),patch.object(c.Engine,'market_price',return_value=D('100000')):
   result=trace_current_basis(c,e)
  self.assertEqual(result['Bitaroo']['qty'],latest.amount);self.assertEqual(result['Bitaroo']['cost'],D('200'));self.assertNotIn(w.sheet,result)
 def test_annual_cgt_uses_known_family_receipt_cost_and_never_senders_fee(self):
  c,e,r,w,info=self.fixture(set());sale=datetime(2026,10,8,20);sell=c.BitarooRow(sale,'Sell Bitcoin',-r.amount,D(0),'BTC',r.source_file,1);e.reports.btc_rows.append(sell);e.reports.trades=[c.Trade(sale,'sell',r.amount,D('2100'),D(0),r.source_file,0)];e._trade_lookup=e._make_trade_lookup()
  with patch.object(c,'lookup_transaction_online',return_value=info),patch('builtins.input',side_effect=AssertionError('Known owner must not be questioned')),patch.object(c.Engine,'market_price',return_value=D('100000')):
   e.process_event(c.LedgerEvent(r.dt,'bitaroo_deposit_validation',(0,r)));e.process_event(c.LedgerEvent(sale,'bitaroo_sell',(1,sell)))
  self.assertEqual(e.qty('Bitaroo'),0);self.assertEqual(len(e.events),1);self.assertEqual(e.events[0].proceeds,D('2100'));self.assertEqual(e.events[0].cost,r.amount*D('100000'));self.assertEqual(e.events[0].gain_loss,D('2100')-r.amount*D('100000'))
 def test_same_amount_nearby_unmatched_deposit_does_not_reuse_another_receipts_source(self):
  from datetime import timedelta
  c,e,r,w,info=self.fixture(set());nextrow=c.BitarooRow(r.dt+timedelta(days=1),'Deposit',r.amount,r.amount*2,'BTC',r.source_file,1);e.reports.btc_rows.append(nextrow)
  with patch.object(c,'lookup_transaction_online',return_value=info),patch.object(c.Engine,'market_price',return_value=D('100000')),patch('builtins.input',return_value='n') as question:
   e.process_event(c.LedgerEvent(r.dt,'bitaroo_deposit_validation',(0,r)));question.assert_not_called();e.process_event(c.LedgerEvent(nextrow.dt,'bitaroo_deposit_validation',(1,nextrow)))
  self.assertEqual(question.call_count,1);self.assertEqual(e.qty('Bitaroo'),r.amount*2)
 def test_last_only_deposit_from_own_wallet_has_traced_cost_without_question(self):
  c=load_core();buy=datetime(2026,7,1,12);withdraw=datetime(2026,7,2,12);deposit=datetime(2026,10,7,20,3,37);qty=D('.01687617')
  reports=c.ReportSet();reports.years={2026:'statement'};reports.start_bal={2026:D(0)};reports.btc_rows=[c.BitarooRow(buy,'Buy Bitcoin',qty,qty,'BTC','BTC FY27.pdf',1),c.BitarooRow(withdraw,'Withdrawal',-qty,D(0),'BTC','BTC FY27.pdf',1),c.BitarooRow(deposit,'Deposit',qty,qty,'BTC','BTC FY27.pdf',1)];reports.trades=[c.Trade(buy,'buy',qty,D('1234'),D(0),'AUD FY27.pdf',0)]
  rows=[c.WalletTx('Owned Wallet',1,c.tax_date(withdraw),qty,D(0),qty,''),c.WalletTx('Owned Wallet',2,c.tax_date(deposit),-qty,D(0),D(0),'',address='deposit',txid='c'*64)]
  own=c.WalletOwnership('David');own.wallet_statuses['Owned Wallet']=own.PERSONAL;own.bind_wallets({'Owned Wallet':rows});e=c.Engine('David',2026,{'Owned Wallet':rows},reports,ownership=own)
  with patch.object(c,'lookup_transaction_online',return_value=None),patch('builtins.input',side_effect=AssertionError('Known source must not be questioned')):
   result=trace_current_basis(c,e)
  self.assertEqual(result['Bitaroo']['qty'],qty);self.assertEqual(result['Bitaroo']['cost'],D('1234'))

if __name__=='__main__':unittest.main()
