"""Authenticated financial-year ZIP and explicit discrepancy approvals."""
import base64
from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile

from bitaroo_annual_review import parse_zip
from bitaroo_api_sync import PATH, report_set
from test_bitaroo_api_sync import ClientsHTTP
from test_bitaroo_verification59 import pdf


def annual_statement(amounts=('10.00','20.00'), zone='UTC', end='30 June 2026'):
    data=BytesIO()
    with ZipFile(data,'w') as archive:
        total=sum(float(value) for value in amounts)
        common=[f'1 July 2025 - {end} ({zone})', f'Date & Time ({zone})']
        aud=['AUD Statement',*common,'Starting Balance: 0.00',f'Closing Balance: {total:.2f}']
        running=0
        for day, value in enumerate(amounts,2):
            running+=float(value)
            aud.append(f'{day} August 2025 1:00:00 AM Deposit {value} {running:.2f}')
        btc=['BTC Statement',*common,'Starting Balance: 0.00000000','Closing Balance: 0.00000000']
        archive.writestr('AUD.pdf',pdf(aud))
        archive.writestr('BTC.pdf',pdf(btc))
    return base64.b64encode(data.getvalue()).decode()


class AnnualArchive(TestCase):
    def test_selected_year_and_utc_are_required(self):
        self.assertEqual(parse_zip(2026,annual_statement())['end'],'2026-06-30')
        for year, archive, reason in (
            (2026,annual_statement(zone='Australia/Sydney'),'UTC'),
            (2026,annual_statement(end='31 December 2025'),'cover'),
            (2025,annual_statement(),'cover'),
            (2027,annual_statement(),'completed'),
        ):
            with self.subTest(year=year,reason=reason), self.assertRaisesRegex(ValueError,reason):
                parse_zip(year,archive)


class AnnualReviewHTTP(ClientsHTTP):
    def test_zip_review_approves_only_the_selected_difference(self):
        from desktop_bitaroo_sync import request
        from types import SimpleNamespace
        import tax_core_v107 as core
        self.pool.bitaroo_sync.busy=lambda:True
        ledger=self.pool.bitaroo_sync.ledgers
        original=ledger.read()
        self.addCleanup(ledger.write,original)
        data=ledger.read()
        baseline=parse_zip(2026,annual_statement())
        data['accounts'][self.alice_id]={'enabled':True,'periods':{'2025':baseline}}
        ledger.write(data)
        def stored():
            account=ledger.read()['accounts'][self.alice_id]
            return [str(r.amount) for r in report_set(core,account).aud_rows]
        def remote(path, body, method, token):
            import json
            return self.call(token,path,None if body is None else json.loads(body))
        adapter=SimpleNamespace(scope='fixture',token=self.alice,remote=remote,verified_vault=lambda _:None)
        def submit(fields):
            return request(adapter,self.alice,{'kind':'personal',**fields})
        self.assertEqual(submit({'annual_action':'upload','year':2026,'zip':annual_statement(zone='Australia/Sydney')})[0],400)
        self.assertNotIn('annual_review',ledger.read()['accounts'][self.alice_id])
        code,result=submit({'annual_action':'upload','year':2026,'zip':annual_statement(('11.00','21.00'))})
        self.assertEqual(code,200)
        review=result['accounts']['personal']['annual_review']
        self.assertEqual((review['year'],review['pending']),(2026,2))
        self.assertEqual(stored(),['10.00','20.00'])
        request_data={'kind':'personal','annual_action':'accept','review_id':review['id'],
                      'discrepancy_id':review['rows'][0]['id']}
        self.assertEqual(self.call(None,PATH,request_data)[0],403)
        self.assertEqual(self.call(self.bob,PATH,request_data)[0],409)
        code,result=submit(request_data)
        self.assertEqual(code,200)
        self.assertEqual(result['accounts']['personal']['annual_review']['pending'],1)
        self.assertEqual(stored(),['11','20'])
        self.assertEqual(submit(request_data)[0],200)
        self.assertEqual(stored(),['11','20'])
        self.assertEqual(ledger.read()['accounts'][self.alice_id]['verified_statement_years'],[])
        code,result=submit({**request_data,'discrepancy_id':review['rows'][1]['id']})
        self.assertEqual(code,200)
        self.assertEqual(result['accounts']['personal']['annual_review']['pending'],0)
        self.assertEqual(stored(),['11.00','21.00'])
        self.assertEqual(ledger.read()['accounts'][self.alice_id]['verified_statement_years'],[2026])
        self.assertNotIn('statement-0.pdf',ledger.path.read_text())

    def test_changed_stored_records_require_a_new_comparison(self):
        ledger=self.pool.bitaroo_sync.ledgers
        self.pool.bitaroo_sync.busy=lambda:True
        original=ledger.read()
        self.addCleanup(ledger.write,original)
        data=ledger.read()
        data['accounts'][self.alice_id]={'enabled':True,'periods':{'2025':parse_zip(2026,annual_statement())}}
        ledger.write(data)
        code, result=self.call(self.alice,PATH,{'kind':'personal','annual_action':'upload','year':2026,
                                             'zip':annual_statement(('11.00','21.00'))})
        self.assertEqual(code,200)
        review=result['accounts']['personal']['annual_review']
        data=ledger.read()
        data['accounts'][self.alice_id]['periods']['2025']=parse_zip(2026,annual_statement(('12.00','20.00')))
        ledger.write(data)
        code,result=self.call(self.alice,PATH,{'kind':'personal','annual_action':'accept',
                                             'review_id':review['id'],'discrepancy_id':review['rows'][0]['id']})
        self.assertEqual(code,409)
        self.assertIn('Upload the ZIP again',result['error'])
        self.assertNotIn('annual_corrections',ledger.read()['accounts'][self.alice_id])
