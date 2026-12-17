"""Synthetic regression for latest-50 continuity and owner-scoped PDF verification."""
import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest import TestCase
from zoneinfo import ZoneInfo

from bitaroo_api_sync import PATH, parse_statements, reconcile
from bitaroo_verification import annual_year, compare, view
import test_bitaroo_api_sync as fixture


def pdf(lines):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(900, 720)
    font = DictionaryObject({NameObject('/Type'):NameObject('/Font'),
        NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
    content = DecodedStreamObject()
    stream = ['BT /F1 12 Tf 1 0 0 1 30 680 Tm']
    for line in lines:
        stream.append(f'({line}) Tj 0 -18 Td')
    content.set_data(('\n'.join(stream)+' ET').encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def statements(end='30 June 2026', amount='10.00'):
    aud = pdf(['AUD Statement','1 July 2025 - '+end,'Starting Balance: 0.00',
               'Closing Balance: '+amount,'2 August 2025 1:00:00 AM Deposit '+amount+' '+amount])
    btc = pdf(['BTC Statement','1 July 2025 - '+end,'Starting Balance: 0.00000000',
               'Closing Balance: 0.00000000'])
    return [('aud-fixture.pdf',aud),('btc-fixture.pdf',btc)]


class Continuity(TestCase):
    def test_last_50_keeps_49_new_trades_despite_non_trade_balance_difference(self):
        before=fixture.saved_pdf()
        trades=[fixture.old_trade()] + [fixture.old_trade(i,fixture.NOW+timedelta(seconds=i))
                                       for i in range(2,51)]
        messages=[]
        delta,code,_=reconcile(before,fixture.fetch(trades,[fixture.deposit()],aud='15',btc='.007'),
                               fixture.NOW,diagnostic=messages.append)
        self.assertEqual(code,'ok')
        self.assertEqual(len(delta['events']),51)
        self.assertFalse(delta['events']['trade:1']['appended'])
        self.assertIn('Express completeness',' '.join(messages))
        self.assertIn('balance comparison differs',' '.join(messages))
        next_,state,_=reconcile({**before,**delta},fixture.fetch(trades,[fixture.deposit()]),fixture.NOW)
        self.assertEqual((state,next_['events']),(code,delta['events']))

    def test_truncated_window_or_changed_id_are_distinct(self):
        saved=fixture.saved_pdf()
        rows=[fixture.old_trade(i,fixture.NOW+timedelta(seconds=i)) for i in range(2,52)]
        self.assertEqual(reconcile(saved,fixture.fetch(rows),fixture.NOW)[:2],(None,'unverified'))
        changed=dict(rows[0],price='3')
        scope=dict(saved,events={rows[0]['id']:rows[0]})
        self.assertEqual(reconcile(scope,fixture.fetch([changed]),fixture.NOW)[:2],(None,'discrepancy'))

    def test_same_statement_day_uses_overlap_without_exact_balance(self):
        saved=fixture.saved_pdf()
        suffix=fixture.old_trade(2,fixture.T0+timedelta(minutes=5))
        self.assertEqual(reconcile(saved,fixture.fetch([fixture.old_trade(),suffix],[fixture.deposit()],
                          aud='70',btc='.003'),fixture.NOW)[1],'ok')
        result,status,_=reconcile(saved,fixture.fetch([fixture.old_trade(),suffix],[fixture.deposit()],
                          aud='71',btc='.003'),fixture.NOW)
        self.assertEqual(status,'ok')
        self.assertTrue(result['events'][suffix['id']].get('appended',True))
        self.assertEqual(reconcile(saved,fixture.fetch([suffix],[fixture.deposit()],
                          aud='71',btc='.003'),fixture.NOW)[:2],(None,'unverified'))

    def test_payment_before_statement_opening_is_never_appended_again(self):
        saved=fixture.saved_pdf()
        old=fixture.deposit(4,fixture.T0-timedelta(days=250),amount='15')
        data=fixture.fetch([fixture.old_trade()],[fixture.deposit(),old],aud='80',btc='.002')
        result,code,_=reconcile(saved,data,fixture.NOW)
        self.assertEqual(code,'ok')
        self.assertNotIn(old['id'],result['events'])

    def test_old_unmatched_payment_does_not_break_trade_continuity(self):
        saved=fixture.saved_pdf()
        second=fixture.deposit(2,fixture.NOW+timedelta(minutes=30))
        previous,_state,_=reconcile(saved,fixture.fetch([fixture.old_trade()],[fixture.deposit(),second],
                            aud='180',btc='.002'),fixture.NOW)
        data=fixture.fetch([fixture.old_trade(),fixture.old_trade(2,fixture.NOW)],
                           [fixture.deposit(),second,fixture.deposit(3,fixture.NOW,amount='5')],
                           aud='175',btc='.003')
        result,code,_=reconcile({**saved,**previous},data,fixture.NOW)
        self.assertEqual(code,'ok')
        self.assertTrue(result['events']['deposit:3'].get('appended',True))


class Annual(TestCase):
    def test_rollover_sydney_and_account_scope(self):
        pre=datetime(2026,6,30,13,59,tzinfo=timezone.utc)
        post=pre+timedelta(minutes=1)
        self.assertEqual((annual_year(pre),annual_year(post)),(2025,2026))
        self.assertFalse(view({'verified_statement_year':2025},True,pre)['due'])
        self.assertTrue(view({'verified_statement_year':2025},True,post)['due'])
        self.assertFalse(view({'verified_statement_year':2026},True,post)['due'])
        self.assertTrue(view({},True,post)['due'])
        self.assertFalse(view({},False,post)['due'])

    def test_pdf_exact_mismatch_and_partial(self):
        parsed=parse_statements(statements(),'Australia/Sydney',verification=True)
        now=fixture.NOW
        ledger={'periods':parsed}
        self.assertEqual(compare(ledger,parsed,now)['status'],'verified')
        self.assertEqual(compare(ledger,parse_statements(statements(amount='11.00'),
                          'Australia/Sydney',verification=True),now)['status'],'discrepancy')
        partial=parse_statements(statements('30 September 2025'),'Australia/Sydney',verification=True)
        self.assertEqual(compare(ledger,partial,now)['status'],'partial')
        self.assertEqual(compare({},parsed,now)['status'],'partial')


class VerificationHTTP(fixture.ClientsHTTP):
    def test_pdf_upload_retains_history_and_annual_status_scoped(self):
        self.pool.bitaroo_sync.busy=lambda:True
        def payload(amount='10.00', verify=False):
            return dict(kind='personal',timezone='Australia/Sydney',
                        files=[dict(name=n,base64=base64.b64encode(b).decode()) for n,b in statements(amount=amount)],
                        **({'verify':True} if verify else {}))
        self.assertEqual(self.call(self.alice,PATH,payload())[0],200)
        self.assertTrue(self.call(self.alice,PATH)[1]['accounts']['personal']['verification']['due'])
        self.assertEqual(self.call(self.alice,PATH,payload(verify=True))[1]['verification_result']['status'],'verified')
        self.assertFalse(self.call(self.alice,PATH)[1]['accounts']['personal']['verification']['due'])
        self.assertEqual(self.call(self.bob,PATH)[1]['accounts']['personal']['verification']['years'],[])
        original=self.pool.bitaroo_sync.ledgers.read()['accounts'][self.alice_id]['periods']
        code,result=self.call(self.alice,PATH,payload(amount='11.00',verify=True))
        self.assertEqual((code,result['verification_result']['status']),(200,'discrepancy'))
        self.assertTrue(result['accounts']['personal']['verification']['due'])
        self.assertTrue(any('missing from the PDFs' in line for line in result['verification_result']['details']))
        self.assertEqual(self.pool.bitaroo_sync.ledgers.read()['accounts'][self.alice_id]['periods'],original)
        self.assertNotIn('fixture.pdf',self.pool.bitaroo_sync.ledgers.path.read_text())

    def test_notices_track_missing_key_failed_fetch_and_completed_year(self):
        from preferences import FamilyStore
        import time
        service=self.pool.bitaroo_sync
        service.busy=lambda:True
        family=FamilyStore(self.registry.config)
        original=family.snapshot()
        original_ledger=service.ledgers.read()
        def restore():
            with family.transaction() as state:
                for field in ('ownership_runs','bitaroo_accounts'):
                    if field in original:
                        state[field]=original[field]
                    else:
                        state.pop(field,None)
            service.ledgers.write(original_ledger)
        self.addCleanup(restore)
        with family.transaction() as state:
            state['bitaroo_accounts']={self.alice_id:True,self.bob_id:False}
            state['ownership_runs']={self.alice_id:{'bitaroo_data':{'periods':{
                '2025-26':{'end':'2026-06-30'},'2026-27':{'end':'2026-11-30'}}}}}
        self.call(self.alice,PATH,{'kind':'personal','enabled':True})
        def notices(page):
            code,raw=self.call(self.alice,'/api/notifications?local_date=2026-12-15&timezone=Australia%2FSydney&page='+page)
            self.assertEqual(code,200)
            return [row for row in raw['notifications'] if row['kind']=='bitaroo_warning']
        self.assertEqual({row['reason'] for row in notices('salary')},{'missing_key','financial_year'})
        self.assertTrue(all(row['read'] and row['target']=='ownership' and not row['dismissible']
                            for row in notices('vaults')))
        self.assertEqual(self.call(self.alice,PATH,{'kind':'personal','api_key':fixture.KEY})[0],200)
        ledger=service.ledgers
        data=ledger.read()
        row=data['accounts'][self.alice_id]
        row.update(state='failure',message='Bitaroo rejected the API key.')
        ledger.write(data)
        self.assertEqual({row['reason'] for row in notices('balances')},{'api_failed','financial_year'})
        row.update(state='ok',last_success=time.time(),verified_statement_years=[2026])
        ledger.write(data)
        self.assertEqual(notices('notifications'),[])
        self.assertTrue(self.call(self.alice,PATH)[1]['accounts']['personal']['verified'])
        self.assertNotIn(fixture.KEY,repr(notices('notifications')))
        self.call(self.alice,PATH,{'kind':'personal','api_key':''})


class FinancialYears(TestCase):
    def test_grandfather_saved_years_once_and_keep_account_slots_separate(self):
        from bitaroo_verification import grandfather
        accounts={'d':{'periods':{'2023':{}, '2026':{}}}, 'm':{'periods':{'2025':{}}}}
        family={'users':[{'id':'d','name':'David'}, {'id':'m','name':'Marina'}, {'id':'other','name':'Other'}],
                'ownership_runs':{'d':{'bitaroo_smsf_data':{'periods':{'2024-25':{}, '2025-26':{}, '2026-27':{}}}}}}
        statements={'m': {'files':{'2024-2025-06-30-AUD.pdf':'', '2024-2025-06-30-BTC.pdf':''}}}
        self.assertTrue(grandfather(accounts,family,statements))
        self.assertEqual(accounts['d']['verified_statement_years'],[2024])
        self.assertEqual(accounts['d:smsf']['verified_statement_years'],[2025,2026])
        self.assertEqual(accounts['m']['verified_statement_years'],[2025,2026])
        self.assertNotIn('other',accounts)
        accounts['d']['periods']['2024']={}
        self.assertFalse(grandfather(accounts,family,statements))
        self.assertEqual(view(accounts['d'],True,fixture.NOW)['years'],
                         [{'year':2024,'verified':True},{'year':2025,'verified':False}])

    def test_quiet_green_without_hiding_an_actual_discrepancy(self):
        from bitaroo_api_sync import statuses
        account={'activated':True,'state':'ok','periods':{'2025':{}},'verified_statement_years':[2026],
                 'last_success':fixture.NOW.timestamp(),'message':'Order-book updates verified.','history_details':['Internal reconciliation detail.']}
        green=statuses('d',{'d':account},{'personal':{}},now=fixture.NOW.timestamp())['accounts']['personal']
        self.assertEqual((green['status'],green['message'],green['history_details']),('green','',[]))
        self.assertTrue(green['verified'])
        red=statuses('d',{'d':dict(account,state='discrepancy',message='A saved record changed.')},
                     {'personal':{}},now=fixture.NOW.timestamp())['accounts']['personal']
        self.assertFalse(red['verified'])
        self.assertEqual((red['status'],red['message']),('red','A saved record changed.'))
        self.assertEqual(red['history_details'],['Internal reconciliation detail.'])

    def test_verifies_an_earlier_year_even_with_an_unrelated_partial_upload(self):
        from copy import deepcopy
        parsed=parse_statements(statements(),'Australia/Sydney',verification=True)
        earlier=deepcopy(parsed['2025'])
        earlier.update(start='2024-07-01',end='2025-06-30',aud=[],btc=[])
        incoming={'2024':earlier,**parse_statements(statements('30 September 2025'),
                                                   'Australia/Sydney',verification=True)}
        outcome=compare({'periods':{'2024':earlier,**parsed}},incoming,fixture.NOW)
        self.assertEqual(outcome['status'],'partial')
        self.assertEqual(outcome['complete_years'],[2025])

    def test_unmatched_filled_order_before_api_window_limit_is_not_silent(self):
        saved=fixture.saved_pdf()
        fetched=fixture.fetch([fixture.old_trade()],[fixture.deposit()],aud='80',btc='.002')
        fetched['unmatched_orders']=True
        details=[]
        patch,status,_=reconcile(saved,fetched,fixture.NOW,diagnostic=details.append)
        self.assertIsNone(patch)
        self.assertEqual(status,'unverified')
        self.assertTrue(any('no individual fill' in line for line in details))
