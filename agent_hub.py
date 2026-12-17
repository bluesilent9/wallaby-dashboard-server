"""Durable public Agent exchange. Incoming proposals never authorise wallet operations.

The current Agent exchange carries public records and unsigned vault proposals.
Signing, peer transfers and automatic broadcast use explicit current capabilities.
"""
import base64,copy,hashlib,ipaddress,json,os,re,secrets,threading,time,uuid
from pathlib import Path
from contextlib import contextmanager
from storage import storage_lock,data_directory
from vault_records import public_vault
from descriptor_store import clean_wallet,DescriptorStore
from node_wallets import NodeWalletLoader
from wallet_visibility import history_staging
from preferences import FamilyStore,resource_id
from agent_rpc import PRIVATE

from builder_workspace import serialised,BuilderWorkspace

CAPS={'wallet_sync_offers_v1','wallet_policy_refresh_relay_v1','wallet_relay_v1','wallet_mobile_verification_v1','wallet_policy_refresh_cancel_v1','wallet_policy_refresh_batch_v1','wallet_archive_cancel_v1','wallet_rename_v1','archive_inventory_v1','wallet_archive_queue_v1','wallet_policy_refresh_v1','builder_cancellation_v1','node_identity','partial_signing','desktop_preparation_sign_v1','desktop_workflow_sign_v2','desktop_terminal_decline_v1','desktop_workflow_withdraw_v1','desktop_workflow_send_v2','desktop_workflow_auto_send_v1','broadcast','automatic_broadcast_v1','wallet_transfer','wallet_retirement_v3','wallet_retirement_cancel_v1'}
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()).hexdigest()
def canonical(value):
    raw=json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
    if PRIVATE.search(raw):raise ValueError('Private key material is forbidden in the Wallaby Dashboard exchange.')
    return raw

def equivalent(a,b):
    return bool({NodeWalletLoader.descriptor_key(r['desc']) for r in a['descriptors']} & {NodeWalletLoader.descriptor_key(r['desc']) for r in b['descriptors']})

def ipv6(value):
    if not isinstance(value,str) or '%' in value:raise ValueError('A routable IPv6 address is required.')
    address=ipaddress.IPv6Address(value)
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified or address.ipv4_mapped:raise ValueError('A peer IPv6 address cannot be a loopback, link-local or mapped address.')
    return str(address)

class AgentHub:
    def __init__(self,registry):
        self.registry=registry;self.config=registry.config;self.path=data_directory(self.config)/'agent-hub.json';self.lock=threading.RLock();self.leases={};self.caps={};self.inventories={};self.inventory_display={};self.inventory_times={};self.inventory_busy=set();self.retired=set();self.foreground_until={}
        from wallet_transfers import Transfers
        self.transfers=Transfers(self)
        from wallet_builder import WalletBuilder
        self.wallet_builder=WalletBuilder(self)
        from sync_permissions import Permissions
        self.permissions=Permissions(self)
        from disc_signers import DiscSigners
        self.disc_signers=DiscSigners(self)
        from secure_relay import SecureRelay
        self.relay=SecureRelay(self.config,self)
    def reset_live(self):
        self.relay.reset()
        self.disc_signers.close()
        from disc_signers import DiscSigners
        self.disc_signers=DiscSigners(self)
        with self.lock:
            self.mobile_verification_records={};self.mobile_verification_challenges={}
            self.retirement_readbacks={};self.leases.clear();self.retired.clear();self.caps.clear();self.inventories.clear();self.inventory_display.clear();self.inventory_times.clear()
            from wallet_transfers import Transfers
            self.transfers=Transfers(self)
            from wallet_builder import WalletBuilder
            self.wallet_builder=WalletBuilder(self)
            from sync_permissions import Permissions
            self.permissions=Permissions(self)
    def prioritise(self,nodes,seconds=90):
        until=time.monotonic()+seconds
        for node in nodes:self.foreground_until[node]=until
    def foreground_active(self,node=None):
        now=time.monotonic()
        if node is not None:return self.foreground_until.get(node,0)>now
        return any(until>now for until in self.foreground_until.values())
    def read(self):
        return json.loads(self.path.read_text()) if self.path.exists() else {'version':1,'vaults':{},'nodes':{},'requests':{},'exports':{},'receipts':{}}
    @contextmanager
    def edit(self):
        with storage_lock(self.config),self.lock:
            state=self.read();yield state
            raw=canonical(state)
            if self.path.exists() and self.path.read_text()==raw:return
            if len(raw.encode())>64*1024*1024:raise ValueError('Agent exchange storage is full.')
            if state.get('desktop_workflows_v2'):
                # The Desktop approval ledger and its transport requests must
                # become durable together before issuing an acknowledgement.
                from password_auth import durable_json
                durable_json(self.path,state,sort_keys=True)
                return
            self.path.parent.mkdir(parents=True,exist_ok=True);temp=self.path.with_suffix('.tmp');temp.write_text(raw,encoding='utf-8');temp.chmod(0o600)
            with temp.open('rb') as f:os.fsync(f.fileno())
            os.replace(temp,self.path)
    def node_summary(self,node):
        with self.lock:
            state=self.read();entry=state['nodes'].get(node,{});transfers=self.transfers.summaries(state,node)
            return {'sync_permissions':self.permissions.summary(node),'ipv6':entry.get('ipv6'),'capabilities':sorted(self.caps.get(node,set())), 'inventory_ready':bool(self.inventories.get(node,{}).get('complete')),'inventory_error':self.inventories.get(node,{}).get('error'),'synchronisation':{'state':'agent_managed','text':'Wallet discovery, source selection, deny lists and receiving approval are managed directly on the Agents.'},'transfers':transfers,'version':next((c.get('agent_version') for c in self.registry.connections.values() if c['node_id']==node),None)}
    def rpc(self,node,method,params=None,wallet=None):
        from wallet_transfers import SynchronisationBusy
        if self.transfers.is_busy(node):raise SynchronisationBusy('Wallet synchronisation is active; node reads resume after both Agents finish.')
        try:row=self.registry.rpc.call(node,method,params or [],wallet,timeout_seconds=30,consume=True,priority=0 if self.foreground_active(node) else 50)
        except ValueError:
            if self.transfers.is_busy(node):raise SynchronisationBusy('Wallet synchronisation is active; node reads resume afterwards.') from None
            raise
        if (row.get('error') or {}).get('code')=='synchronisation_busy':raise SynchronisationBusy('Agent wallet synchronisation is temporarily busy.')
        if row['state']!='succeeded':raise ValueError(str((row.get('error') or {}).get('message',row['state'])))
        return row['result']
    def refresh_inventory(self,node,token,*,requested=False):
        if self.transfers.is_busy(node):return
        if requested:self.prioritise([node])
        if not requested and self.foreground_active(node):
            rows=self.wallet_builder.read()['sessions'].values()
            if not any((r['state']=='policy' and node in r.get('inventories',{})) or (r['state']=='ready' and node in r['routes'].values() and node not in r.get('completion_confirmed',{})) for r in rows):return
        with self.lock:
            if node in self.inventory_busy or not requested and time.monotonic()-self.inventory_times.get(node,0)<60:return
            self.inventory_busy.add(node);self.inventory_times[node]=time.monotonic()
        try:
            names=self.rpc(node,'listwallets');directory=self.rpc(node,'listwalletdir');wallets=[];archive_wallets=[];extinct_summaries={}
            if not isinstance(names,list) or not all(isinstance(n,str) for n in names) or len(names)>256:raise ValueError('Invalid node wallet list.')
            entries=directory.get('wallets') if isinstance(directory,dict) else None
            if not isinstance(entries,list) or len(entries)>4096 or any(not isinstance(w,dict) or not isinstance(w.get('name'),str) or len(w['name'])>256 for w in entries):raise ValueError('Invalid node wallet directory.')
            unloaded=sorted({w['name'] for w in entries if w['name'] not in names and not history_staging(w['name'])})
            for name in names:
                if history_staging(name):continue
                info=self.rpc(node,'getwalletinfo',wallet=name);raw=self.rpc(node,'listdescriptors',[False],name)
                if not isinstance(info.get('walletname'),str) or raw.get('wallet_name')!=info['walletname']:raise ValueError('Node wallet identity changed during discovery.')
                historical=bool(info.get('wallaby_extinct') is True or raw.get('descriptors') and all(r.get('desc','').startswith('addr(') for r in raw['descriptors']))
                if historical:
                    if info.get('private_keys_enabled') is not False:raise ValueError('Historical archive must have private keys disabled.')
                    archive_wallets.append(name)
                    if not raw.get('descriptors'):continue
                checked=clean_wallet(raw)
                item={'name':name,'signing_only':info['walletname']!=name,'id':checked['id'],'raw':checked['raw'],'private_keys_enabled':info.get('private_keys_enabled') is True,'scanning':bool(info.get('scanning'))}
                if info.get('wallaby_storage') in ('node','disc'):item['wallaby_storage']=info['wallaby_storage']
                managed=info.get('wallaby_managed')
                if isinstance(managed,dict):
                    item['managed']={k:managed[k] for k in ('setup_id','policy_hash','kind','role_id') if isinstance(managed.get(k),str)}
                if info.get('wallaby_storage')=='disc' and re.fullmatch('[0-9a-f]{64}',str(info.get('wallaby_archive_id'))):item['archive_id']=info['wallaby_archive_id']
                from labelled_wallets import expand
                replica={'wallet':checked,'private_keys_enabled':item['private_keys_enabled'],'history':{'transactions':[]}}
                for child in expand(replica,lambda address:self.rpc(node,'getaddressinfo',[address],name)):
                    w=child['wallet'];wallets.append(dict(item,id=w['id'],raw=w['raw'],extinct=bool(w.get('extinct')),address_labels=w.get('address_labels',{})))
            with self.lock:
                if token not in self.registry.connections:return
                self.inventories[node]={'wallets':wallets,'archive_wallets':archive_wallets,'wallet_directory':sorted({w['name'] for w in entries}),'extinct_summaries':extinct_summaries,'history_checked_at':time.monotonic(),'complete':not unloaded,'loaded_complete':True,'unloaded_wallets':unloaded,'scanned_utc':self.utc(),
                    **({'error':'Loaded wallets are available. '+str(len(unloaded))+' unloaded wallet folders prevent proving ordinary-wallet absence; Extinct ownership can be checked locally during receiving.'} if unloaded else {})}
            self.inventory_display[node]={'token':token,'inventory':copy.deepcopy(self.inventories[node])}
            signature=(tuple(names),tuple(unloaded))
            logged=getattr(self,'inventory_diagnostics',{})
            if logged.get(node)!=signature:
                self.registry.diagnostic_log.append('Wallet inventory','Loaded wallets collected · node='+node[:12]+' · loaded='+str(len(names))+' · unloaded='+str(len(unloaded))+(' · ordinary missing-wallet checks deferred; Extinct ownership stays local' if unloaded else ''))
                logged[node]=signature;self.inventory_diagnostics=logged
            self.wallet_builder.confirm_installed(node,token,[w for w in wallets if not w.get('signing_only')])
            with self.edit() as saved:
                if token not in self.registry.connections:return
                holder=saved['nodes'].setdefault(node,{})
                known=holder.setdefault('known_wallets',{})
                archives=holder.setdefault('known_archives',{})
                for w in wallets:
                    if w.get('archive_id') and w.get('private_keys_enabled'):
                        archives[digest({'archive':w['archive_id'],'policy':sorted(NodeWalletLoader.descriptor_key(r['desc']) for r in w['raw']['descriptors'])})]={'raw':w['raw'],'name':w['name'],'archive_id':w['archive_id']}
                    if not w.get('signing_only') and not w.get('extinct'):known[digest(sorted(NodeWalletLoader.descriptor_key(r['desc']) for r in w['raw']['descriptors']))]={'raw':w['raw'],'name':w['name'],'private_keys_enabled':w['private_keys_enabled']}
            from retirement_presence import reconcile
            reconcile(self,node,token)
            from wallet_retirement import advance
            advance(self)
            __import__('wallet_lifecycle').advance_restore(self)
        except __import__('wallet_transfers').SynchronisationBusy:
            with self.lock:self.inventory_times[node]=0
        except (ValueError,OSError,KeyError,TypeError) as exc:
            with self.lock:self.inventories[node]={'wallets':[],'complete':False,'error':str(exc)}
        finally:
            with self.lock:self.inventory_busy.discard(node)
    def connection(self,token):
        with self.registry.lock:
            c=self.registry.rpc._connection(token)
            if not self.registry.rpc._unique(c):raise PermissionError('Resolve the node identity conflict first.')
            return dict(c)
    def lease(self,session,node,draft):
        if not session.user() or not session.access()['templates_ready']:raise ValueError('Complete Ownership before receiving a vault transaction.')
        if not isinstance(draft,str) or not re.fullmatch('[a-zA-Z0-9-]{1,80}',draft):raise ValueError('Invalid open diagram identity.')
        candidates=self.registry.snapshot()['nodes'];n=next((n for n in candidates if n['id']==node and n['rpc_ready'] and n.get('blockchain',{}).get('state')=='ready'),None)
        if not n:raise ValueError('Select a connected, synchronised node for this diagram.')
        key=session.session_dir.name+':'+node
        with self.lock:
            if (key,draft) in self.retired:raise ValueError('This diagram was closed. Open a new diagram.')
            rows=[dict(v,id=k) for k,v in self.read()['exports'].items() if v['user_id']==session.user_id and v['draft_id']==draft and v['node_id']==node]
            self.leases[key]={'node_id':node,'user_id':session.user_id,'draft_id':draft,'expires':time.monotonic()+20,'consumed':bool(rows)}
        return {'exports':rows}
    def clear_lease(self,session):
        prefix=session.session_dir.name
        if not any(k==prefix or k.startswith(prefix+':') for k in list(self.leases)):return
        with self.lock:
            for key in [k for k in self.leases if k==prefix or k.startswith(prefix+':')]:
                prior=self.leases.pop(key);self.retired.add((key,prior['draft_id']))
    def lease_all(self,session,draft):
        result=[]
        for node in self.registry.snapshot()['nodes']:
            if node.get('rpc_ready') and node.get('blockchain',{}).get('state')=='ready':
                result.extend(self.lease(session,node['id'],draft)['exports'])
        return {'exports':result}
    def pair_transfers(self,state):
        # Wallet discovery and transfer scope belong to directly paired Agents.
        return None
    @staticmethod
    def utc():
        from datetime import datetime,timezone
        return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    @serialised
    def exchange(self,token,data,agent_version=None):
        started=time.monotonic()
        if not isinstance(data,dict) or not {'version','outbox','known_vaults'}<=set(data) or set(data)-{'version','outbox','known_vaults','capabilities','node_info'} or type(data['version']) is not int or data['version']!=1:raise ValueError('Unsupported Agent exchange schema.')
        c=self.connection(token);node=c['node_id'];items=data['outbox'];known=data['known_vaults']
        if agent_version is not None:
            if not isinstance(agent_version,str) or not re.fullmatch(r'[0-9A-Za-z.+~_-]{1,64}',agent_version):raise ValueError('Invalid Agent version header.')
            with self.registry.lock:self.registry.connections[token]['agent_version']=agent_version
        if not self.transfers.current_agent(node):raise ValueError('Update Wallaby Agent to V2 Development Build 56 or later.')
        BuilderWorkspace(self.config).reconcile(self)
        if not isinstance(items,list) or len(items)>8 or not isinstance(known,list) or len(known)>128 or any(not isinstance(k,str) or not re.fullmatch('[0-9a-f]{64}',k) for k in known):raise ValueError('Invalid Agent exchange bounds.')
        caps=data.get('capabilities',[])
        if not isinstance(caps,list) or len(caps)>32 or any(not isinstance(k,str) or not re.fullmatch('[a-z0-9_]{1,64}',k) for k in caps):raise ValueError('Invalid Agent capability list.')
        unsupported=sorted(set(caps)-CAPS)
        if unsupported:
            self.registry.diagnostic_log.append('Agent protocol','Unsupported capabilities: '+', '.join(unsupported)+'; Wallaby Dashboard '+__import__('version').LABEL+'; Agent '+str(c.get('agent_version','unknown'))+'.')
            raise ValueError('Unsupported Agent capabilities.')
        from desktop_workflow_index import (WITHDRAW_CAP, WITHDRAW_RECEIPT, acknowledge_withdrawal,
                                            withdrawn, withdrawal_proposals)
        from desktop_workflow_v2 import TERMINAL_DECLINE
        terminal_identity=self.registry.clients.node_connection(token,node) if TERMINAL_DECLINE in caps else None
        terminal_device=terminal_identity['id'] if terminal_identity else None
        canonical(data)
        verified=[]
        for item in items:
            if not isinstance(item,dict) or set(item)!={'id','kind','payload'} or item['id']!=digest({'kind':item['kind'],'payload':item['payload']}):raise ValueError('Agent item content hash does not match.')
            kind=item['kind'];p=item['payload']
            if kind=='vault_public':
                public_vault(p)
                if p['chain']!='main':raise ValueError('Wallaby Dashboard vault monitoring requires mainnet.')
            elif kind=='transaction_builder_psbt':
                if not isinstance(p,dict) or set(p)!={'version','chain','psbt','transaction_hash','vault','review','stage','immutable'} or type(p['version']) is not int or p['version']!=1 or p['chain']!='main' or p['stage']!=2 or p['immutable'] is not True:raise ValueError('Invalid immutable Vault Builder export.')
                public_vault(p['vault'])
            elif kind!=WITHDRAW_RECEIPT and kind not in ('wallet_mobile_verification_record','partial_sign_result','broadcast_result','node_identity','sign_result','wallet_transfer_result','wallet_transfer_preview','wallet_retirement_result','wallet_setup_identity','wallet_setup_contribution','wallet_setup_ack','wallet_setup_inventory','wallet_sync_preferences','builder_cancel_receipt','archive_queue_result','archive_inventory','wallet_rename_result','wallet_policy_refresh_result','wallet_policy_refresh_receipt','wallet_policy_refresh_cancel_result'):raise ValueError('Unsupported Agent outbox kind.')
            verified.append(item)
        # Validate expensive PSBTs before taking the durable-store lock.
        exported={}
        for item in verified:
            if item['kind']=='transaction_builder_psbt':
                leases=[v for v in self.leases.values() if v['node_id']==node and v['expires']>time.monotonic() and not v.get('consumed')]
                if len(leases)==1 and not exported:
                    from agent_transactions import validate_export
                    exported[item['id']]=(dict(leases[0]),validate_export(self,item['payload'],leases[0]))
        previous=self.read()
        for item in verified:
            if item['kind']=='broadcast_result' and not withdrawn(previous,node,item['payload']):
                from agent_transactions import verify_broadcast_result
                try:
                    verify_broadcast_result(self,node,item['payload'])
                except (ValueError,KeyError,TypeError,OSError):
                    self.workflow_delivery_event(previous,node,'broadcast_result_rejected',
                                                 item['payload'],reason='node_verification',started=started)
                    raise
        previews={};obsolete_previews=set()
        for item in verified:
            if item['kind']=='wallet_transfer_preview' and node+':'+item['id'] not in previous['receipts']:
                payload=item['payload']
                if not isinstance(payload,dict) or set(payload)!={'request_hash','preview','public_key','signature'}:raise ValueError('Invalid preview outbox fields.')
                from wallet_preview import verify,validate
                validate({k:payload[k] for k in ('preview','public_key','signature')},fresh=False)
                obsolete=self.transfers.obsolete_preview(previous,node,payload)
                previews[item['id']]=verify(self.config,{k:payload[k] for k in ('preview','public_key','signature')},fresh=False)
                if obsolete:obsolete_previews.add(item['id'])
        self.permissions.proposals(node,token)
        deferred_permissions=set()
        # Authenticate current connection identities before processing results
        # that may appear earlier in the same durable Agent outbox.
        for item in verified:
            if item['kind']=='wallet_setup_identity':self.permissions.identity_reply(node,item['payload'])
        for item in verified:
            if node+':'+item['id'] in previous['receipts']:continue
            if item['kind']=='wallet_mobile_verification_record':
                if 'wallet_mobile_verification_v1' not in caps:raise ValueError('Agent did not advertise mobile verification.')
                __import__('mobile_agent_records').accept(self,node,item['payload'])
            elif item['kind']=='wallet_rename_result':
                __import__('wallet_renames').RenameQueue(self).accept(node,item['payload'])
            elif item['kind']=='archive_queue_result':
                __import__('archive_queue').ArchiveQueue(self).accept(node,item['payload'])
            elif item['kind']=='archive_inventory':
                __import__('archive_queue').ArchiveQueue(self).followup(node,item['payload'])
            elif item['kind']=='wallet_policy_refresh_cancel_result':
                __import__('wallet_policy_updates').accept_cancel(self,node,item['payload'])
            elif item['kind']=='wallet_policy_refresh_receipt':
                __import__('wallet_policy_updates').accept_receipt(self,node,item['payload'])
            elif item['kind']=='wallet_policy_refresh_result':
                __import__('wallet_policy_updates').accept(self,node,item['payload'])
            elif item['kind']=='builder_cancel_receipt':BuilderWorkspace(self.config).receipt(node,item['payload'])
            elif item['kind']=='wallet_sync_preferences':
                if self.permissions.accept(node,item['payload'],item['id']) is None:deferred_permissions.add(item['id'])
            elif item['kind']=='wallet_setup_identity' and self.permissions.identity_reply(node,item['payload']):pass
            elif item['kind'].startswith('wallet_setup_'):self.wallet_builder.accept(node,item['kind'],item['payload'])
        from wallet_retirement import delivery_checks
        retirement_ready=delivery_checks(self,node)
        setup_proposals=self.permissions.proposals(node,token)+self.wallet_builder.proposals(node,token)
        accepted=[]
        desktop_candidates={}
        with self.edit() as state:
            if token not in self.registry.connections:raise PermissionError('Agent reconnected during exchange validation. Retry on the new connection.')
            self.caps[node]=set(caps)
            entry=state['nodes'].setdefault(node,{})
            if 'node_info' in data:
                info=data['node_info']
                if not isinstance(info,dict) or set(info)!={'ipv6'}:raise ValueError('Invalid Agent peer identity.')
                entry['ipv6']=ipv6(info['ipv6'])
            entry['known_vaults']=known
            if time.monotonic()-getattr(self,'exchange_stamps',{}).get(node,0)>=60:
                entry['last_exchange_utc']=self.utc();self.exchange_stamps=getattr(self,'exchange_stamps',{});self.exchange_stamps[node]=time.monotonic()
            for item in verified:
                p=item['payload'];kind=item['kind'];receipt=node+':'+item['id']
                if item['id'] in deferred_permissions:continue
                if kind=='transaction_builder_psbt':
                    if item['id'] not in exported:
                        if any(v.get('outbox_id')==item['id'] and v['node_id']==node for v in state['exports'].values()):accepted.append(item['id'])
                        continue
                    lease,plan=exported[item['id']]
                    live=[v for v in self.leases.values() if v['node_id']==node and v['expires']>time.monotonic() and not v.get('consumed')]
                    if len(live)!=1 or any(live[0][k]!=lease[k] for k in ('node_id','user_id','draft_id')):
                        if any(v.get('outbox_id')==item['id'] and v['node_id']==node for v in state['exports'].values()):accepted.append(item['id'])
                        continue
                    ident=digest({'item':item['id'],'node':node,'user':lease['user_id'],'draft':lease['draft_id']})
                    for v in self.leases.values():
                        if v['node_id']==node and v['user_id']==lease['user_id'] and v['draft_id']==lease['draft_id']:v['consumed']=True
                    state['exports'].setdefault(ident,dict(plan,outbox_id=item['id'],node_id=node,user_id=lease['user_id'],draft_id=lease['draft_id'],received_utc=self.utc()))
                elif kind==WITHDRAW_RECEIPT:
                    if WITHDRAW_CAP not in caps:raise ValueError('Agent did not advertise workflow withdrawal.')
                    acknowledge_withdrawal(state,node,p)
                    accepted.append(item['id']);continue
                elif kind in ('partial_sign_result','broadcast_result') and withdrawn(state,node,p):
                    # Drain this obsolete message without accepting a signature or broadcast receipt.
                    accepted.append(item['id']);continue
                elif receipt in state['receipts']:accepted.append(item['id']);continue
                elif kind.startswith('wallet_setup_') or kind in ('wallet_mobile_verification_record','wallet_sync_preferences','builder_cancel_receipt','archive_queue_result','archive_inventory','wallet_rename_result','wallet_policy_refresh_result','wallet_policy_refresh_receipt','wallet_policy_refresh_cancel_result'):pass
                elif kind=='vault_public':
                    ident=digest(p);row=state['vaults'].setdefault(ident,{'public':p,'sources':[]})
                    if node not in row['sources']:row['sources'].append(node)
                elif kind=='node_identity':
                    if not isinstance(p,dict) or set(p)!={'ipv6'}:raise ValueError('Invalid node identity result.')
                    entry['ipv6']=ipv6(p['ipv6'])
                elif kind in ('partial_sign_result','broadcast_result'):
                    try:
                        if isinstance(p,dict) and 'terminal_unattempted' in p:
                            self.accept_result(state,node,kind,p,terminal_device=terminal_device)
                        else:
                            self.accept_result(state,node,kind,p)
                    except (ValueError,KeyError,TypeError):
                        label='sign_result_rejected' if kind=='partial_sign_result' else 'broadcast_result_rejected'
                        if self.workflow_delivery_event(state,node,label,p,reason='result_validation',started=started):
                            raise
                        failures=getattr(self,'_transaction_rejection_times',{});key=(node,kind);now=time.monotonic()
                        if now-failures.get(key,-60)>=60:
                            self.registry.diagnostic_log.append('Transaction delivery','Result rejected · node='+node[:12]+' · kind='+kind+' · reason=transaction_result_validation_failed; no acknowledgement issued')
                            failures[key]=now;self._transaction_rejection_times=failures
                        raise
                elif kind=='wallet_retirement_result':
                    from wallet_retirement import result
                    result(state,node,p)
                    if p.get('status')=='complete':self.transfers.refresh_nodes.add(node)
                elif kind=='wallet_transfer_result':self.transfers.accept_result(state,node,p)
                elif kind=='wallet_transfer_preview':
                    if item['id'] not in obsolete_previews:
                        notice=self.transfers.accept_preview(state,node,p,previews[item['id']])
                        if notice:self.registry.diagnostic_log.append('Wallet sync',notice+' · node='+node[:12]+' · request='+p['request_hash'][:12])
                    else:self.registry.diagnostic_log.append('Agent protocol','Obsolete historical-wallet preview acknowledged; transfer outcomes were retained.')
                # Legacy sign_result means already broadcast; never interpret it as a partial signature.
                elif kind=='sign_result':raise ValueError('Legacy signing broadcasts immediately and cannot complete this partial-signing workflow.')
                if kind!='wallet_sync_preferences':state['receipts'][receipt]=self.utc()
                accepted.append(item['id'])
            self.transfers.schedule_queues(state)
            from wallet_sync_hints import proposal as hint_proposal
            hints=hint_proposal(self,state,node)
            proposals=[]
            if not self.transfers.is_busy(node):
                if not entry.get('ipv6') and 'node_identity' in caps:proposals.append({'kind':'node_identity'})
                for ident,row in sorted(state['vaults'].items()):
                    related={NodeWalletLoader.descriptor_key(row['public']['descriptor']),NodeWalletLoader.descriptor_key(row['public']['source']['descriptor'])}
                    parents=[w['raw'] for inv in self.inventories.values() for w in inv.get('wallets',[]) if related & {NodeWalletLoader.descriptor_key(r['desc']) for r in w['raw']['descriptors']}]
                    if not parents:parents=[{'wallet_name':'Public vault policy','descriptors':[{'desc':row['public']['descriptor']}]}]
                    if any(self.permissions.permits(node,raw) is not True for raw in parents):continue
                    has=any(any(NodeWalletLoader.descriptor_key(r['desc'])==NodeWalletLoader.descriptor_key(row['public']['descriptor']) for r in w['raw']['descriptors']) for w in self.inventories.get(node,{}).get('wallets',[]))
                    if ident not in known and node not in row['sources'] and not has:proposals.append({'kind':'vault_sync','vault':row['public']})
                for key,row in sorted(state['requests'].items()):
                    if row.get('node_deleted') or row['node_id']!=node or row['state']!='pending' or row['kind']=='wallet_transfer':continue
                    if row['kind']=='wallet_retire' and row['proposal'].get('version')==3 and 'wallet_retirement_v3' in caps:
                        if row.get('cancel_requested') or row.get('preservation_withdrawn'):
                            if 'wallet_retirement_cancel_v1' in caps:proposals.append({'kind':'wallet_retire_cancel','version':1,'request_hash':key})
                            continue
                        from wallet_retirement import deliverable
                        if not deliverable(state,key) or row['proposal']['phase']=='delete' and key not in retirement_ready:continue
                        row['delivered']=True;proposals.append(row['proposal']);continue
                    if row.get('desktop_workflow_v2'):
                        from desktop_workflow_v2 import deliverable
                        if deliverable(self,state,row,caps):
                            desktop_candidates[id(row['proposal'])]=key
                            proposals.append(row['proposal'])
                        continue
                    if row.get('desktop_preparation'):
                        if 'desktop_preparation_sign_v1' not in caps:continue
                        prepared=state.get('desktop_preparations',{}).get(row['desktop_preparation'])
                        if not prepared or prepared.get('cancelled'):
                            continue
                        if not row.get('delivered') and time.time()>=prepared['expires']:
                            row['state']='error'
                            continue
                    if row['kind']=='sign_psbt_partial' and 'partial_signing' in caps or row['kind']=='broadcast_transaction' and 'automatic_broadcast_v1' in caps:
                        row['delivered']=True;proposals.append(row['proposal'])
        # Only report acceptance after the durable hub edit completed. Duplicate
        # retries are acknowledged silently; no signature or payload is logged.
        for item in verified:
            if item['kind'] not in ('partial_sign_result','broadcast_result') or item['id'] not in accepted or node+':'+item['id'] in previous['receipts']:continue
            payload=item['payload'];committed=self.read();request=committed['requests'].get(payload['request_hash'],{})
            if withdrawn(committed,node,payload):continue
            outcome={'complete':'verified','denied':'agent_denied','error':'agent_error'}.get(request.get('state'),'drained')
            label='sign_result_accepted' if item['kind']=='partial_sign_result' else 'broadcast_result_accepted'
            if not self.workflow_delivery_event(committed,node,label,payload,reason=outcome,started=started):
                if outcome=='drained':outcome='drained_after_cancellation'
                self.registry.diagnostic_log.append('Transaction delivery','Result accepted · node='+node[:12]+' · kind='+item['kind']+' · request='+payload['request_hash'][:12]+' · outcome='+outcome+' · receipt stored; acknowledgement prepared')
            if item['kind']=='broadcast_result' and outcome=='verified':getattr(self.registry,'history_changed',lambda:None)()
        # Read-only inventory refresh is outside the durable lock and waits for
        # both sides to finish. Presence, outbox and results continue throughout.
        for changed in list(self.transfers.refresh_nodes):
            if self.transfers.is_busy(changed):continue
            self.transfers.refresh_nodes.discard(changed);self.inventory_times[changed]=0
            connection=next((c for c in list(self.registry.connections.values()) if c['node_id']==changed),None)
            if connection:threading.Thread(target=self.refresh_inventory,args=(changed,connection['token']),daemon=True).start()
        cancellations=BuilderWorkspace(self.config).proposals(node) if 'builder_cancellation_v1' in caps else []
        archive=[__import__('archive_queue').ArchiveQueue(self).proposal(node)] if 'wallet_archive_queue_v1' in caps else []
        renames=[__import__('wallet_renames').RenameQueue(self).proposal(node)] if 'wallet_rename_v1' in caps else []
        updates=__import__('wallet_policy_updates').proposals(self,node) if 'wallet_policy_refresh_v1' in caps else []
        mobile=__import__('mobile_agent_records').proposals(self,node,caps)
        withdrawals=withdrawal_proposals(self.read(),node) if WITHDRAW_CAP in caps else []
        selected=(withdrawals+cancellations+setup_proposals+renames+archive+updates+proposals+mobile)[:16-len(hints)]+hints
        if desktop_candidates:
            from desktop_workflow_v2 import (ORDINARY_FINAL_HASH, automatic_broadcast_ready,
                                             automatic_broadcast_request, deliverable)
            first_handoffs=[]
            with self.edit() as state:
                if token not in self.registry.connections:
                    raise PermissionError('Agent reconnected during exchange validation. Retry on the new connection.')
                response=[]
                for proposal in selected:
                    approval=desktop_candidates.get(id(proposal))
                    if approval is not None:
                        row=state['requests'].get(approval)
                        if (digest(proposal)!=approval or not row or row.get('node_deleted') or row['node_id']!=node
                                or row['state']!='pending' or not deliverable(self,state,row,caps)):
                            continue
                        if automatic_broadcast_request(row) and not automatic_broadcast_ready(
                                self.registry.health.status(c),c['rpc_methods'],ordinary=ORDINARY_FINAL_HASH in row):
                            continue
                        # Persist handoff only for proposals in this reply.
                        # Cancellation and this write use the same ledger lock.
                        if row.get('terminal_decline_device') and row['terminal_decline_device']!=terminal_device:
                            continue
                        if not row.get('delivered'):
                            first_handoffs.append(approval)
                            if row['kind']=='sign_psbt_partial' and terminal_device:
                                row['terminal_decline_device']=terminal_device
                        row['delivered']=True
                    response.append(proposal)
                selected=response
            for approval in first_handoffs:
                self.workflow_delivery_event(state,node,'agent_handoff',{'request_hash':approval},started=started)
        return {'version':1,'accepted':accepted,'proposals':selected}
    def transfer_proposal(self,state,row):
        raise ValueError('Wallet synchronisation is owned by directly paired Agents. Select receiving and approve locally on the Agent.')
    def sync_warnings(self):
        from wallet_retirement import warnings
        return warnings(self)
    def workflow_delivery_event(self, state, node, name, payload, *, reason=None, started=None):
        from workflow_diagnostics import event
        key=payload.get('request_hash') if isinstance(payload,dict) else None
        request=state['requests'].get(key) if isinstance(key,str) else None
        scope=request.get('desktop_workflow_v2') if request and request['node_id']==node else None
        if scope:
            event(self.registry.diagnostic_log,name,workflow=scope.rsplit(':',1)[-1],
                  approval=key,node=node,reason=reason,started=started)
            return True
        return False

    def accept_result(self,state,node,kind,p,*,terminal_device=None):
        row=state['requests'].get(p.get('request_hash')) if isinstance(p,dict) and isinstance(p.get('request_hash'),str) else None
        if row and row.get('desktop_workflow_v2'):
            from desktop_workflow_v2 import accept_result as accept_workflow_result
            return accept_workflow_result(state,node,kind,p,terminal_device=terminal_device)
        if row and row.get('desktop_preparation'):
            if kind!='partial_sign_result':raise ValueError('Unexpected Desktop transaction result.')
            from desktop_preparation import accept_result as accept_desktop_result
            return accept_desktop_result(state,node,p)
        from agent_transactions import accept_result
        return accept_result(self,state,node,kind,p)
