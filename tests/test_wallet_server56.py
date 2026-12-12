"""Packaged HTTP checks with disposable account, installation and node fixtures."""
import base64
import subprocess
from unittest.mock import patch

from device_guest import FILE, LOGS, MEMPOOL, NAMESPACE, PATH, PUBLIC_MEMPOOL
from fees import FeeService
from profile_archive import ProfileArchive, safe_name
from setup_signatures import canonical
from test_wallet_server48 import RemoteLogsHTTP as Fixture
from workflow_diagnostics import event


class GuestHTTP(Fixture):
    def guest(self, path, value, *, account=None, bearer=None):
        headers = {'X-Wallaby-Request': '1'}
        if bearer:
            headers['Authorization'] = 'Bearer ' + bearer
        return self.call(account, path, value, headers=headers)

    def enroll_device(self, account):
        ident = self.advertise_logs(account, self.key)
        status, reply = self.guest(PATH, {'action':'enroll'}, account=account)
        self.assertEqual((status, reply), (200, {'version':1, 'device_id':ident}))
        return ident

    def signed(self, challenge, key):
        message = challenge['message']
        self.assertEqual(challenge['namespace'], NAMESPACE)
        signature = subprocess.run(['/usr/bin/ssh-keygen','-Y','sign','-f',str(key),'-n',NAMESPACE],
                                   input=canonical(message),capture_output=True,check=True).stdout
        public = ' '.join(key.with_suffix('.pub').read_text().split()[:2])
        return {'action':'prove','proof':{'message':message,'public_key':public,
                                          'signature':base64.b64encode(signature).decode()}}

    def grant(self, ident):
        status, result = self.guest(PATH, {'action':'challenge','device_id':ident})
        self.assertEqual(status, 200, result)
        proof = self.signed(result, self.key)
        wrong = self.signed(result, self.other_key)
        self.assertEqual(self.guest(PATH, wrong)[0], 403)
        status, result = self.guest(PATH, proof)
        self.assertEqual(status, 200, result)
        self.assertEqual(self.guest(PATH, proof)[0], 403)
        return result['guest_token']

    def test_guest_access_after_logout_and_redaction(self):
        account = self.login(self.alice_id)
        ident = self.enroll_device(account)
        self.assertEqual(self.call(account, '/api/logout', {})[0], 200)
        token = self.grant(ident)
        diagnostics = self.registry.diagnostic_log
        diagnostics.append('Service','Wallet Server V1 Build 56 listeners ready · pid=888')
        diagnostics.append('Ownership','private data marker')
        diagnostics.append('Agent protocol','connection_token=synthetic-secret · private host')
        event(diagnostics, 'agent_reconnected', node='a'*32)
        event(diagnostics, 'sign_result_accepted', workflow='b'*32, reason='verified')
        status, logs = self.guest(LOGS, {}, bearer=token)
        self.assertEqual(status, 200)
        self.assertIn('listeners ready',logs['text'])
        self.assertIn('agent_reconnected',logs['text'])
        for blocked in ('sign_result_accepted','private data','private host','node_ref','synthetic-secret','pid='):
            self.assertNotIn(blocked,logs['text'])
        snapshot = {'rates':[{'label':'High Priority','sat_per_vbyte':'2','private':'secret'}],
                    'projected_blocks':[{'index':0,'tx_count':7,'debug':'secret'}],
                    'recent_blocks':[{'hash':'a'*64,'height':123,'timestamp':456}],
                    'source':'private host','warning':'secret','projection_progress':{'received':1,'total':2,'extra':'secret'}}
        with patch.object(FeeService,'snapshot',return_value=snapshot):
            status, data = self.guest(MEMPOOL, {'action':'snapshot'}, bearer=token)
        self.assertEqual(status,200)
        self.assertEqual(data['rates'],[{'label':'High Priority','sat_per_vbyte':'2'}])
        self.assertEqual(data['projected_blocks'],[{'index':0,'tx_count':7}])
        self.assertEqual(data['recent_blocks'][0]['height'],123)
        self.assertNotIn('secret', str(data))
        self.assertNotIn('private host', str(data))
        self.assertEqual(self.call(None, '/api/logs', headers={'Authorization':'Bearer '+token})[0],403)
        self.assertEqual(self.call(None, '/api/client/v1/remote-logs', {'action':'targets'},
                                  headers={'Authorization':'Bearer '+token})[0],403)
        self.assertEqual(self.guest(MEMPOOL,{'action':'track','txid':'a'*64,'method':'listwallets'},bearer=token)[0],400)
        self.assertEqual(self.guest(MEMPOOL,{'action':'address','address':'wallet'},bearer=token)[0],400)
        self.assertEqual(self.guest(LOGS, {'path':'../config.cfg'}, bearer=token)[0],400)

    def test_bootstrap_headers_and_bare_node_registration_do_not_grant_access(self):
        status, result = self.call(None,'/api/session',{},headers={'X-Wallaby-Request':'1'})
        self.assertEqual(status,200)
        anonymous = result['token']
        self.assertEqual(result['trusted_device_guest_version'],1)
        self.assertEqual(self.guest(PATH,{'action':'enroll'},account=anonymous)[0],403)
        token, _ = self.node()
        registered = self.register(token,self.other_key,agent=True)
        self.assertEqual(self.guest(PATH,{'action':'challenge','device_id':registered})[0],403)
        self.assertEqual(self.guest(MEMPOOL, {'action':'snapshot'}, account=anonymous)[0],403)
        self.assertEqual(self.guest(LOGS, {})[0],403)
        self.assertEqual(self.call(None,'/api/fees')[0],403)
        self.assertEqual(self.call(anonymous,'/api/fees/track?txid='+'c'*64)[0],403)
        self.assertEqual(self.call(None,PATH,{'action':'enroll'},
                                  headers={'Origin':'http://localhost','X-Wallaby-Request':'1'})[0],403)
        with patch.object(FeeService,'snapshot',return_value={'rates':[]}):
            self.assertEqual(self.call(self.alice,'/api/fees')[0],200)

    def test_never_authenticated_public_mempool_is_separate_and_bounded(self):
        with patch.object(FeeService, 'snapshot', return_value={
                'rates':[{'label':'High Priority','sat_per_vbyte':'3','hidden':'secret'}],
                'source':'private node','warning':'secret'}):
            code, snapshot = self.guest(PUBLIC_MEMPOOL, {'action':'snapshot'})
        self.assertEqual(code, 200)
        self.assertEqual(snapshot['rates'],[{'label':'High Priority','sat_per_vbyte':'3'}])
        self.assertNotIn('secret',str(snapshot))
        self.assertNotIn('private node',str(snapshot))
        self.assertEqual(self.guest(PUBLIC_MEMPOOL,{'action':'snapshot'},account=self.alice)[0],400)
        self.assertEqual(self.call(None,PUBLIC_MEMPOOL,{'action':'snapshot'},
                                   headers={'Origin':'http://localhost','X-Wallaby-Request':'1'})[0],403)
        self.assertEqual(self.call(None,PUBLIC_MEMPOOL)[0],405)
        self.assertEqual(self.guest(PUBLIC_MEMPOOL,{'action':'track','txid':'d'*64,'method':'listwallets'})[0],400)
        self.assertEqual(self.guest(PUBLIC_MEMPOOL,{'action':'track','txid':'not-valid'})[0],400)
        self.assertEqual(self.guest(LOGS,{})[0],403)
        self.assertEqual(self.call(None,'/api/client/v1/remote-logs',{'action':'targets'})[0],403)

    def test_public_txid_lookup_cannot_fall_back_to_wallet_rpc(self):
        ident = self.enroll_device(self.alice)
        bearer = self.grant(ident)
        txid, block = 'c'*64, 'd'*64
        node = {'id':'fixture','ready':True}
        fixtures = [
            {'state':'failed'}, {'state':'succeeded','result':{
                'txid':txid,'blockhash':block,'confirmations':2,'hex':'omitted'}},
            {'state':'succeeded','result':{'hash':block,'height':55,'confirmations':2}},
        ]
        with (patch.object(self.registry,'client_inventory_nodes',return_value=[node]),
              patch.object(self.registry.rpc,'call',side_effect=fixtures) as rpc):
            code, reply = self.guest(MEMPOOL, {'action':'track','txid':txid}, bearer=bearer)
        self.assertEqual((code,reply),(200,{'txid':txid,'status':'confirmed',
                                           'block_height':55,'block_hash':block}))
        self.assertEqual([call.args[1] for call in rpc.call_args_list],
                         ['getmempoolentry','getrawtransaction','getblockheader'])
        self.assertTrue(all(len(call.args)==3 and 0 < call.kwargs['timeout_seconds'] <= 3
                            for call in rpc.call_args_list))
        with (patch.object(self.registry,'client_inventory_nodes',return_value=[node]),
              patch.object(self.registry.rpc,'call',return_value={'state':'failed','error':{
                        'message':'private RPC error'}}) as rpc):
            code, reply = self.guest(MEMPOOL, {'action':'track','txid':txid}, bearer=bearer)
        self.assertEqual(code,503)
        self.assertNotIn('private',str(reply))
        self.assertEqual([call.args[1] for call in rpc.call_args_list],['getmempoolentry','getrawtransaction'])

    def test_restore_excludes_device_grants_and_credential_change_revokes_guest(self):
        ident = self.enroll_device(self.bob)
        bearer = self.grant(ident)
        self.assertEqual((self.root/'data'/FILE).stat().st_mode & 0o777,0o600)
        with self.assertRaises(ValueError):
            safe_name('data/'+FILE)
        ProfileArchive(self.registry.config).save()
        self.pool.auth.reset_account(self.bob_id)
        self.assertEqual(self.guest(LOGS, {}, bearer=bearer)[0],403)
        self.assertEqual(self.guest(PATH, {'action':'challenge','device_id':ident})[0],403)
        from enroll_wallet_account import Tunnel, enroll
        enroll(Tunnel(self.server.server_port),user=self.bob_id,name=None,password=self.password)
        type(self).bob = self.login(self.bob_id)

    def test_partial_collection_keeps_ready_results_and_reports_expiry(self):
        _, target = self.pair()
        request = self.start(target)
        self.assertEqual(self.remote(self.bob,'poll')[1]['requests'][0]['request_id'],request)
        self.assertEqual(self.remote(self.bob,'submit',request_id=request,events=[])[0],200)
        from client_inventory import PRESENCE
        self.assertEqual(self.call(self.bob,PRESENCE,{'action':'leave'})[0],200)
        self.assertEqual(self.remote(self.bob,'collect_result',request_id=request)[0],409)
        self.assertEqual(self.remote(self.alice,'result',request_id=request)[0],409)
        self.assertEqual(self.remote(self.alice,'collect_result',request_id=request)[1]['status'],'ready')
        self.assertEqual(self.remote(self.alice,'collect_result',request_id=request)[0],409)
        self.now += 61
        self.advertise_logs(self.bob,self.other_key)
        missing = self.start(target)
        self.assertEqual(self.call(self.bob,PRESENCE,{'action':'leave'})[0],200)
        self.assertEqual(self.remote(self.alice,'collect_result',request_id=missing)[1],{'status':'unavailable'})
        self.now += 61
        self.assertEqual(self.remote(self.alice,'collect_result',request_id=missing)[1],{'status':'expired'})
