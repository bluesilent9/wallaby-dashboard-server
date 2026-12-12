"""Headless Desktop boundaries and opaque per-account salary plan lifecycle."""
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import time
import unittest
from unittest.mock import patch

from desktop_salary_vault import PATH, MIGRATE
from desktop_template_vault import PATH as TEMPLATES, current_binding
from password_auth import PasswordAuth, SUITE
from test_wallet_server36 import PreparationHTTP


def opaque_bytes(char, length):
    return base64.urlsafe_b64encode(bytes([char])*length).decode().rstrip('=')


def envelope(char=1):
    return {'vault_id': f'{char:032x}',
            'wrap': {'salt':opaque_bytes(char,16), 'nonce':opaque_bytes(char,24),
                     'ciphertext':opaque_bytes(char,48)},
            'data': {'nonce':opaque_bytes(char,24), 'ciphertext':opaque_bytes(char,48)}}


class Salary(unittest.TestCase):
    def setUp(self):
        self.gateway=PreparationHTTP()
        self.gateway.setUp()
        self.addCleanup(self.gateway.doCleanups)
        self.call=self.gateway.call
        self.auth=self.gateway.pool.auth
        self.owner=self.gateway.owner
        self.other=self.gateway.other
        self.uid=self.owner.user_id
        self.token=self.owner.token
        self.login=self.auth.logins[self.token]
        self.legacy=self.auth.path.parent/'salary-builder.json'
        self.legacy_marker='Private synthetic salary label'
        self.legacy.parent.mkdir(exist_ok=True)
        from salary_planning import clean_inputs
        self.inputs=clean_inputs({'lost_records_confirmation':False,'other_income':'331.21'})
        self.legacy.write_text(json.dumps({self.uid:{'revision':3,'started':True,'inputs':self.inputs},
                                            self.other.user_id:{'revision':7,'started':True,'inputs':clean_inputs({})}}))

    def save(self, blob=None, expected=0, legacy=None, action='save', session=True):
        return self.call(PATH, {'action':action, 'expected_revision':expected,
                                'legacy_revision':legacy, 'envelope':blob or envelope()}, session=session)

    def migrate(self):
        return self.call(MIGRATE, {'expected_revision':0,'legacy_revision':3})

    def seeded(self):
        self.assertEqual(self.migrate()[0],200)
        self.assertEqual(self.save(legacy=3)[0],200)

    def test_headless_legacy_routes_and_exact_new_api(self):
        for path in ('/','/index.html','/assets/app.js','/api/login','/api/builder',
                     '/api/builders/transaction','/api/transaction/status','/api/templates',
                     '/api/salary','/api/salary/calculate','/api/salary/template','/api/salary/reset'):
            with self.subTest(path=path):
                self.assertEqual(self.call(path)[0],404)
                self.assertEqual(self.call(path,{'inputs':self.inputs})[0],404)
        self.assertEqual(self.call(PATH,session=False)[0],403)
        self.assertEqual(self.call(PATH,headers={'Origin':'https://unsafe.invalid'})[0],403)
        self.assertEqual(self.call(PATH+'?other=1')[0],400)
        self.assertEqual(self.call(PATH,headers={'Content-Length':'1'})[0],400)
        self.assertEqual(self.call(MIGRATE)[0],405)
        self.assertEqual(self.call('/api/salary/context',{})[0],405)
        self.assertEqual(self.call('/api/client/v1/capabilities')[1]['salary_vault_version'],1)

    def test_authenticated_read_only_context_without_online_calls(self):
        context='/api/salary/context'
        self.assertEqual(self.call(context,session=False)[0],403)
        self.assertEqual(self.call(context,headers={'Content-Length':'1'})[0],400)
        tables={'data':None,'refreshing':False,'error':None,'cached':False}
        balances={'balances':{'price_aud_per_btc':'111111.25','wallets':[]}}
        with patch.object(self.owner,'access',return_value={'balances_available':True}), \
                patch.object(self.owner,'family',return_value={'balance_report':balances}), \
                patch('resident_tax_tables.ResidentTaxTables.snapshot',return_value=tables):
            code, result=self.call(context)
            self.assertEqual(code,200)
            self.assertEqual(set(result),{'user','users','timezone','next_year','start','end',
                                         'financial_year','wallets','price_aud','valuation_utc','tax_tables'})
            self.assertEqual(result['tax_tables'],tables)
            self.assertEqual(result['price_aud'],'111111.25')
            self.assertNotIn('inputs',result)
            self.assertEqual(self.call('/api/salary/tax-tables'),(200,tables))

    def test_one_time_migration_and_account_isolation(self):
        code,row=self.call(PATH)
        self.assertEqual((code,row['revision'],row['envelope'],row['legacy_revision']),(200,0,None,3))
        self.assertNotIn('inputs',row)
        self.assertEqual(self.save(legacy=3)[0],409)
        self.assertEqual(self.call(MIGRATE,{'expected_revision':0,'legacy_revision':3},session=self.other)[0],409)
        self.login['proved_at']-=125
        self.assertEqual(self.migrate()[0],428)
        self.login['proved_at']=time.monotonic()
        self.assertEqual(self.migrate()[1]['inputs'],self.inputs)
        old=self.legacy.read_bytes()
        self.assertEqual(self.save(legacy=3)[1]['revision'],1)
        self.assertEqual(self.migrate()[0],409)
        self.assertEqual(old,self.legacy.read_bytes())
        self.assertEqual(self.call(PATH,session=self.other)[1]['legacy_revision'],7)
        self.assertIsNone(self.call(PATH,session=self.other)[1]['envelope'])
        self.assertNotIn(b'331.21',self.auth.path.read_bytes())
        self.assertEqual(PasswordAuth(self.auth.config).read()['salary_plans'][self.uid]['envelope'],envelope())

    def test_cas_and_outage_preserve_record(self):
        self.seeded()
        edit={**envelope(),'data':envelope(2)['data']}
        with ThreadPoolExecutor(2) as workers:
            result=list(workers.map(lambda _: self.save(edit,1)[0],range(2)))
        self.assertEqual(sorted(result),[200,409])
        before=self.auth.path.read_bytes()
        self.assertEqual(self.save(envelope(3),2)[0],400)
        self.assertEqual(self.save(envelope(3),2,action='replace')[0],409)
        with patch('password_auth.durable_json',side_effect=OSError('fixture disk error')):
            self.assertEqual(self.save(edit,2)[0],503)
        self.assertEqual(self.auth.path.read_bytes(),before)

    def test_password_commit_rotates_credential_template_and_salary_atomically(self):
        self.seeded()
        self.assertEqual(self.call(TEMPLATES,{'expected_revision':0,'envelope':envelope(2)})[0],200)
        before=self.auth.path.read_bytes()

        def commit(salary=None, fail=False, include=True):
            self.auth.changes['fixture-commit']={
                'token':self.token,'uid':self.uid,'next':'commit','expires':time.monotonic()+30,
                'binding':self.login['binding'],'record':'candidate-record','state':'fixture-proof-state'}
            template={**envelope(2),'wrap':envelope(4)['wrap']}
            value={'id':'fixture-commit','request':'fake-proof','expected_revision':1,'envelope':template}
            if include:
                value['salary_plan']=salary
            with patch('password_auth.opaque'):
                if fail:
                    with patch('password_auth.durable_json',side_effect=OSError('fixture disk error')):
                        return self.call(TEMPLATES+'/password/commit',value)
                return self.call(TEMPLATES+'/password/commit',value)

        self.assertEqual(commit(include=False)[0],409)
        self.assertEqual(commit({'expected_revision':0,'wrap':envelope(5)['wrap']})[0],409)
        self.assertEqual(commit({'expected_revision':1,'wrap':envelope(5)['wrap']},True)[0],503)
        self.assertEqual(before,self.auth.path.read_bytes())
        self.assertEqual(commit({'expected_revision':1,'wrap':envelope(5)['wrap']})[0],200)
        current=self.auth.read()
        self.assertEqual(current['version'],3)
        self.assertEqual(current['users'][self.uid]['record'],'candidate-record')
        self.assertEqual(current['template_vaults'][self.uid]['revision'],2)
        got=self.call(PATH)[1]
        self.assertEqual(got['revision'],2)
        self.assertFalse(got['recovery_required'])
        self.assertEqual(got['envelope']['data'],envelope()['data'])
        self.assertEqual(got['envelope']['wrap'],envelope(5)['wrap'])
        self.assertEqual(self.call(TEMPLATES,{'expected_revision':2,'envelope':
                             current['template_vaults'][self.uid]['envelope']})[0],200)
        self.assertEqual(self.auth.read()['version'],3)

    def test_admin_reset_requires_fresh_scoped_recovery(self):
        self.seeded()
        self.auth.reset_account(self.uid)
        self.assertIn(self.call(PATH)[0],(401,403))
        data=self.auth.read()
        data['users'][self.uid]={'record':'fixture-reset-record','suite':SUITE,'generation':'9'*32}
        self.auth.save(data)
        self.owner.user_id=self.uid
        self.owner.password_authenticated=True
        self.auth.admit_login(self.token,self.uid)
        login=self.auth.logins[self.token]
        login.update(binding=current_binding(data,self.uid),proved_at=time.monotonic()-125)
        self.assertTrue(self.call(PATH)[1]['recovery_required'])
        self.assertEqual(self.save(envelope(6),1,action='replace')[0],428)
        self.assertEqual(self.save(envelope(6),1,action='replace',session=self.other)[0],409)
        login['proved_at']=time.monotonic()
        rewrap={**envelope(),'wrap':envelope(7)['wrap']}
        self.assertEqual(self.save(rewrap,1,action='rewrap')[0],200)
        self.assertEqual(self.save(envelope(8),2,action='replace')[0],409)
        self.assertEqual(self.call(PATH)[1]['envelope']['data'],envelope()['data'])

    def test_explicit_replacement_keeps_other_account_and_templates(self):
        self.seeded()
        self.assertEqual(self.call(TEMPLATES,{'expected_revision':0,'envelope':envelope(2)})[0],200)
        self.assertEqual(self.call(MIGRATE,{'expected_revision':0,'legacy_revision':7},session=self.other)[0],200)
        self.assertEqual(self.save(envelope(3),legacy=7,session=self.other)[0],200)
        current=copy.deepcopy(self.auth.read())
        data=copy.deepcopy(current)
        data['users'][self.uid]['generation']='1'*32
        self.auth.save(data)
        self.login.update(binding=current_binding(data,self.uid),proved_at=time.monotonic())
        self.assertEqual(self.save(envelope(9),0,action='replace')[0],409)
        self.assertEqual(self.save(envelope(9),1,action='replace')[0],200)
        saved=self.auth.read()
        self.assertEqual(saved['template_vaults'],current['template_vaults'])
        self.assertEqual(saved['salary_plans'][self.other.user_id],current['salary_plans'][self.other.user_id])
        self.assertEqual(saved['salary_plans'][self.uid]['envelope'],envelope(9))

    def test_profile_archive_retains_salary_vault_and_refuses_rollback(self):
        from preferences import FamilyStore
        from profile_archive import ProfileArchive
        self.seeded()
        archive=ProfileArchive(self.auth.config)
        old=archive.save()
        latest={**envelope(),'data':envelope(2)['data']}
        self.assertEqual(self.save(latest,1)[0],200)
        with self.assertRaisesRegex(ValueError,'roll back an encrypted salary'):
            archive.load('profile.7z',old)
        cfg=self.gateway.root/'restored'/'config.cfg'
        FamilyStore(cfg)
        ProfileArchive(cfg).load('profile.7z',archive.save())
        self.assertEqual(PasswordAuth(cfg).read()['salary_plans'][self.uid]['envelope'],latest)

    def test_cgt_export_is_a_standalone_escaped_document(self):
        from reporting import export_html
        html=export_html({'financial_year':'2026–27','taxpayer':'<script>fixture</script>',
                          'totals':{'gain':'1.23'},'events':[{'date':'fixture date'}]})
        self.assertIn('&lt;script&gt;fixture&lt;/script&gt;',html)
        self.assertIn('1.23',html)
        self.assertIn('fixture date',html)
        self.assertNotIn('<script>',html)
        self.assertNotIn('/assets/',html)


class Bootstrap(unittest.TestCase):
    def test_empty_server_enrolment_over_headless_opaque_api(self):
        import shutil
        import tempfile
        import threading
        from pathlib import Path
        from enroll_wallet_account import Tunnel,enroll
        from launch_wallaby_wallet_server import create_server
        if not shutil.which('node'):
            self.skipTest('Node.js unavailable.')
        temp=Path(self.enterContext(tempfile.TemporaryDirectory()))
        server,pool=create_server(temp/'sessions',0,temp/'config.cfg',ipv6=False)
        pool.nodes.health.closed=True
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        password='Synthetic enrollment 49!'
        uid=enroll(Tunnel(server.server_port),user=None,name='Synthetic first user',password=password)
        self.assertFalse(pool.auth.metadata(uid)['registration_required'])
        self.assertNotIn(password.encode(),pool.auth.path.read_bytes())
        with self.assertRaisesRegex(ValueError,'already has a password'):
            enroll(Tunnel(server.server_port),user=uid,name=None,password=password)
