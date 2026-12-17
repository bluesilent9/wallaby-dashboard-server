"""No credentials or vendor traffic: replay overlap and HTTP transport in isolation."""
from datetime import datetime, timedelta, timezone
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import tax_core_v107 as core
from bitaroo_api_sync import PATH, BitarooAPI, FetchError, LedgerStore, parse_statements, payment, trade, reconcile, report_set, request_data
from test_wallet_server45 import ClientsHTTP
from preferences import FamilyStore

NOW=datetime(2026,12,10,12,tzinfo=timezone.utc)
T0=NOW-timedelta(days=1)
KEY='a'*16+'.'+'b'*40
def old_trade(i=1, when=T0, gross='10000'):
    return trade({'recordId':i,'orderId':i,'timestamp':int(when.timestamp()*1000),'side':'buy','amount':'0.001','price':gross,'fee':'0'})
def deposit(i=1, when=T0-timedelta(hours=1), amount='100'):
    return payment({'depositId':i,'timestamp':when.isoformat(),'status':'processed','assetSymbol':'aud','amount':amount,'fee':'0'},'deposit')
def fetch(trades=(), payments=(), aud='0', btc='0', orders=None):
    orders=len(trades) if orders is None else orders
    return {'trades':list(trades),'payments':list(payments),'balances':{'AUD':aud,'BTC':btc},'orders':orders,
            'historical_funding':True,'payment_activity':bool(payments),'order_activity':bool(orders),'unmatched_orders':False}

def ledger_row(kind,amount,balance,when,occ=None):
    return {'utc':when.isoformat(),'type':kind,'amount':amount,'balance':balance,'trade_occurrence':occ}
def saved_pdf():
    express=T0-timedelta(seconds=5)
    fund=T0-timedelta(hours=1)
    return {'periods':{'2026':{'start':'2026-07-01','end':T0.date().isoformat(),
       'opening':{'AUD':'0','BTC':'0'},'closing':{'AUD':'80','BTC':'0.002'},
       'aud':[ledger_row('Deposit','100','100',fund),ledger_row('Express Buy','-10','90',express),ledger_row('Buy Bitcoin','-10','80',T0)],
       'btc':[ledger_row('Express Buy','0.001','0.001',express,0),ledger_row('Buy Bitcoin','0.001','0.002',T0,0)],
       'trades':[{'utc':e.isoformat(),'side':'buy','qty':'0.001','aud':'10','occurrence':0} for e in (express,T0)],
       'fees':{}}},'events':{}}

class Reconciliation(TestCase):
    def test_empty_history_and_funded_account_requires_overlap(self):
        delta,state,msg=reconcile({},fetch(),NOW)
        self.assertEqual((delta['bootstrap'],state),('empty','ok'))
        self.assertEqual(report_set(core,{**delta,'last_success':NOW.timestamp()}).close_bal[2026],0)
        p,state,_=reconcile({},fetch([old_trade()],[deposit()],aud='90',btc='.001'),NOW)
        self.assertEqual((p,state),(None,'unverified'))
        safe,state,_=reconcile({},fetch([old_trade()],[deposit(when=T0-timedelta(hours=13))],aud='90',btc='.001'),NOW)
        self.assertIsNone(safe);self.assertEqual(state,'unverified')
    def test_recent_overlap_de_dupes_keeps_express_and_appends_once(self):
        saved=saved_pdf();new=old_trade(2,NOW)
        result=fetch([old_trade(),new],[deposit()],aud='70',btc='.003')
        delta,state,_=reconcile(saved,result,NOW)
        self.assertEqual(state,'ok')
        self.assertFalse(delta['events']['trade:1']['appended'])
        self.assertFalse(delta['events']['deposit:1']['appended'])
        recheck,state,_=reconcile({**saved,**delta},result,NOW)
        self.assertEqual(recheck,delta)
        report=report_set(core,{**saved,**delta})
        self.assertEqual(len(report.trades),3)
        self.assertEqual([row.tx_type for row in report.btc_rows],['Express Buy','Buy Bitcoin','Buy Bitcoin'])
        self.assertEqual(str(report.close_bal[2026]),'0.003')
    def test_no_overlap_or_hidden_flow_is_not_silently_accepted(self):
        saved=saved_pdf();new=old_trade(2,NOW)
        self.assertEqual(reconcile(saved,fetch([new],aud='70',btc='.003'),NOW)[:2],(None,'unverified'))
        patch,status,_=reconcile(saved,fetch([old_trade(),new],[deposit()],aud='60',btc='.004'),NOW)
        self.assertEqual(status,'ok');self.assertIn(new['id'],patch['events'])
    def test_never_assume_an_empty_incomplete_response(self):
        for override in ({'historical_funding':False},{'payment_activity':True},{'order_activity':True},{'balances':{'AUD':'.01','BTC':'0'}}):
            data=fetch()|override
            self.assertEqual(reconcile({},data,NOW)[:2],(None,'gap' if not data['historical_funding'] else 'unverified'))
    def test_only_fixed_read_only_calls_reused_once_for_fy_boundary(self):
        class Fixture(BitarooAPI):
            calls=[]
            def _get(self,path):
                self.calls.append(path)
                if path=='/v1/trades' or path.startswith('/v1/orders'):return []
                if path=='/v1/balances':return [{'balance':'100','assetSymbol':'aud'},{'balance':'0','assetSymbol':'btc'}]
                if '/deposits?' in path and path.endswith('asset=aud'):
                    return [{'depositId':1,'timestamp':T0.isoformat(),'status':'processed','assetSymbol':'aud','amount':'100','fee':'0'}]
                return []
        fixture=Fixture(KEY)
        out=fixture.fetch(2026,today=NOW)
        self.assertEqual(len(out['payments']),1)
        self.assertEqual(len(fixture.calls),11)
        self.assertTrue(all('asset=' in path for path in fixture.calls if '/v2/' in path))
    def test_no_raw_pdf_key_or_source_filename_in_ledger(self):
        with TemporaryDirectory() as tmp:
            cfg=Path(tmp)/'config.cfg';store=LedgerStore(cfg)
            FamilyStore(cfg)
            row=saved_pdf();store.write({'version':1,'revision':1,'accounts':{'0'*32:row}})
            self.assertNotIn(KEY,store.path.read_text())
            self.assertNotIn('.pdf',store.path.read_text())
            self.assertTrue('0'*32 in store.ready())

class NewBitarooHTTP(ClientsHTTP):
    def test_bitaroo_endpoint_authorisation_and_credential_lifecycle(self):
        self.pool.bitaroo_sync.busy=lambda:True
        self.assertEqual(self.call(None,PATH)[0],403)
        self.assertEqual(self.call(self.alice,PATH,headers={'Origin':'https://example.test'})[0],403)
        self.assertEqual(self.call(self.alice,PATH+'?account=Bob')[0],400)
        self.assertEqual(self.call(self.alice,PATH,{'kind':'personal','api_key':KEY,'user_id':self.bob_id})[0],400)
        status,result=self.call(self.alice,PATH,{'kind':'personal','api_key':KEY})
        self.assertEqual(status,200)
        self.assertTrue(result['accounts']['personal']['configured'])
        self.assertFalse(result['accounts']['smsf']['configured'])
        self.assertNotIn(KEY,repr(result))
        self.assertFalse(self.call(self.bob,PATH)[1]['accounts']['personal']['configured'])
        reveal={'kind':'personal','reveal_key':True}
        self.assertEqual(self.call(self.alice,PATH,reveal),(200,{'api_key':KEY}))
        self.assertEqual(self.call(self.bob,PATH,reveal),(200,{'api_key':None}))
        self.assertEqual(self.call(self.alice,PATH,dict(reveal, user_id=self.bob_id))[0],400)
        self.assertEqual(self.call(None,PATH,reveal)[0],403)
        self.assertEqual(self.call(self.alice,PATH,reveal,headers={'Origin':'https://example.test'})[0],403)
        self.assertNotIn(KEY,repr(self.call(self.alice,PATH)[1]))

        self.assertEqual(self.call(self.alice,PATH,{'kind':'personal','enabled':False})[1]['accounts']['personal']['status'],'disabled')
        self.assertFalse(self.call(self.alice,PATH,{'kind':'personal','api_key':''})[1]['accounts']['personal']['configured'])
        self.assertEqual(self.call(self.alice,PATH,reveal),(200,{'api_key':None}))
        caps=self.call(self.alice,'/api/client/v1/capabilities')[1]
        self.assertEqual(caps.get('bitaroo_sync_version'),1)
        self.assertNotIn('bitaroo_login_vault_version',caps)
