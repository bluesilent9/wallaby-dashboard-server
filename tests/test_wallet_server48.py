"""Remote diagnostic routing using synthetic accounts and signed Desktop sessions."""
import base64
import subprocess

from client_inventory import NAMESPACE, PRESENCE
from remote_client_logs import PATH
from setup_signatures import canonical
from test_wallet_server45 import ClientsHTTP as Fixture


class RemoteLogsHTTP(Fixture):
    def setUp(self):
        super().setUp()
        self.relay = self.pool.remote_logs
        self.relay.rows.clear()
        self.now = 1000
        self.relay.clock = lambda: self.now

    def advertise_logs(self, token, key, hostname='same-fixture-host'):
        status, result = self.call(token, PRESENCE, {'action':'challenge'})
        self.assertEqual(status,200)
        message = dict(result['message'],hostname=hostname,mac=None,
                       client_version='1.0.0~dev36',remote_logs_version=1)
        signature = subprocess.run(['/usr/bin/ssh-keygen','-Y','sign','-f',str(key),'-n',NAMESPACE],
                                   input=canonical(message),capture_output=True,check=True).stdout
        public = ' '.join(key.with_suffix('.pub').read_text().split()[:2])
        status, reply = self.call(token,PRESENCE,{'action':'register','proof':{'message':message,
            'public_key':public,'signature':base64.b64encode(signature).decode()}})
        self.assertEqual(status,200,reply)
        return reply['device_id']

    def remote(self, token, action, **fields):
        return self.call(token, PATH, {'action':action,**fields})

    def pair(self):
        own=self.advertise_logs(self.alice,self.key)
        target=self.advertise_logs(self.bob,self.other_key)
        return own,target

    def start(self, target):
        code,result=self.remote(self.alice,'start',device_id=target)
        self.assertEqual(code,200,result)
        return result['request_id']

    def test_requester_exclusion_and_exact_session_single_use(self):
        own,target=self.pair()
        self.assertEqual(self.remote(self.alice,'targets')[1]['targets'],
                         [{'device_id':target,'hostname':'same-fixture-host'}])
        self.assertEqual(self.remote(self.alice,'start',device_id=own)[0],409)
        alternate=self.login(self.bob_id)
        self.assertEqual(self.advertise_logs(alternate,self.key),own)
        self.assertEqual(len(self.remote(self.alice,'targets')[1]['targets']),1)
        request=self.start(target)
        self.assertEqual(self.remote(alternate,'poll')[1]['requests'],[])
        self.assertEqual(self.remote(self.bob,'submit',request_id=request,events=[])[0],409)
        self.assertEqual(self.remote(self.bob,'poll')[1]['requests'][0]['request_id'],request)
        self.assertEqual(self.remote(self.bob,'poll')[1]['requests'],[])
        self.assertEqual(self.remote(alternate,'submit',request_id=request,events=[])[0],409)
        secret='fixture-wallet-or-key-value'
        marked=[{'operation':'reconnect','outcome':'restored','free_text':secret}]
        self.assertEqual(self.remote(self.bob,'submit',request_id=request,events=marked)[0],400)
        events=[{'operation':'reconnect','outcome':'restored'}]
        self.assertEqual(self.remote(self.bob,'submit',request_id=request,events=events)[0],200)
        self.assertEqual(self.remote(self.bob,'submit',request_id=request,events=events)[0],409)
        self.assertEqual(self.remote(self.bob,'result',request_id=request)[0],409)
        self.assertIn('reconnect · restored',self.remote(self.alice,'result',request_id=request)[1]['text'])
        self.assertEqual(self.remote(self.alice,'result',request_id=request)[0],409)
        self.assertNotIn(secret,self.pool.nodes.log_text())

    def test_ordinary_accounts_and_capability_visibility(self):
        own,target=self.pair()
        self.assertIsNone(getattr(self.relay,'admin_path',None))
        self.assertEqual(self.remote(None,'targets')[0],403)
        capabilities=self.call(self.bob,'/api/client/v1/capabilities')[1]
        self.assertEqual(capabilities['remote_client_logs_policy'],'authenticated_peers')
        self.assertNotIn('remote_client_logs_admin',capabilities)
        code, request = self.remote(self.bob,'start',device_id=own)
        self.assertEqual(code,200,request)
        ident = request['request_id']
        self.assertEqual(self.remote(self.alice,'poll')[1]['requests'][0]['request_id'],ident)
        self.assertEqual(self.remote(self.alice,'submit',request_id=ident,events=[])[0],200)
        self.assertEqual(self.remote(self.bob,'result',request_id=ident)[1]['status'],'ready')
        self.assertEqual(self.call(self.bob,PRESENCE,{'action':'leave'})[0],200)
        self.register(self.bob,self.other_key)
        self.assertEqual(self.remote(self.alice,'targets')[1]['targets'],[])
        self.advertise_logs(self.bob,self.other_key)
        self.assertEqual(len(self.remote(self.alice,'targets')[1]['targets']),1)
        self.call(self.bob,PRESENCE,{'action':'leave'})

    def test_expiry_and_offline_cancel(self):
        _,target=self.pair()
        request=self.start(target)
        self.now+=61
        self.assertEqual(self.remote(self.bob,'poll')[1]['requests'],[])
        self.assertEqual(self.remote(self.alice,'result',request_id=request)[0],409)
        request=self.start(target)
        self.remote(self.bob,'poll')
        self.call(self.bob,PRESENCE,{'action':'leave'})
        self.advertise_logs(self.bob,self.other_key)
        self.assertEqual(self.remote(self.bob,'submit',request_id=request,events=[])[0],409)
        # Observe disappearance at logout to ensure this exact old session is invalidated.
        self.pool.auth.release_login(self.bob)
        self.addCleanup(lambda:setattr(type(self),'bob',self.login(self.bob_id)))
        self.assertEqual(self.remote(self.alice,'targets')[1]['targets'],[])
        self.assertEqual(self.remote(self.alice,'result',request_id=request)[0],409)

    def test_version_pre_login_and_node_reconnect(self):
        response=self.call(None,'/api/session',{},headers={'X-Wallaby-Request':'1'})[1]
        from version import BUILD, PACKAGE_VERSION
        self.assertEqual(response['server_version'],PACKAGE_VERSION)
        self.assertEqual(response['server_build'],BUILD)
        self.assertEqual(set(response),{'server_version','server_build','token','trusted_device_guest_version','pinned_tunnel_mempool_version'})
        self.assertEqual(self.call(response['token'],PATH,{'action':'targets'})[0],403)
        token,_=self.node()
        device=self.register(token,self.key,agent=True)
        self.assertEqual(self.rows()[0]['client_version'],'1.0.0~dev31')
        self.assertEqual(self.rows()[0]['id'],device)
        self.call(token,'/agent/v1/disconnect',{},agent=True)
        token,_=self.node()
        self.assertEqual(self.register(token,self.key,agent=True),device)
        self.assertEqual(self.rows()[0]['agent_version'],'2.0.0~dev133')
