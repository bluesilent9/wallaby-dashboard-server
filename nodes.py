"""SSH-carried agent presence. Claimed MAC/hostname are identity hints, not credentials."""
from version import BUILD as SERVER_BUILD, PACKAGE_VERSION
from datetime import datetime,timezone
from pathlib import Path
import hashlib,json,re,secrets,threading,time,uuid
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit
import socket
import traceback
from diagnostic_log import DiagnosticLog
from workflow_diagnostics import event
from storage import storage_lock
from agent_rpc import RPCBroker,capabilities,METHODS,MAX_RESULT_BYTES
from decimal import Decimal
from client_inventory import AGENT_PRESENCE, ClientInventory, InventoryError, timestamp
from remote_client_logs import NODE_PATH as REMOTE_NODE_LOGS, MAX_BODY as REMOTE_LOG_LIMIT, POLICY as REMOTE_LOG_POLICY, RemoteLogError

DEFAULT_AGENT_PORT=56443
HEARTBEAT_SECONDS=15
DISCONNECT_SECONDS=45
MAX_CONNECTIONS=256

def utc():return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')

def identity(mac,hostname):
    if not isinstance(mac,str) or not re.fullmatch(r'[0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5}',mac):raise ValueError('Provide a six-byte MAC address.')
    mac=mac.lower().replace('-',':')
    if mac in ('00:00:00:00:00:00','ff:ff:ff:ff:ff:ff') or int(mac[:2],16)&1:raise ValueError('Provide a unicast device MAC address.')
    if not isinstance(hostname,str) or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?',hostname):raise ValueError('Provide a valid client hostname.')
    return mac,hostname.rstrip('.').lower()

class NodeRegistry:
    def __init__(self,config,clock=time.monotonic):
        self.config=Path(config);self.path=self.config.with_name('data')/'nodes.json';self.clock=clock
        self.lock=threading.RLock();self.connections={};self.warnings={};self.sync_warning_cache=[];self.sync_warning_at=0;self.sync_warning_lock=threading.Lock();self.read_by={};self.diagnostic_log=DiagnosticLog(self.config.parent/'logs');self.rpc=RPCBroker(self)
        from node_health import Health
        from agent_hub import AgentHub
        self.health=Health(self);self.hub=AgentHub(self);self.clients=ClientInventory(self.config,clock)
        from vault_monitor import VaultMonitor
        self.vaults=VaultMonitor(self)
    def protocol_error(self,path,exc):
        if path in ('/agent/v2/exchange','/agent/v1/relay','/agent/v1/register'):
            name='agent_token_rejected' if isinstance(exc,PermissionError) else {
                '/agent/v2/exchange':'agent_exchange_rejected',
                '/agent/v1/relay':'agent_relay_rejected',
                '/agent/v1/register':'agent_registration_rejected',
            }[path]
            reason=('connection_unavailable' if isinstance(exc,PermissionError) else
                    'invalid_request' if isinstance(exc,(ValueError,TypeError,UnicodeError,RecursionError)) else
                    'internal_failure')
            event(self.diagnostic_log,name,reason=reason)
            return
        frames=traceback.extract_tb(exc.__traceback__)[-2:];location=' → '.join(Path(f.filename).name+':'+str(f.lineno)+' '+f.name for f in frames)
        self.diagnostic_log.append('Agent protocol',path.split('?')[0][:80]+' · '+type(exc).__name__+': '+str(exc)[:400]+(' · '+location if location else ''))
    def log_text(self):
        from version import LABEL
        from datetime import datetime,timezone
        with self.lock:
            active=[c['hostname']+' · Agent '+str(c.get('agent_version') or 'not reported')+' · '+str(len(c.get('rpc_methods',[])))+' read-only methods' for c in self.connections.values()]
        header=LABEL+' · Wallaby Dashboard diagnostic export\n'+datetime.now(timezone.utc).strftime('%d/%m/%Y %H:%M:%S UTC')+' · Export time\nRetention: 7 UTC calendar days, maximum 1 MiB per day. No RPC payloads or credentials.\nConnected Agents: '+(' ; '.join(sorted(active)) if active else 'none')+'\n\n'
        return header+self.diagnostic_log.text()
    @staticmethod
    def validate(data):
        if not isinstance(data,dict) or set(data)!={'version','nodes'} or data['version']!=1 or not isinstance(data['nodes'],list) or len(data['nodes'])>10000:raise ValueError('Invalid node registry.')
        ids=set();macs=set()
        for row in data['nodes']:
            if not isinstance(row,dict) or set(row)!={'id','mac','hostname','first_seen_utc','last_seen_utc'}:raise ValueError('Invalid node record.')
            if not re.fullmatch('[0-9a-f]{32}',str(row['id'])) or row['id'] in ids:raise ValueError('Invalid node ID.')
            mac,host=identity(row['mac'],row['hostname'])
            if mac!=row['mac'] or host!=row['hostname'] or mac in macs:raise ValueError('Invalid node identity.')
            ids.add(row['id']);macs.add(mac)
            for key in ('first_seen_utc','last_seen_utc'):
                try:datetime.strptime(row[key],'%Y-%m-%dT%H:%M:%SZ')
                except (TypeError,ValueError):raise ValueError('Invalid node timestamp.') from None
        return data
    def _read(self):
        return self.validate(json.loads(self.path.read_text(encoding='utf-8'))) if self.path.exists() else {'version':1,'nodes':[]}
    def _write(self,data):
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True);temp=self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');temp.chmod(0o600);temp.replace(self.path)
    def reset(self):
        # Live connections never survive clearing/loading a profile.
        with self.lock:self.rpc.reset();self.connections.clear();self.warnings.clear();self.read_by.clear();self.health.values.clear();self.hub.reset_live();self.vaults.reset();self.clients.reset()
    def _expire(self):
        now=self.clock()
        for token in list(self.connections):
            if now-self.connections[token]['seen']>=DISCONNECT_SECONDS:
                c=self.connections[token];pending=sum(r['token']==token and r['state'] in ('queued','delivered','running') for r in self.rpc.rows.values())
                self.diagnostic_log.append('Agent protocol','Connection expired · node='+c['hostname']+' · authenticated_traffic_age_s='+str(round(now-c['seen'],1))+' · pending_rpc='+str(pending))
                event(self.diagnostic_log,'agent_connection_expired',node=c['node_id'])
                self.rpc.disconnected(token);del self.connections[token];self.clients.forget_node(token,c['node_id'])
    def register(self,mac,hostname,rpc,agent_version):
        mac,hostname=identity(mac,hostname)
        from agent_protocol import require_current
        require_current(agent_version);methods=capabilities(rpc)
        with self.lock,storage_lock(self.config):
            self._expire()
            if len(self.connections)>=MAX_CONNECTIONS:raise ValueError('Agent connection limit reached.')
            data=self._read();node=next((n for n in data['nodes'] if n['mac']==mac),None);stamp=utc()
            reconnecting=node is not None
            if node is None:
                if len(data['nodes'])>=10000:raise ValueError('Node registry is full.')
                node={'id':uuid.uuid4().hex,'mac':mac,'hostname':hostname,'first_seen_utc':stamp,'last_seen_utc':stamp};data['nodes'].append(node)
            elif not any(c['mac']==mac for c in self.connections.values()):node['hostname']=hostname
            node['last_seen_utc']=stamp;self._write(data)
            token=secrets.token_urlsafe(32);self.connections[token]={'node_id':node['id'],'mac':mac,'hostname':hostname,'seen':self.clock(),'rpc_methods':methods,'token':token,'agent_version':agent_version}
            self._conflicts()
            self.diagnostic_log.append('Agent protocol','Registration accepted · node '+node['id'][:12]+' · Agent '+agent_version+' · '+str(len(methods))+' read-only RPC methods.')
            event(self.diagnostic_log,'agent_reconnected' if reconnecting else 'agent_registration',node=node['id'])
            return {'protocol':'wallaby-agent','version':1,'connection_token':token,'node_id':node['id'],'heartbeat_seconds':HEARTBEAT_SECONDS,'disconnect_after_seconds':DISCONNECT_SECONDS,'capabilities':['presence']+(['rpc'] if methods else []),'rpc_methods':methods,'commands':[]}
    def heartbeat(self,token,disconnect=False):
        with self.lock,storage_lock(self.config):
            self._expire();connection=self.connections.get(token)
            if not connection:raise PermissionError('Connection expired. Register again.')
            if disconnect:
                self.rpc.disconnected(token)
                del self.connections[token]
                self.clients.forget_node(token,connection['node_id'])
                event(self.diagnostic_log,'agent_disconnected',node=connection['node_id'])
            else:
                connection['seen']=self.clock();data=self._read()
                for node in data['nodes']:
                    if node['id']==connection['node_id']:node['last_seen_utc']=utc()
                self._write(data)
            self._conflicts()
            return {'ok':True,'commands':[] if disconnect else self.rpc._commands(token)}
    def _conflicts(self):
        groups={}
        for c in self.connections.values():
            for kind in ('mac','hostname'):groups.setdefault((kind,c[kind]),[]).append(c)
        active={}
        for (kind,value),rows in sorted(groups.items()):
            if len(rows)<2:continue
            key='node-conflict-'+hashlib.sha256((kind+':'+value).encode()).hexdigest()[:24]
            prior=self.warnings.get(key)
            active[key]=prior or {'id':key,'kind':'node_conflict','severity':'red','dismissible':False,'target':'nodes','created_utc':utc(),'text':'Warning: Conflicting node '+('MAC address' if kind=='mac' else 'hostname')+' ('+value+'). This could either be spoofing or something is misconfigured.'}
        for warning in self.sync_warning_cache:
            prior=self.warnings.get(warning['id'])
            active[warning['id']]=dict(warning,created_utc=prior['created_utc'] if prior else warning['created_utc'])
        self.warnings=active
        self.rpc.reconcile()
        active_ids=set(active)
        for user in self.read_by:self.read_by[user].intersection_update(active_ids)
    def ready_for_builders(self,*,refresh=True):
        """Presence alone is insufficient; require fresh, synced Core health."""
        with self.lock:
            self._expire()
            claims=[c for c in self.connections.values() if 'getblockchaininfo' in c.get('rpc_methods',[]) and self.rpc._unique(c)]
            ready=any(self.health.status(c).get('state')=='ready' for c in claims)
            if refresh:self.health.refresh(claims)
            return ready
    def client_status(self):
        """Data-only connectivity/readiness; never schedule health or discovery."""
        with self.lock:
            ready=self.ready_for_builders(refresh=False)
            connected=bool(self.connections)
            return {'node_connected':connected,'node_ready_for_builders':connected and ready}
    def presence(self):
        with self.lock:
            self._expire();data=self._read();rows=[]
            for n in data['nodes']:
                claims=[c for c in self.connections.values() if c['node_id']==n['id']]
                unique=len(claims)==1 and self.rpc._unique(claims[0])
                rows.append(dict(n,connected=bool(claims),rpc_ready=unique and bool(claims[0].get('rpc_methods')),
                    rpc_methods=claims[0].get('rpc_methods',[]) if unique else [],
                    blockchain=self.health.status(claims[0]) if unique else {}))
            return {'nodes':rows}
    def client_inventory_nodes(self):
        with self.lock:
            self._expire()
            now = self.clock()
            rows = []
            for token, connection in self.connections.items():
                unique = self.rpc._unique(connection)
                health = self.health.status(connection)
                verified = (unique and 'getblockchaininfo' in connection['rpc_methods']
                            and health.get('chain') == 'main'
                            and health.get('state') in {'ready', 'downloading', 'synchronising'}
                            and time.monotonic() - self.health.values.get(token, {}).get(
                                'checked_at', float('-inf')) <= 60)
                rows.append({'id': connection['node_id'], 'token': token, 'unique': unique,
                             'hostname': connection['hostname'], 'mac': connection['mac'],
                             'agent_version': connection['agent_version'],
                             'last_seen': connection['seen'],
                             'last_seen_utc': timestamp(now - connection['seen']),
                             'rpc_verified': verified, 'ready': verified and health['state'] == 'ready'})
            return rows

    def card_snapshot(self):
        state=self.presence()
        with self.lock:claims=[dict(c) for c in self.connections.values()]
        for node in state['nodes']:
            matching=[c for c in claims if c['node_id']==node['id']]
            node['agent']={'version':matching[0].get('agent_version') if len(matching)==1 else None}
        self.health.refresh([c for c in claims if c.get('rpc_methods')])
        return dict(state,warnings=[])
    def refresh_sync_warnings(self):
        try:
            stat=self.hub.path.stat();signature=(stat.st_mtime_ns,stat.st_size,stat.st_ino)
        except OSError:signature=None
        if signature==getattr(self,'sync_warning_signature',None) and time.monotonic()-self.sync_warning_at<10:return
        if not self.sync_warning_lock.acquire(blocking=False):return
        try:
            self.sync_warning_cache=self.hub.sync_warnings();self.sync_warning_at=time.monotonic();self.sync_warning_signature=signature
        finally:self.sync_warning_lock.release()
    def snapshot(self):
        self.refresh_sync_warnings()
        with self.lock,storage_lock(self.config):
            self._expire();self._conflicts();data=self._read();rows=[]
            for n in data['nodes']:
                claims=[c for c in self.connections.values() if c['node_id']==n['id']]
                rows.append(dict(n,blockchain=self.health.status(claims[0]) if len(claims)==1 else {},agent=self.hub.node_summary(n['id']),connected=bool(claims),connection_count=len(claims),reported_hostnames=sorted({c['hostname'] for c in claims}),rpc_ready=len(claims)==1 and bool(claims[0].get('rpc_methods')) and self.rpc._unique(claims[0]),rpc_methods=claims[0].get('rpc_methods',[]) if len(claims)==1 and self.rpc._unique(claims[0]) else []))
            self.health.refresh([c for c in self.connections.values() if c.get('rpc_methods') and self.rpc._unique(c)])
            return {'nodes':sorted(rows,key=lambda r:(r['hostname'],r['mac'])),'warnings':[dict(w) for w in self.warnings.values()]}
    def notifications(self,user,read=False,*,refresh=True):
        if refresh:self.refresh_sync_warnings()
        with self.lock:
            self._expire();self._conflicts();seen=self.read_by.setdefault(user,set())
            if read:seen.update(self.warnings)
            return [dict(n,read=n['id'] in seen) for n in self.warnings.values()]

def create_agent_server(registry,port=DEFAULT_AGENT_PORT,gate=None,ipv6=True,ipv4=True):
    from contextlib import nullcontext
    class Handler(BaseHTTPRequestHandler):
        def setup(self):super().setup();self.connection.settimeout(10)
        def log_message(self,*args):pass
        def reply(self,data,status=200):
            body=json.dumps(data).encode()
            write_started=time.monotonic()
            interrupted=False
            reason=None
            try:
                self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError,TimeoutError) as exc:
                self.close_connection=True
                interrupted=True
                reason={BrokenPipeError:'socket_broken_pipe',ConnectionResetError:'socket_reset',
                        TimeoutError:'socket_timeout'}.get(type(exc),'socket_interrupted')
            if getattr(self,'operation',None):
                registry.diagnostic_log.request_timing('Agent HTTP',self.operation,status,
                    self.request_started,write_started,interrupted,self.profile_gate_wait,reason)
        def safe(self):
            from launch_wallaby_wallet_server import loopback_authority
            return len(self.headers.get_all('Host',[]))==1 and loopback_authority(self.headers['Host']) and not self.headers.get_all('Origin')
        def do_GET(self):
            if not self.safe():return self.reply({'error':'SSH loopback agent endpoint required.'},403)
            if self.path!='/agent/v1/health':return self.reply({'error':'Not found'},404)
            return self.reply({'protocol':'wallaby-agent','version':1,'capabilities':['presence','rpc','wallet_relay_v1','clients_inventory_v1'],'server_version':PACKAGE_VERSION,'server_build':SERVER_BUILD,'remote_client_logs_node_version':1,'remote_client_logs_policy':REMOTE_LOG_POLICY,'rpc_methods':sorted(METHODS)})
        def do_POST(self):
            self.request_started=time.monotonic()
            self.profile_gate_wait=0
            endpoints={'/agent/v1/register':'register','/agent/v1/heartbeat':'heartbeat',
                       '/agent/v1/disconnect':'disconnect','/agent/v1/poll':'poll',
                       '/agent/v1/ack':'ack','/agent/v1/result':'result',
                       '/agent/v1/relay':'relay','/agent/v2/exchange':'exchange',
                       AGENT_PRESENCE:'client_presence', REMOTE_NODE_LOGS:'remote_logs'}
            self.operation=endpoints.get(self.path)
            if not self.safe() or self.headers.get('X-Wallaby-Agent')!='1':
                registry.protocol_error(self.path,ValueError('Request rejected: loopback Host, no browser Origin and X-Wallaby-Agent: 1 are required.'));return self.reply({'error':'An agent protocol request is required.'},403)
            if self.headers.get_content_type()!='application/json' or self.headers.get('Transfer-Encoding'):
                registry.protocol_error(self.path,ValueError('Request rejected: length-delimited application/json is required.'));return self.reply({'error':'Send a length-delimited JSON request.'},400)
            try:
                sizes=self.headers.get_all('Content-Length',[])
                if len(sizes)!=1:raise ValueError('Provide one Content-Length.')
                length=int(sizes[0])
                limit=20*1024*1024 if self.path=='/agent/v2/exchange' else 70000 if self.path=='/agent/v1/relay' else MAX_RESULT_BYTES+4096 if self.path=='/agent/v1/result' else REMOTE_LOG_LIMIT if self.path==REMOTE_NODE_LOGS else 4096
                if not 0<length<=limit:raise ValueError('Agent request exceeds its size limit · boundary=dashboard_http · limit_bytes='+str(limit)+' · declared_bytes='+str(length)+'.')
                raw=self.rfile.read(length)
                if len(raw)!=length:raise ValueError('Incomplete agent request.')
                def unique(pairs):
                    data={}
                    for k,v in pairs:
                        if k in data:raise ValueError('Duplicate JSON field.')
                        data[k]=v
                    return data
                data=json.loads(raw,object_pairs_hook=unique,parse_float=float if self.path=='/agent/v2/exchange' else Decimal,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('Non-finite JSON number.')))
                if not isinstance(data,dict):raise ValueError('Expected an object.')
                gate_started=time.monotonic()
                with gate.access() if gate else nullcontext():
                    self.profile_gate_wait=time.monotonic()-gate_started
                    if self.path=='/agent/v1/register':
                        if set(data)!={'mac','hostname','rpc'}:raise ValueError('Expected mac, hostname and current RPC capabilities.')
                        return self.reply(registry.register(data['mac'],data['hostname'],data['rpc'],self.headers.get('X-Wallaby-Agent-Version')))
                    if not self.operation:return self.reply({'error':'Not found'},404)
                    auth=self.headers.get('Authorization','')
                    if not auth.startswith('Bearer '):
                        if self.path==AGENT_PRESENCE:
                            raise InventoryError(403, 'An authenticated node connection is required.')
                        raise PermissionError('Connection token required.')
                    token=auth[7:]
                    if self.path==REMOTE_NODE_LOGS:
                        if len(self.headers.get_all('Authorization',[]))!=1 or not hasattr(registry,'remote_logs'):
                            raise RemoteLogError(403,'The node diagnostics connection is unavailable.')
                        return self.reply(registry.remote_logs.request_node(token,data))
                    if self.path==AGENT_PRESENCE:
                        def authorize():
                            with registry.lock:
                                registry._expire()
                                row = registry.connections.get(token)
                                if not row or not registry.rpc._unique(row):
                                    raise InventoryError(403, 'An authenticated unique node connection is required.')
                                return row['node_id']
                        return self.reply(registry.clients.dispatch('node',token,authorize,data))
                    if self.path=='/agent/v1/relay':
                        peer=registry.hub.relay.agent(token)
                        try:
                            result=registry.hub.relay.dispatch(peer,data)
                        except (ValueError,PermissionError):
                            if data.get('action')=='register':
                                event(registry.diagnostic_log,'agent_relay_registration_rejected',reason='invalid_request',
                                      started=self.request_started)
                            raise
                        if data.get('action')=='register':
                            event(registry.diagnostic_log,'agent_relay_registered',started=self.request_started)
                        return self.reply(result)
                    if self.path=='/agent/v2/exchange':return self.reply(registry.hub.exchange(token,data,self.headers.get('X-Wallaby-Agent-Version')))
                    if self.path=='/agent/v1/poll':
                        if set(data)-{'wait_seconds'}:raise ValueError('Unexpected poll fields.')
                        # Do not hold the profile gate during a long poll: reset
                        # invalidates its token and wakes it immediately.
                        pass
                    elif self.path=='/agent/v1/ack':
                        if set(data)!={'id'} or not isinstance(data['id'],str):raise ValueError('Expected an RPC request ID.')
                        return self.reply(registry.rpc.ack(token,data['id']))
                    elif self.path=='/agent/v1/result':
                        if set(data) not in ({'id','result'},{'id','error'}) or not isinstance(data['id'],str):raise ValueError('Expected id and exactly one of result/error.')
                        if 'error' in data and data['error'] is None:raise ValueError('An error response must describe the error.')
                        return self.reply(registry.rpc.result(token,data['id'],result=data.get('result'),error=data.get('error')))
                    else:
                        if data:raise ValueError('Heartbeat/disconnect body must be {}.')
                        return self.reply(registry.heartbeat(token,self.path.endswith('/disconnect')))
                return self.reply(registry.rpc.poll(token,data.get('wait_seconds',20)))
            except (InventoryError, RemoteLogError) as exc:
                self.reply({'error':str(exc)},exc.status)
            except PermissionError as exc:
                registry.protocol_error(self.path,exc);self.reply({'error':str(exc)},401)
            except (ValueError,TypeError,RecursionError,UnicodeError) as exc:
                if self.path in (AGENT_PRESENCE,REMOTE_NODE_LOGS):
                    return self.reply({'error':'Invalid client presence or diagnostics request.'},400)
                registry.protocol_error(self.path,exc);self.reply({'error':str(exc)},400)
            except Exception as exc:
                if self.path in (AGENT_PRESENCE,REMOTE_NODE_LOGS):
                    return self.reply({'error':'Client presence or diagnostics is unavailable.'},503)
                registry.protocol_error(self.path,exc);self.reply({'error':'Wallaby Dashboard Agent request failed. See Administration → Logs.'},500)
    class Server(ThreadingHTTPServer):daemon_threads=True;allow_reuse_address=True
    class IPv6Server(Server):
        address_family=socket.AF_INET6
        def server_bind(self):self.socket.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,1);super().server_bind()
    listeners=[]
    try:
        if ipv6:
            try:listeners.append(IPv6Server(('::1',port),Handler))
            except OSError:
                if not ipv4:raise
        if ipv4:listeners.append(Server(('127.0.0.1',listeners[0].server_port if listeners else port),Handler))
        if not listeners:raise OSError('No agent listeners requested.')
    except BaseException:
        for listener in listeners:listener.server_close()
        raise
    class Group:
        server_port=listeners[0].server_port
        has_ipv6=any(s.address_family==socket.AF_INET6 for s in listeners)
        def __init__(self):self.threads=[]
        def start(self):
            for listener in listeners:
                t=threading.Thread(target=listener.serve_forever,daemon=True);t.start();self.threads.append(t)
        def close(self):
            for listener,t in zip(listeners,self.threads):listener.shutdown();t.join(3)
            for listener in listeners:listener.server_close()
            registry.reset()
    return Group()
