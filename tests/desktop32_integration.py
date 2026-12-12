"""Separate Desktop import process: actual adapter against an isolated Server."""
import sys,os,json,subprocess,http.client
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,sys.argv[1]);from desktop_http import DesktopState
port=int(sys.argv[2]);uid,password,client_js=sys.argv[3:6]
original=http.client.HTTPConnection
# Redirect only the fixed SSH tunnel destination to the temporary Server port.
def connection(host,destination,**kw):
 assert host=='::1' and destination==38951
 return original('::1',port,**kw)
def client(action,**params):
 r=subprocess.run([os.environ['WALLABY_NODE'],client_js],input=json.dumps({'action':action,'params':params}),capture_output=True,text=True,check=True);return json.loads(r.stdout)
state=DesktopState(SimpleNamespace())
with patch('desktop_http.require_tunnel'),patch('desktop_http.http.client.HTTPConnection',side_effect=connection):
 def post(path,data):
  status,value=state.remote(path,json.dumps(data).encode(),'POST',token=state.token);assert status==200,(status,value);return value
 post('/api/session',{});status,chooser=state.remote('/api/family',token=state.token);assert status==200 and chooser['user'] is None and next(u for u in chooser['users'] if u['id']==uid)['date_of_birth']=='01/01/1980'
 info=post('/api/auth/info',{'user_id':uid});assert not info['registration_required']
 start=client('startLogin',password=password);reply=post('/api/auth/start',{'user_id':uid,'mode':'login','request':start['startLoginRequest']})
 proof=client('finishLogin',password=password,clientLoginState=start['clientLoginState'],loginResponse=reply['response'],identifiers={'client':uid,'server':state.server_id},keyStretching={'argon2id-custom':{'iterations':3,'memory':65536,'parallelism':1}})
 before=state.token;post('/api/auth/finish',{'id':reply['id'],'request':proof['finishLoginRequest']});assert state.user['id']==uid and state.token!=before
 status,data=state.remote('/api/client/v1/capabilities',token=state.token);assert status==200 and data['server_id']==state.server_id and data['node_connected'] is False
 status,family=state.remote('/api/family',token=state.token);assert status==200 and family['user']['id']==uid
print('Desktop OPAQUE login and capability validation passed')
