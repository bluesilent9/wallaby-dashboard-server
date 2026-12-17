#!/usr/bin/env python3
"""Loopback Wallaby Dashboard API for installed clients and Agents."""
from balance_store import BalanceStore
from wallet_names import source_suggestions
from ownership import saved_bitaroo_destinations
from ownership_workspace import save_workspace,restore_workspace
from contextlib import contextmanager
from datetime import datetime,timezone
from decimal import Decimal
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path,PurePosixPath
import secrets
import signal
import socket
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit,parse_qs
from reporting import export_html,select_report_year
from report_store import ReportStore,signature as report_signature
from profile_archive import ProfileArchive,ProfileGate
from desktop_template_vault import PATH as TEMPLATE_VAULT_PATH
from desktop_transaction_draft import PATH as TRANSACTION_DRAFT_PATH
from desktop_preparation import PATH as DESKTOP_PREPARATION_PATH
from desktop_workflow_v2 import PATH as DESKTOP_WORKFLOW_PATH
from desktop_salary_vault import MIGRATE as SALARY_MIGRATE_PATH, PATH as SALARY_VAULT_PATH
from desktop_preview_inputs import PATH as DESKTOP_PREVIEW_PATH, PreviewInputs
from nodes import NodeRegistry,create_agent_server,DEFAULT_AGENT_PORT
from client_inventory import PATH as CLIENTS_PATH, PRESENCE as CLIENTS_PRESENCE
from bitaroo_credentials import CREDENTIALS as BITAROO_CREDENTIALS
from bitaroo_api_sync import PATH as BITAROO_SYNC, MAX_BODY as BITAROO_MAX_BODY, LedgerStore, SyncService
from remote_client_logs import PATH as REMOTE_LOG_PATH, POLICY as REMOTE_LOG_POLICY, RemoteLogs
from version import BUILD as SERVER_BUILD, PACKAGE_VERSION
from device_guest import DeviceGuest, ROUTES as GUEST_ROUTES, PATH as GUEST_PATH, PUBLIC_MEMPOOL
from preferences import resource_id,FamilyStore,MISSING_OWNERSHIP,MissingOwnership,resolve_ownership
from address_book import shared_address_book
from fees import FeeService,FeeUnavailable
from diagnostic_log import DiagnosticLog
from version import BRAND, LABEL
from node_bridge import NodeBridge
from node_chain import RegistryRPC,configure as configure_nodes
from descriptor_store import DescriptorStore
from node_wallets import NodeWalletLoader
from wallet_names import display_inventory,display_summary
from bitaroo_inputs import merge_saved_uploads
from family_inputs import account_slot,account_id,folder_slot,declarations
from matching_policy import matching_window, DEFAULT_WINDOW
from descriptor_snapshot import history_ready
from transaction_workflows import WorkflowStore
from builder_workspace import BuilderWorkspace,LOCK as BUILDER_LOCK

ROOT=Path(__file__).resolve().parent
SLOTS={'bitaroo':{'.pdf'},'bitaroo_history':{'.pdf'},'bitaroo_current':{'.pdf'},'exchanges':{'.ods'},
       'quotes':{'.csv'},'cpi':{'.csv'},'tax_context':{'.json'}}
MAX_FILE=256*1024*1024
MISSING_CGT='Complete a CGT run after confirming Ownership to view wallet balances.'

class Session:
    def __init__(self,root,preferences_path=None):
        self.root=Path(root).expanduser().resolve();self.root.mkdir(parents=True,exist_ok=True)
        self.preferences_path=Path(preferences_path).expanduser().resolve() if preferences_path else self.root/'config.cfg'
        FamilyStore(self.preferences_path)
        self.current_page='';self.presence_seen=time.monotonic();self.presence_activity=self.presence_seen;self.presence_connected=False;self.token=secrets.token_urlsafe(32);self.lock=threading.RLock();self.events=[];self.pending=None
        self.status='idle';self.process=None;self.report=None;self.uploads={};self.settings={};self.last_job_error=None
        self.workspace_dirty=False;self.workspace_stamp=None;self.report_generation=None
        self.session_dir=self.root/('session-'+secrets.token_hex(8));self.session_dir.mkdir(mode=0o700)
        self.input_dir=self.session_dir/'inputs';self.input_dir.mkdir(mode=0o700)
        self.diagnostic_log=DiagnosticLog(self.preferences_path.parent/'logs');self.active_operations=0;self.rpc_broker=None;self.node_bridge=None;self.rpc_logged=set();self.node_load_cancel=threading.Event();self.node_registry=None;self.node_load_lock=threading.Lock();self.profile_gate=ProfileGate()
        self.transaction_refresh_context=None;self.transaction_refresh_scanned=False;self.ownership_completed_utc=None;self.descriptor_fingerprint=None;self.bitaroo_as_of_date=None;self.restore_error='';self.sequence=0;self.activity_started=False;self.bitaroo_sync=None;self.closed=False;self.user_id=None;self.mode='cgt';self.job_result=None;self.inventory=[];self.inventory_ready=False;self.address_book=None;self.report=None;self.report_context=None;self.invalidate_transaction_refresh()
    def user(self):
        return FamilyStore(self.preferences_path).user(self.user_id) if self.user_id else None
    def report_signature(self,data,fingerprint):return report_signature(data,fingerprint,self.preferences_path)
    def sync_workspace(self,data):
        if not self.user_id or self.workspace_dirty or self.status in {'running','waiting'}:return
        meta=data.get('ownership_runs',{}).get(self.user_id)
        from statement_records import StatementRecords
        statement_records=StatementRecords(self.preferences_path)
        statement_revision=statement_records.read()['revision']
        stamp=(meta.get('data_id') if meta else None,meta.get('descriptor_fingerprint') if meta else None,statement_revision)
        if stamp==self.workspace_stamp:return
        self.inventory_ready=False;self.report=None;self.report_context=None;self.report_generation=None
        if not meta:
            statement_records.overlay(self.uploads,self.input_dir,data['users']);self.workspace_stamp=stamp;return
        try:
            restored=restore_workspace(self.preferences_path,self.user_id,self.input_dir)
            if restored:
                meta,self.uploads=restored;merge_saved_uploads(self.uploads,self.input_dir)
                self.inventory=meta['inventory'];self.inventory_ready=True;self.address_book=meta.get('address_book');self.settings=meta['settings']
                self.ownership_completed_utc=meta['completed_utc'];self.descriptor_fingerprint=meta.get('descriptor_fingerprint');self.bitaroo_as_of_date=meta.get('bitaroo_as_of_date');self.restore_error=''
                if 'bitaroo' in self.uploads:self.uploads[account_slot(self.user_id)]=self.uploads.pop('bitaroo')
                if not meta.get('family_accounts'):self.inventory_ready=False;self.restore_error='Run family-wide Ownership again to refresh the Bitaroo declarations.'
                statement_records.overlay(self.uploads,self.input_dir,data['users'])
                self.workspace_stamp=stamp
        except ValueError as error:self.restore_error=str(error)
    def access(self,snapshot=None):
        data=snapshot or FamilyStore(self.preferences_path).snapshot()
        ownership_conflict=False
        try:data=__import__('ownership').canonical_snapshot(self.preferences_path,data)
        except MissingOwnership:ownership_conflict=True
        user=next((u for u in data['users'] if u['id']==self.user_id),None)
        self.sync_workspace(data)
        descriptor_store=DescriptorStore(self.preferences_path)
        descriptors=descriptor_store.summary();ledger_ready=history_ready(self.preferences_path,None,fingerprint=descriptors['fingerprint'])
        assignment_required=(ownership_conflict or __import__('ownership').needs_assignment(self.preferences_path,data,descriptors['wallets'],self.inventory)) if user else False
        assignments_ready=False
        saved_inventory=data.get('ownership_runs',{}).get(self.user_id,{}).get('inventory',[])
        if user and (self.inventory or saved_inventory):
            inventory=[];current={resource_id('descriptor',w['id']) for w in descriptors['wallets']}
            from builder_identity import resolve
            for item in list(self.inventory or saved_inventory):
                item=dict(item)
                if item.get('kind')=='descriptor':
                    item['id']=resolve(self.preferences_path,item['id']);item['source']=json.loads(item['id'])[1]
                    if item['id'] not in current:continue
                if not any(r['id']==item['id'] for r in inventory):inventory.append(item)
            known={row['id'] for row in inventory}
            for wallet in descriptors['wallets']:
                rid=resource_id('descriptor',wallet['id'])
                if rid not in known:inventory.append({'id':rid,'kind':'descriptor','source':wallet['id'],'name':wallet['name']})
            try:resolve_ownership(data,inventory);assignments_ready=bool(inventory)
            except MissingOwnership:pass
        context=None
        if user and descriptors['ready'] and ledger_ready and self.descriptor_fingerprint==descriptors['fingerprint'] and self.inventory_ready and self.inventory:
            try:
                resolved=resolve_ownership(data,self.inventory)
                fields=('id','kind','source','name','owner_id','external','smsf','confirmed')
                rows=[{k:resolved[key].get(k) for k in fields} for key in sorted(resolved)]
                context=hashlib.sha256(json.dumps([user['id'],user['name'],rows,saved_bitaroo_destinations(data)],sort_keys=True,ensure_ascii=True).encode()).hexdigest()
            except MissingOwnership:pass
        if context is not None:
            try:declarations(data['users'],self.settings,self.uploads);declarations(data['users'],self.settings,self.uploads,smsf=True)
            except ValueError:context=None
        ready=context is not None
        saved_balance=BalanceStore(self.preferences_path).latest() if user else None
        balance_current=bool(ready and saved_balance and saved_balance.get('signature')==self.report_signature(data,descriptors['fingerprint']))
        from current_balances import needs_verification
        balance_refresh_required=ready and needs_verification(saved_balance,self.report_signature(data,descriptors['fingerprint']),data)
        node_ready=bool(self.node_registry and self.node_registry.ready_for_builders())
        available=ready or bool(saved_balance) or bool(user and not assignment_required and descriptors['wallets'])
        if user and (self.mode!='cgt' or self.status not in {'running','waiting'}):
            generation,saved=ReportStore(self.preferences_path).load(self.user_id,self.report_signature(data,descriptors['fingerprint']),self.report_generation if self.report_context==context and self.report else None,allow_saved=True)
            if isinstance(saved,dict):self.report=saved;self.report_context=context
            elif saved is None:self.report=None;self.report_context=None
            self.report_generation=generation
        report_ready=self.report is not None
        bitaroo_active=bool(user and self.bitaroo_sync and self.bitaroo_sync.activity(self.user_id)['active'])
        return {'login_page':'ownership' if assignment_required else 'balances','ownership_assignment_required':assignment_required,'ownership_available':available,'balances_available':bool(saved_balance),'saved_data':bool(available and (not balance_current or not node_ready)), 'descriptor_history_ready':ledger_ready,'address_revision':__import__('address_destinations').AddressDestinations(self.preferences_path).revision(),'discovery_revision':descriptors['revision'],'node_ready':node_ready,'balances_ready':balance_current,'balance_refresh_required':bool(balance_refresh_required),'descriptors_ready':descriptors['ready'],'bitaroo_as_of_date':self.bitaroo_as_of_date,'ownership_completed_utc':self.ownership_completed_utc,'activity_started':bool(user) and self.activity_started,'process_active':bool(user) and (self.status in {'running','waiting'} or self.active_operations>0 or bitaroo_active or self.rpc_broker is not None and self.rpc_broker.pending(self.session_dir.name+':'+self.user_id)),'ownership_assignments_ready':assignments_ready,'builder_history_refreshing':assignments_ready and not ready,'ownership_ready':ready,'templates_ready':bool(user and not assignment_required and descriptors['wallets']),'report_ready':report_ready,'report_generation':self.report_generation,'ownership_context':context}
    def invalidate_transaction_refresh(self):
        self.transaction_refresh_context=None;self.transaction_refresh_scanned=False
    def confirm_transaction_refresh(self):
        if self.access()['ownership_ready']:
            self.transaction_refresh_context=self.access()['ownership_context']
            
    def family(self):
        data=FamilyStore(self.preferences_path).snapshot()
        if not self.user_id:return {'users':[{k:v for k,v in u.items() if k in ('id','name','colour','gender','date_of_birth')} for u in data['users']],'revision':data['revision'],'user':None,'ownership':[],'descriptors':{'wallets':[]},'builders':{},'password_authentication':True}
        access=self.access(data);user=next((u for u in data['users'] if u['id']==self.user_id),None)
        active=WorkflowStore(self.preferences_path).active(self.user_id) if user else []
        latest=max(active,key=lambda row:row['created_utc'])['id'] if active else None
        balance_report=BalanceStore(self.preferences_path).personal(self.report_signature(data,DescriptorStore(self.preferences_path).summary()['fingerprint']),user,allow_saved=True) if user and access['ownership_available'] else None
        from wallet_views import annotate_signers
        annotate_signers(balance_report,self.node_registry.hub if self.node_registry else None)
        from live_wallet_traits import annotate
        traits=annotate(balance_report,DescriptorStore(self.preferences_path).read(),self.node_registry)
        from live_wallet_traits import disc_flags
        discs=disc_flags(DescriptorStore(self.preferences_path).read(),self.node_registry)
        from archive_queue import ArchiveQueue
        archive=ArchiveQueue(self.node_registry.hub) if self.node_registry else None
        if balance_report and archive:
            for row in balance_report.get('balances',{}).get('wallets',[]):
                resource=resource_id('descriptor',row['descriptor_id']) if row.get('descriptor_id') else ''
                row['archive_sources']=[{k:v for k,v in item.items() if k not in ('public_wallet','related_policies')} for item in archive.options(resource)]
        from balance_evidence import annotate as balance_evidence
        balance_evidence(balance_report,DescriptorStore(self.preferences_path).read(),data,self.preferences_path)
        ready_bitaroo=LedgerStore(self.preferences_path).ready()
        legacy_bitaroo=set(__import__('statement_records').StatementRecords(self.preferences_path).dates())
        ready_bitaroo=ready_bitaroo|legacy_bitaroo
        result={'bitaroo_sync_ready':{u['id']:{'personal':u['id'] in ready_bitaroo,'smsf':u['id']+':smsf' in ready_bitaroo}
                                     for u in data['users']},'known_vaults':self.node_registry.vaults.known() if self.node_registry and user else [],'rename_queue':__import__('wallet_renames').RenameQueue(self.node_registry.hub).snapshot() if self.node_registry and user else {'operations':[]},'archive_queue':archive.snapshot() if archive else {'requests':[]},'wallet_disc_traits':discs,'wallet_traits':traits,'builders':{kind:BuilderWorkspace(self.preferences_path).snapshot(self.user_id,kind,self.node_registry) for kind in ('wallet','transaction','policy')} if user else {},'wallet_restorations':__import__('wallet_lifecycle').restoration_status(self.node_registry.hub,self.user_id) if self.node_registry and user else [],'balance_report':balance_report,'last_job_error':self.last_job_error,'active_transaction':latest,'users':data['users'],'revision':data['revision'],'ownership':[dict(r,name=__import__('wallet_names').dashboard_name(r)) for r in data['ownership']],'user':user,
                'descriptors':dict(display_summary(DescriptorStore(self.preferences_path).summary(),data),ready=access['descriptors_ready']),'inventory':[dict(item,**source_suggestions(item,data['users'])) for item in display_inventory(self.inventory,DescriptorStore(self.preferences_path).read())] if user else [],'inventory_ready':self.inventory_ready if user else False,
                **access,'address_book':__import__('address_destinations').AddressDestinations(self.preferences_path).overlay(shared_address_book(data,self.address_book or data.get('ownership_runs',{}).get(self.user_id,{}).get('address_book'))) if access['ownership_available'] else None,
                'restore_error':self.restore_error,'settings':self.settings if user else {},'loaded_slots':{slot:([p.name for p in sorted(path.rglob('*')) if p.is_file()] if path.is_dir() else [path.name]) for slot,path in self.uploads.items() if not slot.startswith('bitaroo')} if user else {}}
        for row in result['inventory']:
            if row.get('source') in traits:row['watch_only']=traits[row['source']]
            row['disc_only']=discs.get(row.get('source'),False)
        for row in result['descriptors']['wallets']:
            if row['id'] in traits:row['watch_only']=traits[row['id']]
            row['disc_only']=discs.get(row['id'],False)
        return result
    def select_user(self,user_id):
        started=time.monotonic()
        with self.lock:
            if self.status in {'running','waiting'}:raise ValueError('Cancel the active job before switching users.')
            user=FamilyStore(self.preferences_path).user(user_id) if user_id else None
            if user_id and not user:raise ValueError('User no longer exists.')
            if self.node_registry:self.node_registry.hub.clear_lease(self)
            self.cancel();self.last_job_error=None;self.user_id=user_id;self.current_page='';self.presence_seen=time.monotonic();self.presence_activity=self.presence_seen;self.presence_connected=bool(user_id);self.report=None;self.job_result=None;self.events=[];self.pending=None;self.status='idle';self.sequence=0;self.activity_started=False;self.inventory=[];self.inventory_ready=False;self.address_book=None;self.report=None;self.report_context=None;self.invalidate_transaction_refresh()
            self.transaction_refresh_context=None;self.transaction_refresh_scanned=False;self.ownership_completed_utc=None;self.descriptor_fingerprint=None;self.bitaroo_as_of_date=None;self.restore_error='';self.uploads={};self.settings={};shutil.rmtree(self.input_dir,ignore_errors=True);self.input_dir.mkdir(parents=True,exist_ok=True)
            self.workspace_dirty=False;self.workspace_stamp=None;self.report_generation=None
            result=self.family()
            if user_id:self.diagnostic_log.append('Browser','Login completed · elapsed_ms='+str(round((time.monotonic()-started)*1000))+' · saved_data='+str(result['saved_data']).lower())
            return result
    def close(self):
        with self.lock:
            if self.closed:return
            if self.node_registry:self.node_registry.hub.clear_lease(self)
            self.cancel();self.closed=True
            if self.process:
                try:self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=3)
            if self.node_bridge:self.node_bridge.close();self.node_bridge=None
            shutil.rmtree(self.session_dir,ignore_errors=True)
    def emit(self,data):
        with self.lock:
            self.sequence+=1;event=dict(data,sequence=self.sequence);self.events.append(event)
            self.write_log(data)
            if data['type']=='prompt':self.pending=event;self.status='waiting'
            elif data['type']=='error':self.pending=None;self.status='error';self.last_job_error={'mode':self.mode,'message':str(data.get('message','The job stopped.'))}
            elif data['type']=='complete':self.pending=None;self.status='complete'
    def write_log(self,data):
        text=data.get('text') or data.get('message') or data.get('label') or data.get('prompt') or data['type']
        if data.get('context'):text=data['context']+'\n'+text
        user=self.user();self.diagnostic_log.append(user['name'] if user else 'Wallaby Dashboard',text)
    def record_activity(self,message,user_id=None):
        with self.lock:
            if self.closed or user_id is not None and self.user_id!=user_id:return
            self.activity_started=True
            self.emit({'type':'log','text':message})
    def upload(self,slot,name,body):
        if slot not in SLOTS and account_id(slot) is None:raise ValueError('Unknown input type')
        if account_id(slot) and not FamilyStore(self.preferences_path).user(account_id(slot)):raise ValueError('Unknown Bitaroo account user')
        path=PurePosixPath(name)
        if path.is_absolute() or not path.parts or any(p in {'..','.'} for p in path.parts) or '\\' in name or '\x00' in name:raise ValueError('Invalid input filename')
        if path.suffix.lower() not in SLOTS.get(slot,{'.pdf'}):raise ValueError('This file type does not belong in this input')
        if not folder_slot(slot) and len(path.parts)!=1:raise ValueError('Select one input file')
        with self.lock:
            if self.closed:raise ValueError('This browser workspace is closed')
            if self.status in {'running','waiting'}:raise ValueError('Wait for the current calculation before changing inputs')
            dest=self.input_dir/slot/Path(*path.parts);dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(body)
            self.write_log({'type':'log','text':'Reading '+name})
            self.uploads[slot]=self.input_dir/slot if folder_slot(slot) else dest
            self.workspace_dirty=True;self.inventory_ready=False;self.address_book=None;self.report=None;self.report_context=None;self.invalidate_transaction_refresh()
        return {'name':name,'bytes':len(body)}
    def clear_slot(self,slot):
        if slot not in SLOTS and account_id(slot) is None:raise ValueError('Unknown input type')
        if account_id(slot) and not FamilyStore(self.preferences_path).user(account_id(slot)):raise ValueError('Unknown Bitaroo account user')
        with self.lock:
            if self.closed:raise ValueError('This browser workspace is closed')
            if self.status in {'running','waiting'}:raise ValueError('Calculation is still active')
            if slot=='bitaroo' or account_id(slot):
                uid=account_id(slot) or self.user_id
                __import__('statement_records').StatementRecords(self.preferences_path).discard({uid+(':smsf' if slot.startswith('bitaroo_smsf_') else '')})
            shutil.rmtree(self.input_dir/slot,ignore_errors=True);self.uploads.pop(slot,None);self.workspace_dirty=True;self.inventory_ready=False;self.address_book=None;self.report=None;self.report_context=None;self.invalidate_transaction_refresh()
    def worker_nodes(self):
        if self.node_bridge is None:self.node_bridge=NodeBridge(self.node_registry,lambda:self.closed or self.status not in {'running','waiting'},priority=lambda:100 if self.mode in ('inventory','balances','descriptors') else 50)
        return self.node_bridge.settings()
    def start_descriptor_scan(self,preserve_events=False):
        with self.lock:
            if self.status in {'running','waiting'}:raise ValueError('Wait for the active run before scanning descriptors.')
            if self.node_registry:__import__('retired_catalog').prepare(self.preferences_path,self.node_registry.hub)
            ds=DescriptorStore(self.preferences_path)
            if not self.user() or not ds.summary()['ready']:raise ValueError('Wait for automatic node wallet discovery to complete.')
            self.workspace_dirty=True;self.invalidate_transaction_refresh()
            if not preserve_events:self.events=[]
            self.pending=None;self.activity_started=True;self.status='running';self.mode='descriptors';self.job_result=None
            self.report=None;self.report_context=None
            self.result_path=self.session_dir/'report.json';self.result_path.unlink(missing_ok=True)
            config={'mode':'descriptors','user':self.user(),'family_snapshot':FamilyStore(self.preferences_path).snapshot(),'descriptor_catalog':ds.read(),'settings':{},'paths':{},'bitaroo_ledger_revision':bitaroo_state['revision'],'preferences':str(self.preferences_path),'cache':str(self.root/'historical-cache.sqlite3'),'result':str(self.result_path)}
            if mode in ('cgt','balances'):config['input_signature']=self.run_signature
            config['node_rpc']=self.worker_nodes()
            path=self.session_dir/'run.json';path.write_text(json.dumps(config))
            try:
                self.process=subprocess.Popen([sys.executable,str(ROOT/'worker.py'),str(path)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',env=dict(os.environ,PYTHONUNBUFFERED='1',PYTHONDONTWRITEBYTECODE='1'),cwd=self.session_dir)
            except OSError:
                self.status='error';raise
            threading.Thread(target=self.consume,args=(self.process,),daemon=True).start()
    def start(self,settings,mode='cgt'):
        with self.lock:
            if self.closed:raise ValueError('This browser workspace is closed')
            if self.status in {'running','waiting'}:raise ValueError('A calculation is already active')
            self.last_job_error=None
            user=self.user()
            if not user:raise ValueError('Select a family user first.')
            if mode not in ('cgt','inventory','balances'):raise ValueError('Unknown job type.')
            if self.node_registry:__import__('retired_catalog').prepare(self.preferences_path,self.node_registry.hub)
            snapshot=__import__('ownership').canonical_snapshot(self.preferences_path,FamilyStore(self.preferences_path).snapshot())
            access=self.access(snapshot)
            if mode=='balances' and not access['ownership_ready']:raise ValueError(MISSING_OWNERSHIP)
            if mode=='cgt':
                if not access['node_ready']:raise ValueError('Connect a fully synchronised Bitcoin Core node through Wallaby Agent first.')
                if access['ownership_assignment_required']:raise ValueError(MISSING_OWNERSHIP)
            self.run_context=access['ownership_context']
            self.run_refresh=False
            descriptor_store=DescriptorStore(self.preferences_path)
            if not descriptor_store.summary()['ready']:raise ValueError('Wait for automatic public wallet discovery before reviewing ownership.')
            window=matching_window(settings.get('matching_window',DEFAULT_WINDOW))
            refresh=settings.get('refresh_descriptor_history',False)
            if not isinstance(refresh,bool):raise ValueError('Descriptor refresh must be Yes or No.')
            self.run_refresh=mode=='inventory' and refresh
            zone=settings.get('browser_timezone') or self.settings.get('browser_timezone') or 'UTC'
            merge_saved_uploads(self.uploads,self.input_dir)
            bitaroo_state=LedgerStore(self.preferences_path).read()
            from family_inputs import configured_settings
            settings=configured_settings(snapshot['users'],dict(self.settings,**settings),bitaroo_state['accounts'])
            declarations(snapshot['users'],settings,self.uploads,ledgers=bitaroo_state['accounts'])
            required=('exchanges',)
            if mode in ('cgt','balances'):required+=('chain',)
            for slot in required:
                if slot not in self.uploads:raise ValueError('Select the required files in Ownership first.')
            if mode=='inventory' and 'opening_losses_by_user' not in settings:
                settings=dict(settings,opening_losses_by_user={user['id']:settings.get('carried_losses','0')})
            if mode=='inventory':self.settings={k:v for k,v in settings.items() if k not in {'taxpayer','financial_year','mode','matching_window','refresh_descriptor_history'}}
            settings=dict(self.settings,financial_year=settings.get('financial_year',''),taxpayer=user['name'],matching_window=window['key'],refresh_descriptor_history=refresh,display_timezone=zone)
            self.events=[];self.pending=None;self.activity_started=True;self.status='running';self.mode=mode;self.job_result=None
            if mode=='cgt':self.report=None;self.report_context=None
            if mode=='inventory':self.invalidate_transaction_refresh()
            if mode=='cgt':
                self.run_signature=self.report_signature(FamilyStore(self.preferences_path).snapshot(),descriptor_store.summary()['fingerprint'])
                self.report_generation=ReportStore(self.preferences_path).begin(self.run_signature)
            self.result_path=self.session_dir/'report.json'
            self.result_path.unlink(missing_ok=True)
            if mode=='balances':self.run_signature=self.report_signature(FamilyStore(self.preferences_path).snapshot(),descriptor_store.summary()['fingerprint'])
            config={'mode':mode,'user':user,'family_snapshot':snapshot,'ownership_completed_utc':self.ownership_completed_utc,'bitaroo_as_of_date':self.bitaroo_as_of_date,'descriptor_catalog':descriptor_store.read(),'descriptor_fingerprint':descriptor_store.summary()['fingerprint'],'settings':settings,'paths':{k:str(v) for k,v in self.uploads.items()},
                    'preferences':str(self.preferences_path),'cache':str(self.root/'historical-cache.sqlite3'),'result':str(self.result_path)}
            config['node_rpc']=self.worker_nodes()
            config_path=self.session_dir/'run.json';config_path.write_text(json.dumps(config))
            env=dict(os.environ,PYTHONUNBUFFERED='1',PYTHONDONTWRITEBYTECODE='1')
            self.process=subprocess.Popen([sys.executable,str(ROOT/'worker.py'),str(config_path)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',env=env,cwd=self.session_dir)
            threading.Thread(target=self.consume,args=(self.process,),daemon=True).start()
    def consume(self,process):
        for line in process.stdout:
            try:data=json.loads(line)
            except ValueError:data={'type':'log','text':line.rstrip()}
            if data.get('type')=='trace_evidence':
                if process is self.process and self.mode in ('balances','cgt'):
                    current=self.report_signature(FamilyStore(self.preferences_path).snapshot(),DescriptorStore(self.preferences_path).summary()['fingerprint'])
                    if current==self.run_signature:
                        try:BalanceStore(self.preferences_path).save_evidence(current,data['graph'],data.get('trace_answers',[]))
                        except Exception as exc:
                            with self.lock:self.emit({'type':'log','text':'Could not preserve incomplete trace evidence: '+str(exc)})
                continue
            if data.get('type')=='complete' and process is self.process and self.status!='cancelled':
                try:
                    completed=json.loads(self.result_path.read_text())
                    if self.mode=='inventory':
                        book=completed.get('address_book')
                        if book:
                            for entry in book['entries']:
                                if entry.get('kind')=='bitaroo':FamilyStore(self.preferences_path).save_bitaroo_address(entry['source'],entry,book['generated_utc'])
                        self.inventory=completed['inventory'];self.inventory_ready=True;self.address_book=book
                        chain_path=Path(completed['chain_path'])
                        if chain_path!=self.result_path.with_name('descriptor_history.json') or not chain_path.is_file():raise ValueError('The descriptor history scan did not complete.')
                        self.uploads['chain']=chain_path
                        chain=json.loads(chain_path.read_text());self.descriptor_fingerprint=chain['catalog_fingerprint'];self.bitaroo_as_of_date=completed['bitaroo_as_of_date']
                        if {'exchanges','chain'}.issubset(self.uploads):
                            for profile in FamilyStore(self.preferences_path).snapshot()['users']:
                                uid=profile['id'];coverage=completed.get('coverage_by_user',{}).get(uid,{})
                                saved=save_workspace(self.preferences_path,uid,self.uploads,self.inventory,book,self.settings,metadata={'descriptor_fingerprint':self.descriptor_fingerprint,'bitaroo_as_of_date':coverage.get('bitaroo_as_of_date'),'bitaroo_data':completed.get('bitaroo_data_by_user',{}).get(uid,{}),'bitaroo_smsf_data':completed.get('bitaroo_smsf_data_by_user',{}).get(uid,{}),'historical_balances':completed.get('historical_balances',{}),'family_accounts':completed.get('family_accounts',{})})
                            self.ownership_completed_utc=saved['completed_utc'];self.restore_error='';self.workspace_dirty=False;self.workspace_stamp=None
                            with FamilyStore(self.preferences_path).transaction() as family_data:
                                family_data['bitaroo_accounts']=completed.get('family_accounts',{})
                                for uid,active in family_data['bitaroo_accounts'].items():
                                    if not active:family_data.get('bitaroo_addresses',{}).pop(uid,None)
                        if self.run_refresh:
                            self.transaction_refresh_scanned=True;self.confirm_transaction_refresh()
                    self.job_result=completed
                    if self.mode=='cgt':
                        snapshot=FamilyStore(self.preferences_path).snapshot()
                        current=self.report_signature(snapshot,DescriptorStore(self.preferences_path).summary()['fingerprint'])
                        if current!=self.run_signature:raise ValueError('Ownership or source records changed during this CGT run. Rebuild the report.')
                        answers=completed.pop('_trace_answers',[])
                        graph=completed.pop('_trace_graph',None)
                        prior=BalanceStore(self.preferences_path).load(self.run_signature)
                        if prior and (answers or graph):
                            saved=prior['result'];saved['trace_answers']=answers
                            if graph is not None:saved['trace_graph']=graph
                            BalanceStore(self.preferences_path).save(self.run_signature,saved)
                        ReportStore(self.preferences_path).publish(self.report_generation,self.run_signature,completed,snapshot['users'])
                        self.report=None;self.report_context=None
                    if self.mode=='balances':
                        current=FamilyStore(self.preferences_path).snapshot()
                        key=self.report_signature(current,DescriptorStore(self.preferences_path).summary()['fingerprint'])
                        if key!=self.run_signature:raise ValueError('Ownership or records changed during Balance Trace. Verify balances again.')
                        BalanceStore(self.preferences_path).save(key,completed)
                except Exception as exc:data={'type':'error','message':'Could not read completed report: '+str(exc)}
            with self.lock:
                if process is self.process and self.status!='cancelled':self.emit(data)
        code=process.wait()
        with self.lock:
            if process is self.process and self.status not in {'complete','error','cancelled'}:
                self.emit({'type':'error','message':f'Calculation stopped (exit {code}). See the activity log for details.'})
    def answer(self,sequence,answer):
        with self.lock:
            if not self.pending or self.pending['sequence']!=sequence:raise ValueError('This question is no longer waiting for an answer')
            value=str(answer)
            if len(value)>(16384 if self.pending.get('kind') in {'ranking','asset_basis'} else 1000):raise ValueError('Answer is too long')
            self.process.stdin.write(json.dumps({'answer':value})+'\n');self.process.stdin.flush()
            self.pending=None;self.status='running'
    def cancel(self):
        with self.lock:
            self.node_load_cancel.set()
            active=self.status in {'running','waiting'} or self.process is not None and self.process.poll() is None
            if self.process and self.process.poll() is None:self.process.terminate()
            self.status='cancelled';self.pending=None
            if active:self.emit({'type':'cancelled'})


def loopback_authority(authority):
    """Accept loopback client endpoints on any valid client-side tunnel port."""
    import re
    match=re.fullmatch(r'(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?',authority or '')
    return bool(match and (match[2] is None or 1<=int(match[2])<=65535))


class Sessions:
    """Automatically issue isolated client workspaces to SSH-reachable clients."""
    def __init__(self,root,preferences_path=None,max_sessions=32,idle_seconds=86400):
        self.root=Path(root).expanduser().resolve();self.root.mkdir(parents=True,exist_ok=True)
        self.preferences_path=Path(preferences_path).expanduser().resolve() if preferences_path else self.root/'config.cfg'
        FamilyStore(self.preferences_path)
        self.sessions={};self.user_activity={};self.lock=threading.RLock();self.profile_gate=ProfileGate()
        self.max_sessions=max_sessions;self.idle_seconds=idle_seconds
        self.nodes=NodeRegistry(self.preferences_path);self.node_load_lock=threading.Lock()
        from password_auth import PasswordAuth
        self.auth=PasswordAuth(self.preferences_path)
        self.remote_logs=self.nodes.remote_logs=RemoteLogs(self.nodes,self.auth)
        from mobile_devices import MobileDevices
        self.mobile=MobileDevices(self.preferences_path,self.nodes.hub)
        self.mobile.auth=self.auth
        self.nodes.hub.mobile_verification_active=self.mobile.has_clients
    def create(self):
        self.expire()
        with self.lock:
            if len(self.sessions)>=self.max_sessions:raise ValueError('All client workspaces are in use. Close an unused workspace and try again.')
            session=Session(self.root,self.preferences_path);session.diagnostic_log=self.nodes.diagnostic_log;session.rpc_broker=self.nodes.rpc;session.node_registry=self.nodes;session.node_load_lock=self.node_load_lock;session.profile_gate=self.profile_gate;session.bitaroo_sync=getattr(self,"bitaroo_sync",None);session.last_seen=time.monotonic();self.sessions[session.token]=session;return session
    def rotate(self,session):
        with self.lock:
            old=session.token;self.sessions.pop(old,None);session.token=secrets.token_urlsafe(32);self.sessions[session.token]=session;self.auth.rotate_login(old,session.token)
            return session.token
    def get(self,token):
        with self.lock:
            session=self.sessions.get(token or '')
            if session:
                if getattr(session,'password_authenticated',False) and session.user_id and not self.auth.touch_login(session.token):
                    if getattr(session,'status',None) in {'running','waiting'}:
                        self.close(session.token)
                        return None
                    session.select_user(None)
                session.last_seen=time.monotonic()
            return session
    def close(self,token):
        with self.lock:
            session=self.sessions.pop(token,None)
            if session and session.user_id:
                self.user_activity[session.user_id]=max(self.user_activity.get(session.user_id,0),session.presence_activity)
        if session:self.auth.release_login(token);session.close()
    def expire(self):
        now=time.monotonic()
        with self.lock:
            expired=[key for key,s in self.sessions.items() if now-s.last_seen>self.idle_seconds and s.status!='running']
        for key in expired:self.close(key)
    def _signed_in_accounts(self):
        # Caller holds both registry locks, in Sessions -> PasswordAuth order.
        # PasswordAuth admissions include Mobile scopes as well as Desktop
        # and do not depend on any recent presence or interaction heartbeat.
        now=time.monotonic()
        users={row['uid'] for row in self.auth.logins.values() if row['expires']>now}
        users.update(s.user_id for s in self.sessions.values()
                     if s.user_id and not s.closed and
                     (not getattr(s,'password_authenticated',False) or s.status in {'running','waiting'}))
        return users
    @contextmanager
    def account_profile_change(self,target):
        """Keep authentication admission and the profile write in one lock interval."""
        with self.lock,self.auth.lock:
            if target in self._signed_in_accounts():
                raise ValueError('This user is signed in on a device. Log them out everywhere before editing or deleting their profile.')
            yield
    def presence(self):
        now=time.monotonic()
        with self.lock,self.auth.lock:
            signed_in=self._signed_in_accounts()
            connected=[s for s in self.sessions.values() if not s.closed and s.presence_connected and now-s.presence_seen<90]
            online={s.user_id for s in connected}
            for s in self.sessions.values():
                if s.user_id and not s.closed:self.user_activity[s.user_id]=max(self.user_activity.get(s.user_id,0),s.presence_activity)
            self.user_activity={uid:stamp for uid,stamp in self.user_activity.items() if now-stamp<300}
            active=set(self.user_activity)
            users=FamilyStore(self.preferences_path).snapshot()['users']
        return {'account_presence_version':1,
                'users':[dict(u,online=u['id'] in online,
                              presence='active' if u['id'] in active else 'idle' if u['id'] in online else 'offline',
                              account_signed_in=u['id'] in signed_in) for u in users]}
    def close_all(self):
        with self.lock:keys=list(self.sessions)
        for key in keys:self.close(key)


def create_server(state_dir,port=0,preferences_path=None,max_sessions=32,idle_seconds=86400,ipv6=True,ipv4=True):
    sessions=Sessions(state_dir,preferences_path,max_sessions,idle_seconds)
    configure_nodes(RegistryRPC(sessions.nodes),default=True)
    from resident_tax_tables import ResidentTaxTables
    tax_tables=ResidentTaxTables(sessions.preferences_path)
    fee_service=FeeService(sessions.nodes,busy=lambda:any(s.status in {'running','waiting'} for s in list(sessions.sessions.values())))
    from background_discovery import BackgroundDiscovery
    discovery=BackgroundDiscovery(sessions,busy=lambda:fee_service.activity()['active'] or any(s.status in {'running','waiting'} or s.active_operations for s in list(sessions.sessions.values())))
    sessions.discovery=discovery
    bitaroo=SyncService(sessions,busy=lambda:fee_service.activity()['active'] or discovery.activity()['active'] or any(
        s.status in {'running','waiting'} or s.active_operations for s in list(sessions.sessions.values())))
    sessions.bitaroo_sync=bitaroo
    sessions.nodes.history_changed=discovery.reset
    from node_explorer import NodeExplorer
    explorer=NodeExplorer(sessions.nodes,sessions.preferences_path)
    desktop_preview=PreviewInputs()
    guest=DeviceGuest(sessions.auth,sessions.nodes)
    def removed_browser_route(path):
        families=('/api/builder','/api/builders/transaction','/api/transaction','/api/transactions',
                  '/api/templates','/api/login')
        return (any(path==route or path.startswith(route+'/') for route in families)
                or (path=='/api/salary' or path.startswith('/api/salary/'))
                and path not in ('/api/salary/context','/api/salary/tax-tables'))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def json(self,body,status=200):
            raw=json.dumps(body,ensure_ascii=True).encode();self.send_response(status)
            self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)))
            self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer');self.end_headers();self.wfile.write(raw)
        def safe_endpoint(self):
            hosts=self.headers.get_all('Host',[])
            if len(hosts)!=1 or not loopback_authority(hosts[0]):return False
            origins=self.headers.get_all('Origin',[])
            return not origins or len(origins)==1 and origins[0]=='http://'+hosts[0]
        def authorized(self):
            if not self.safe_endpoint():return None
            return sessions.get(self.headers.get('X-Session-Token'))
        def notices(self,session):
            workflows=WorkflowStore(session.preferences_path)
            workflows.sync_lifecycle_notices(session.user_id,sessions.nodes.hub,session.current_page)
            workflows.sync_archive_events(session.user_id,__import__('archive_queue').ArchiveQueue(sessions.nodes.hub).read()['requests'],session.current_page)
            result=workflows.notifications(session.user_id,session.session_dir.name)
            result['notifications']+=sessions.nodes.notifications(session.user_id)
            result['notifications'].sort(key=lambda n:n['created_utc'],reverse=True)
            result['unread_count']=sum(not n['read'] for n in result['notifications'])
            return result
        def do_GET(self):
            self.request_started=time.monotonic()
            exclusive=urlsplit(self.path).path=='/api/profile/save'
            with sessions.profile_gate.access(exclusive):
                self.profile_gate_wait=time.monotonic()-self.request_started
                self.handle_get()
        def handle_get(self):
            path=urlsplit(self.path).path
            if not self.safe_endpoint():return self.json({'error':'This loopback endpoint is not authorised'},403)
            if removed_browser_route(path):return self.json({'error':'Not found'},404)
            if path=='/source.zip':
                import io,zipfile
                buffer=io.BytesIO()
                with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
                    for source in ROOT.iterdir():
                        if source.is_file() and source.suffix in ('.py','.html','.txt','.md','.sh'):archive.write(source,source.name)
                    for directory in ('assets','vendor','docs','packaging','tests'):
                        for source in (ROOT/directory).rglob('*'):
                            if source.is_file() and '__pycache__' not in source.parts and source.suffix not in ('.pyc','.deb'):archive.write(source,source.relative_to(ROOT))
                body=buffer.getvalue();self.send_response(200);self.send_header('Content-Type','application/zip');self.send_header('Content-Disposition','attachment; filename="Wallaby_Wallet_Server_Source.zip"');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body);return
            if path.startswith('/api/'):
                if path in GUEST_ROUTES:
                    return self.json({'error':'Use a guest device POST operation.'},405)
                session=self.authorized()
                if not session:return self.json({'error':'This client workspace is not authorised'},403)
                if path in ('/api/fees','/api/fees/track'):
                    if not (session.user_id and getattr(session,'password_authenticated',False)):
                        return self.json({'error':'Sign in or use an enrolled device.'},403)
                    if path=='/api/fees':return self.json(fee_service.snapshot(force=parse_qs(urlsplit(self.path).query).get('refresh')==['1']))
                    try:return self.json(fee_service.track(parse_qs(urlsplit(self.path).query).get('txid',[''])[0]))
                    except (ValueError,FeeUnavailable) as exc:return self.json({'error':str(exc)},400)
                if path in (BITAROO_CREDENTIALS,BITAROO_SYNC):
                    return self.bitaroo_request(session,path)
                if path==CLIENTS_PATH:
                    return self.clients_inventory(session, path)
                if not session.user() and path!='/api/family':return self.json({'error':'Log in with your account password first.'},401)
                if path=='/api/client/v1/capabilities':
                    # Installed Desktop code consumes data only. Reuse the saved
                    # OPAQUE identity; a status read must not create auth state.
                    try:
                        with sessions.auth.lock:auth_state=sessions.auth.read()
                    except (ValueError,OSError):
                        return self.json({'error':'Password authentication state is unavailable.'},503)
                    if not auth_state:return self.json({'error':'Password authentication has not been configured.'},503)
                    return self.json({'protocol':'wallaby-wallet-client','version':1,'server_id':auth_state['server_id'],'transaction_preparation_version':1,'transaction_workflow_version':2,'transaction_workflow_index_version':1,'pending_attempt_delete_v1':True,'transaction_workflow_auto_send_version':1,'salary_vault_version':1,'clients_inventory_version':1,'bitaroo_sync_version':1,'server_version':PACKAGE_VERSION,'server_build':SERVER_BUILD,'remote_client_logs_version':1,'remote_client_logs_collection_version':1,'trusted_device_guest_version':1,'pinned_tunnel_mempool_version':1,'remote_client_logs_node_version':1,'transaction_workflow_terminal_decline_cancel':True,'remote_client_logs_policy':REMOTE_LOG_POLICY,'transaction_workflow_unconfirmed_cancel':True,'transaction_preview_inputs_version':1,**sessions.nodes.client_status()})
                if path==DESKTOP_PREVIEW_PATH:
                    if (self.path!=path or self.headers.get('Transfer-Encoding')
                            or self.headers.get_all('Content-Length',[]) not in ([],['0'])):
                        self.close_connection=True
                        return self.json({'error':'Funding preview accepts no query or body.'},400)
                    from desktop_template_vault import VaultError
                    try:return self.json(desktop_preview.get(sessions.auth,session,self.headers.get('X-Session-Token')))
                    except VaultError as exc:return self.json({'error':str(exc)},exc.status)
                    except (ValueError,OSError):return self.json({'error':'Funding preview is unavailable.'},503)
                if path in (TEMPLATE_VAULT_PATH,TRANSACTION_DRAFT_PATH,SALARY_VAULT_PATH,SALARY_MIGRATE_PATH,DESKTOP_PREPARATION_PATH,DESKTOP_WORKFLOW_PATH) or path.startswith((DESKTOP_PREPARATION_PATH+'/',DESKTOP_WORKFLOW_PATH+'/')):
                    return self.private_desktop_data(session,path)
                if path.startswith('/api/client/'):
                    return self.json({'error':'Unsupported client endpoint or protocol version.'},404)
                if path=='/api/mobile':
                    if not session.user():return self.json({'error':'Select a user first.'},400)
                    return self.json(sessions.mobile.snapshot(session.user_id))
                if path=='/api/explorer':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    try:return self.json(explorer.search(parse_qs(urlsplit(self.path).query).get('q',[''])[0]))
                    except (ValueError,OSError) as exc:return self.json({'error':str(exc)},400)
                if path=='/api/logs':
                    with session.lock:body=sessions.nodes.log_text().encode('utf-8')
                    self.send_response(200);self.send_header('Content-Type','text/plain; charset=utf-8');self.send_header('Content-Disposition','attachment; filename="Wallaby_Wallet_Server.log"');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body);return
                if path=='/api/nodes/rpc/result':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    try:
                        state=sessions.nodes.rpc.status(parse_qs(urlsplit(self.path).query).get('id',[''])[0],session.session_dir.name+':'+session.user_id)
                        if state['state'] not in ('queued','delivered','running') and state['id'] not in session.rpc_logged:
                            session.rpc_logged.add(state['id']);session.record_activity('Nodes: '+state['method']+' '+state['state']+' ('+state['id']+').',session.user_id)
                        return self.json(state)
                    except ValueError as exc:return self.json({'error':str(exc)},400)
                if path=='/api/wallets/history':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    try:return self.json(__import__('wallet_history').snapshot(session.preferences_path,parse_qs(urlsplit(self.path).query).get('id',[''])[0],sessions.nodes))
                    except (ValueError,OSError) as exc:return self.json({'error':str(exc)},400)
                if path=='/api/vaults':
                    if not session.access()['ownership_available']:return self.json({'error':'Complete Ownership first.'},400)
                    return self.json(sessions.nodes.vaults.snapshot())
                if path=='/api/wallets/rename-names':
                    if not session.user():raise ValueError('Select a family user first.')
                    return self.json(__import__('wallet_renames').RenameQueue(sessions.nodes.hub).names(session.user_id,parse_qs(urlsplit(self.path).query).get('wallet_id',[''])[0]))
                if path=='/api/wallets/rename-queue':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    return self.json(__import__('wallet_renames').RenameQueue(sessions.nodes.hub).snapshot())
                if path=='/api/wallets/archive-options':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    resource=parse_qs(urlsplit(self.path).query).get('wallet_id',[''])[0]
                    queue=__import__('archive_queue').ArchiveQueue(sessions.nodes.hub);options=queue.options(resource)
                    return self.json({'sources':[{k:v for k,v in item.items() if k not in ('public_wallet','related_policies')} for item in options],'agents':queue.destinations(resource,options)})
                if path=='/api/wallets/archive-queue':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    return self.json(__import__('archive_queue').ArchiveQueue(sessions.nodes.hub).snapshot())
                if path=='/api/wallets/processes':
                    if not session.user():raise ValueError('Select a family user first.')
                    from wallet_retirement import advance,snapshot
                    advance(sessions.nodes.hub)
                    return self.json({'restorations':__import__('wallet_lifecycle').restoration_status(sessions.nodes.hub,session.user_id),'retirements':snapshot(sessions.nodes.hub,session.user_id),'archives':__import__('archive_queue').ArchiveQueue(sessions.nodes.hub).snapshot(),'renames':__import__('wallet_renames').RenameQueue(sessions.nodes.hub).snapshot(),'builders':{kind:BuilderWorkspace(session.preferences_path).snapshot(session.user_id,kind,sessions.nodes) for kind in ('wallet','transaction','policy')},'nodes':[{k:n[k] for k in ('id','hostname','connected')} for n in sessions.nodes.snapshot()['nodes']]})
                if path=='/api/wallets/retirements':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    from wallet_retirement import snapshot
                    return self.json(snapshot(sessions.nodes.hub,session.user_id))
                if path=='/api/wallets/retirement-readiness':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    from wallet_retirement import readiness
                    return self.json(readiness(sessions.nodes.hub,session.user_id,parse_qs(urlsplit(self.path).query).get('wallet_id',[''])[0]))
                if path=='/api/wallets/retirement-options':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    from wallet_retirement import candidates
                    return self.json(candidates(sessions.nodes.hub,session.user_id))
                if path=='/api/builders/wallet':
                    return self.json(BuilderWorkspace(session.preferences_path).snapshot(session.user_id,'wallet',sessions.nodes))
                if path=='/api/wallet-builder/timezones':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    from vault_estimator import timezones_with_offsets
                    try:return self.json(timezones_with_offsets(parse_qs(urlsplit(self.path).query).get('year',[None])[0]))
                    except (ValueError,TypeError) as exc:return self.json({'error':str(exc)},400)
                if path=='/api/wallet-builder/renewal-progress':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    return self.json(__import__('vault_refresh').progress(sessions.nodes.hub,session.user_id))
                if path=='/api/wallet-builder':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    work=BuilderWorkspace(session.preferences_path).snapshot(session.user_id,'wallet').get('workspace')
                    result={'nodes':[],'sessions':[]} if work and work.get('renewal') else sessions.nodes.hub.wallet_builder.snapshot()
                    if work and work.get('renewal') and work.get('owner_id')==session.user_id:result['renewal_signers']=__import__('vault_refresh').signers(sessions.nodes.hub,work)
                    return self.json(result)
                if path=='/api/nodes':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    state=sessions.nodes.card_snapshot();sessions.nodes.notifications(session.user_id,read=True,refresh=False)
                    return self.json(state)
                if path=='/api/profile/save':
                    try:
                        if any(s.status in {'running','waiting'} for s in list(sessions.sessions.values())):raise ValueError('Finish or cancel active processes before saving a profile.')
                        from profile_bitaroo_keys import password_header, BackupPassphraseRequired
                        body=ProfileArchive(session.preferences_path).save(password_header(self.headers))
                    except BackupPassphraseRequired as exc:return self.json({'error':str(exc),'code':'profile_passphrase_required'},428)
                    except (ValueError,OSError) as exc:return self.json({'error':str(exc)},400)
                    self.send_response(200);self.send_header('Content-Type','application/x-7z-compressed');self.send_header('Content-Disposition','attachment; filename="profile.7z"');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(body);return
                if path=='/api/presence':
                    if not session.user():return self.json({'error':'Select a family user first.'},400)
                    session.current_page=parse_qs(urlsplit(self.path).query).get('page',[''])[0];session.presence_seen=time.monotonic();session.presence_connected=True
                    # Heartbeats establish connectivity, not user interaction.
                    age=parse_qs(urlsplit(self.path).query).get('activity_age_ms',[None])[0]
                    if age is not None:
                        try:age=int(age)
                        except ValueError:return self.json({'error':'Invalid activity age'},400)
                        if age<0:return self.json({'error':'Invalid activity age'},400)
                        session.presence_activity=max(session.presence_activity,session.presence_seen-min(age/1000,86400*365))
                    return self.json(sessions.presence())
                if path=='/api/state':
                    try:after=int(parse_qs(urlsplit(self.path).query).get('after',['0'])[0])
                    except ValueError:return self.json({'error':'Invalid event cursor'},400)
                    with session.lock:return self.json({'discovery_activity':discovery.activity(),'fee_activity':fee_service.activity(),'bitaroo_activity':bitaroo.activity(session.user_id),'last_job_error':session.last_job_error,'status':session.status,'events':[e for e in session.events if e['sequence']>after],
                                                        'pending':session.pending,**session.access(),'user':session.user(),'mode':session.mode,'job_ready':session.job_result is not None and (session.mode!='cgt' or session.access()['report_ready'])})
                if path=='/api/notifications':
                    workflows=WorkflowStore(session.preferences_path)
                    params=parse_qs(urlsplit(self.path).query)
                    session.current_page=params.get('page',[''])[0]
                    if session.current_page=='ownership':
                        workflows.read_discovery(session.user_id)
                    notice_snapshot=FamilyStore(session.preferences_path).snapshot()
                    workflows.sync_run_warning(session.user_id,params.get('local_date',[''])[0],params.get('timezone',['UTC'])[0],session.current_page,notice_snapshot)
                    workflows.sync_node_warning(session.user_id,sessions.nodes.ready_for_builders(),session.current_page)
                    workflows.sync_bitaroo_warnings(session.user_id,bitaroo.notices(),session.current_page)
                    if session.current_page=='nodes':
                        sessions.nodes.notifications(session.user_id,read=True)
                    return self.json(self.notices(session))
                if path=='/api/wallets/valuation':
                    if not session.user():return self.json({'error':'Select a user first.'},400)
                    try:
                        price=fee_service.fx()
                        from wallet_valuation import revalue
                        return self.json({'balance_report':revalue(session.family().get('balance_report'),price)})
                    except (ValueError,OSError,KeyError) as exc:return self.json({'error':str(exc)},400)
                if path in ('/api/salary/context','/api/salary/tax-tables'):
                    if (self.headers.get('Transfer-Encoding') or
                            self.headers.get_all('Content-Length',[]) not in ([],['0'])):
                        self.close_connection=True
                        return self.json({'error':'Salary calculation inputs accept no request body.'},400)
                    from desktop_template_vault import VaultError, authenticated_account
                    from password_auth import auth_lock
                    try:
                        with sessions.auth.lock,auth_lock(sessions.auth.path):
                            authenticated_account(sessions.auth,session,self.headers.get('X-Session-Token'))
                    except VaultError as exc:
                        return self.json({'error':str(exc)},exc.status)
                    except (ValueError,OSError):
                        return self.json({'error':'Salary context is unavailable.'},503)
                    if not session.access()['balances_available']:return self.json({'error':'Verify Balances in Ownership before using Salary Builder.'},400)
                    if path=='/api/salary/tax-tables':return self.json(tax_tables.snapshot(refresh=parse_qs(urlsplit(self.path).query).get('refresh',[''])[0]=='1'))
                    from salary_planning import context
                    result=context(FamilyStore(session.preferences_path).snapshot(),session.family().get('balance_report'),session.user(),session.settings)
                    result['tax_tables']=tax_tables.snapshot(refresh=True)
                    return self.json(result)
                if path=='/api/family':return self.json(session.family())
                if path=='/api/job':return self.json((session.report if session.mode=='cgt' else session.job_result) if session.job_result is not None and (session.mode!='cgt' or session.access()['report_ready']) else {},200 if session.job_result is not None and (session.mode!='cgt' or session.access()['report_ready']) else 404)
                if path=='/api/report':return self.json(session.report if session.access()['report_ready'] else {},200 if session.access()['report_ready'] else 404)
                if path=='/api/export' and session.access()['report_ready']:
                    try:personal=select_report_year(session.report,parse_qs(urlsplit(self.path).query).get('year',[None])[0])
                    except ValueError as exc:return self.json({'error':str(exc)},400)
                    body=export_html(personal).encode();self.send_response(200)
                    self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(body)))
                    self.send_header('Content-Disposition',f'attachment; filename="Wallaby_Bitcoin_Dashboard_{personal["financial_year"]}.html"')
                    self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(body);return
                return self.json({'error':'No completed report is available'},404)
            return self.json({'error':'Not found'},404)

        def guest_request(self, path):
            from client_inventory import read_request
            from desktop_template_vault import VaultError
            try:
                if (self.path != path or self.headers.get_all('X-Wallaby-Request',[]) != ['1']
                        or self.headers.get_all('Origin')):
                    raise VaultError(403,'Use the protected Wallet Desktop connection.')
                sessions_header = self.headers.get_all('X-Session-Token',[])
                bearer_header = self.headers.get_all('Authorization',[])
                if path == PUBLIC_MEMPOOL and (sessions_header or bearer_header):
                    raise ValueError('Public Mempool does not accept account credentials.')
                if len(sessions_header)>1 or len(bearer_header)>1:
                    raise ValueError('Duplicate device authorization header.')
                self.connection.settimeout(8)
                value = read_request(self)
                token = sessions_header[0] if sessions_header else None
                enrollment = path == GUEST_PATH and isinstance(value,dict) and value.get('action')=='enroll'
                bearer = bearer_header[0][7:] if bearer_header and bearer_header[0].startswith('Bearer ') else None
                result = guest.request(path,value,sessions.get(token) if enrollment else None,
                                       token,bearer,fee_service)
            except VaultError as exc:
                self.close_connection=True
                return self.json({'error':str(exc)},403 if exc.status==401 else exc.status)
            except (OSError,subprocess.SubprocessError):
                self.close_connection=True
                return self.json({'error':'Guest device services are unavailable.'},503)
            except (ValueError,TypeError,KeyError,RecursionError):
                self.close_connection=True
                return self.json({'error':'Invalid guest device request.'},400)
            return self.json(result)

        def remote_log_request(self, session):
            from desktop_template_vault import VaultError, parse_body
            from remote_client_logs import MAX_BODY, RemoteLogError

            try:
                tokens = self.headers.get_all('X-Session-Token', [])
                if len(tokens)!=1 or self.headers.get_all('Origin'):
                    raise RemoteLogError(403, 'Use the authenticated Wallet Desktop connection.')
                sizes = self.headers.get_all('Content-Length', [])
                if (self.path!=REMOTE_LOG_PATH or self.headers.get_all('Transfer-Encoding')
                        or self.headers.get_content_type()!='application/json' or len(sizes)!=1
                        or not sizes[0].isascii() or not sizes[0].isdecimal()
                        or len(sizes[0])>5 or not 0<int(sizes[0])<=MAX_BODY):
                    raise ValueError('Invalid remote diagnostics request.')
                body = self.rfile.read(int(sizes[0]))
                if len(body)!=int(sizes[0]):
                    raise ValueError('Incomplete remote diagnostics request.')
                value = parse_body(body)
                if not isinstance(value,dict):
                    raise ValueError('Invalid remote diagnostics request.')
                result = sessions.remote_logs.request(sessions.auth,session,tokens[0],value)
            except RemoteLogError as exc:
                self.close_connection=True
                return self.json({'error':str(exc)},exc.status)
            except VaultError:
                self.close_connection=True
                return self.json({'error':'Log in to Wallet Desktop again.'},403)
            except (ValueError, TypeError, RecursionError):
                self.close_connection=True
                return self.json({'error':'Invalid remote diagnostics request.'},400)
            except OSError:
                self.close_connection=True
                return self.json({'error':'Remote diagnostics are unavailable.'},503)
            return self.json(result)

        def bitaroo_request(self, session, path):
            import bitaroo_credentials
            from desktop_template_vault import VaultError, parse_body

            def failure(status, code, message):
                self.close_connection=True
                return self.json({'error':message, 'code':code},status)

            try:
                tokens = self.headers.get_all('X-Session-Token', [])
                if len(tokens)!=1 or self.headers.get_all('Origin', []):
                    raise VaultError(403, 'Use an authenticated Wallet Desktop connection.')
                if self.path!=path or self.headers.get_all('Transfer-Encoding'):
                    raise ValueError('Invalid Bitaroo vault request.')
                sizes = self.headers.get_all('Content-Length', [])
                data = None
                if self.command=='GET':
                    if sizes not in ([],['0']):
                        raise ValueError('Invalid Bitaroo vault request.')
                else:
                    if (self.headers.get_content_type()!='application/json' or len(sizes)!=1
                            or not sizes[0].isascii() or not sizes[0].isdecimal()
                            or len(sizes[0])>8 or not 0<int(sizes[0])<=(BITAROO_MAX_BODY if path==BITAROO_SYNC else 4096)):
                        raise ValueError('Invalid Bitaroo vault request.')
                    raw = self.rfile.read(int(sizes[0]))
                    if len(raw)!=int(sizes[0]):
                        raise ValueError('Incomplete Bitaroo vault request.')
                    data = parse_body(raw)
                    if not isinstance(data,dict):
                        raise ValueError('Invalid Bitaroo vault request.')
                auth = sessions.auth
                if path==BITAROO_CREDENTIALS:
                    result = bitaroo_credentials.request(auth,session,tokens[0],data)
                else:
                    result = bitaroo.request(session,tokens[0],data)
            except VaultError as exc:
                if exc.status in (401,403):
                    return failure(403,'authentication_required','Log in to Wallet Desktop again.')
                if exc.status==409:
                    return failure(409,'revision_conflict',str(exc) if str(exc).startswith(('Bitaroo records changed during verification','The Bitaroo records changed','The review changed')) else 'Reload the Bitaroo slot or sign in again.')
                return failure(503,'vault_unavailable','Bitaroo sync storage is unavailable.')
            except (ValueError, TypeError, RecursionError) as exc:
                # Never send a caller-supplied value or Python parser error.
                known = str(exc) if isinstance(exc,ValueError) and str(exc).startswith(('Enter the complete Bitaroo','Could not read matching Bitaroo','The selected statement','A statement conflicts','Uploaded statements overlap','Select PDF statement','No Bitaroo settings','Select readable Bitaroo','Enable this Bitaroo account','Both Bitaroo PDFs','Both PDFs must','Select one Bitaroo ZIP','The ZIP','The Bitaroo ZIP','Choose a completed financial year','This Bitaroo review')) else 'Invalid Bitaroo sync request.'
                return failure(400,'invalid_request',known)
            except OSError:
                return failure(503,'vault_unavailable','Bitaroo sync storage is unavailable.')
            return self.json(result)

        def clients_inventory(self, session, path):
            from client_inventory import InventoryError, read_request
            from desktop_template_vault import VaultError, authenticated_account
            from password_auth import auth_lock

            token = self.headers.get('X-Session-Token')
            auth = sessions.auth

            def authorize():
                with auth.lock, auth_lock(auth.path):
                    return authenticated_account(auth, session, token)[0]

            try:
                if self.path != path or self.headers.get_all('Transfer-Encoding'):
                    raise ValueError('Client inventory accepts no query or transfer encoding.')
                if self.command == 'POST':
                    data = read_request(self)
                    return self.json(sessions.nodes.clients.dispatch('desktop', token, authorize, data))
                if self.headers.get_all('Content-Length', []) not in ([], ['0']):
                    raise ValueError('Client inventory listing accepts no body.')
                with auth.lock, auth_lock(auth.path):
                    uid, _, now, _, binding = authenticated_account(auth, session, token)
                    desktop_tokens = {key for key, login in auth.logins.items()
                                      if login['uid'] == uid and login.get('binding') == binding
                                      and login['expires'] > now and not key.startswith('mobile:')}
                nodes = sessions.nodes.client_inventory_nodes()
                return self.json(sessions.nodes.clients.snapshot(
                    uid, desktop_tokens, nodes, sessions.mobile.inventory_clients(uid, binding)))
            except (VaultError, InventoryError) as exc:
                self.close_connection = True
                return self.json({'error':str(exc)},403 if exc.status == 401 else exc.status)
            except (ValueError, TypeError, RecursionError):
                self.close_connection = True
                return self.json({'error':'Invalid client inventory request or proof.'},400)
            except (OSError, subprocess.SubprocessError):
                self.close_connection = True
                return self.json({'error':'Client inventory is unavailable.'},503)

        def private_desktop_data(self,session,path):
            from desktop_template_vault import MAX_BODY, VaultError, parse_body, request
            from desktop_funding import FundingRefusal
            from desktop_preparation import MAX_REQUEST, request as preparation_request
            from desktop_workflow_v2 import MAX_REQUEST as WORKFLOW_MAX_REQUEST, WorkflowConflict, request as workflow_request
            from desktop_workflow_index import (CANCEL_GROUP, DELETE_PENDING, MAX_BODY as GROUP_MAX_BODY,
                                                PENDING, cancel_group, delete_pending, list_pending)
            from workflow_diagnostics import http_reason, reference
            workflow_ref=None
            def trace(ident):
                nonlocal workflow_ref
                workflow_ref=reference('workflow',ident)
            salary = path in (SALARY_VAULT_PATH, SALARY_MIGRATE_PATH)
            indexed = path in (PENDING, CANCEL_GROUP, DELETE_PENDING)
            auto_nodes=path.startswith(DESKTOP_WORKFLOW_PATH+'/') and path.endswith('/automatic-broadcast-nodes')
            auto_send=path.startswith(DESKTOP_WORKFLOW_PATH+'/') and path.endswith('/send-automatic')
            workflow=path==DESKTOP_WORKFLOW_PATH or path.startswith(DESKTOP_WORKFLOW_PATH+'/')
            preparation=path==DESKTOP_PREPARATION_PATH or path.startswith(DESKTOP_PREPARATION_PATH+'/')
            operation='prepare' if path==DESKTOP_WORKFLOW_PATH else (
                'status' if self.command=='GET' else path.rsplit('/',1)[-1])
            if indexed or auto_nodes or auto_send:
                operation=path.rsplit('/',1)[-1]
            if operation not in ('prepare','status','sign','send','cancel','cancel-unconfirmed','pending','cancel-group','delete-pending','automatic-broadcast-nodes','send-automatic'):operation='other'
            def respond(body,status=200,reason=None):
                if not workflow:return self.json(body,status)
                write_started=time.monotonic()
                interrupted=False
                try:return self.json(body,status)
                except (BrokenPipeError,ConnectionResetError,TimeoutError):
                    self.close_connection=True
                    interrupted=True
                finally:
                    sessions.nodes.diagnostic_log.request_timing('Desktop workflow HTTP',operation,
                        status,self.request_started,write_started,interrupted,self.profile_gate_wait,http_reason(reason),workflow_ref)
            try:
                if salary and (self.path!=path or self.command=='GET' and (
                        self.headers.get('Transfer-Encoding') or
                        self.headers.get_all('Content-Length',[]) not in ([],['0']))):
                    self.close_connection=True
                    return respond({'error':'Unexpected query or body for this salary endpoint.'},400)
                if path==SALARY_MIGRATE_PATH and self.command!='POST':
                    return respond({'error':'Salary migration requires POST.'},405)
                if indexed or auto_nodes or auto_send:
                    expected_method = 'GET' if path == PENDING or auto_nodes else 'POST'
                    if self.command != expected_method:
                        self.close_connection = True
                        return respond({'error':'Unsupported method for this Desktop workflow endpoint.'},405)
                    if (self.path != path or expected_method=='GET' and (self.headers.get('Transfer-Encoding')
                            or self.headers.get_all('Content-Length', []) not in ([], ['0']))):
                        self.close_connection = True
                        return respond({'error':'Unexpected query or body for this Desktop workflow endpoint.'},400)
                value=None
                if self.command=='POST':
                    lengths=self.headers.get_all('Content-Length',[])
                    if len(lengths)!=1 or self.headers.get('Transfer-Encoding'):
                        return respond({'error':'Invalid private Desktop data request length.'},400)
                    length=int(lengths[0])
                    if length>(GROUP_MAX_BODY if indexed or auto_send else WORKFLOW_MAX_REQUEST if workflow else MAX_REQUEST if preparation else MAX_BODY):
                        if indexed or auto_send:self.close_connection=True
                        return respond({'error':'Private Desktop data request exceeds its size limit.'},413)
                    if length<=0 or self.headers.get_content_type()!='application/json':
                        return respond({'error':'A JSON private Desktop data request is required.'},400)
                    raw=self.rfile.read(length)
                    if len(raw)!=length:
                        return respond({'error':'Incomplete private Desktop data request.'},400)
                    value=parse_body(raw)
                    if not isinstance(value,dict):
                        return respond({'error':'Invalid private Desktop data request.'},400)
                token=self.headers.get('X-Session-Token')
                if salary:
                    from desktop_salary_vault import request as salary_request
                    result=salary_request(sessions.auth,session,token,path,value)
                elif path==PENDING:
                    result=list_pending(sessions.nodes.hub,sessions.auth,session,token)
                elif path==DELETE_PENDING:
                    result=delete_pending(sessions.nodes.hub,sessions.auth,session,token,value)
                elif path==CANCEL_GROUP:
                    result=cancel_group(sessions.nodes.hub,sessions.auth,session,token,value)
                elif path==TRANSACTION_DRAFT_PATH:
                    from desktop_transaction_draft import request as draft_request
                    result=draft_request(sessions.auth,session,token,value)
                elif workflow:
                    result=workflow_request(sessions.nodes.hub,sessions.auth,session,token,path,value,trace)
                elif preparation:
                    result=preparation_request(sessions.nodes.hub,sessions.auth,session,token,path,value)
                else:
                    result=request(sessions.auth,session,token,path,value)
                if len(json.dumps(result).encode())>(2*1024*1024 if workflow or preparation else MAX_BODY):
                    return respond({'error':'Private Desktop data response exceeds its size limit.'},500)
                reason='cancelled' if workflow and operation in ('cancel','cancel-unconfirmed') and result.get('state')=='cancelled' else None
                return respond(result,reason=reason)
            except FundingRefusal as exc:
                return respond({'error':str(exc),'code':exc.code},409,exc.code)
            except WorkflowConflict as exc:
                return respond({'error':str(exc),'code':exc.code},exc.status,exc.code)
            except VaultError as exc:
                reason='workflow_unavailable' if workflow_ref else None
                return respond({'error':str(exc)},exc.status,reason)
            except (json.JSONDecodeError,UnicodeError,RecursionError):
                return respond({'error':'Invalid private Desktop data JSON.'},400)
            except ValueError as exc:
                reason='request_validation' if workflow_ref else None
                return respond({'error':('The reviewed preparation could not be used.' if preparation or workflow else str(exc))},400,reason)
            except (KeyError,TypeError):
                return respond({'error':'The required transaction facts are unavailable.'},503,'workflow_unavailable')
            except OSError:
                return respond({'error':'Private Desktop data storage is unavailable.'},503,'storage_unavailable')
        def require_builder_node(self,session,ownership=False):
            access=session.access()
            if ownership and not access['templates_ready']:
                raise ValueError('Complete Ownership and save all assignments first.')
            if not sessions.nodes.ready_for_builders():raise ValueError('Connect a fully synchronised Bitcoin Core node through Wallaby Agent first.')
        def do_POST(self):
            self.request_started=time.monotonic()
            exclusive=urlsplit(self.path).path in ('/api/profile/load','/api/profile/clear',
                                                    '/api/users/save','/api/users/delete')
            with sessions.profile_gate.access(exclusive):
                self.profile_gate_wait=time.monotonic()-self.request_started
                session=self.authorized() if urlsplit(self.path).path in ('/api/descriptors/load','/api/descriptors/history','/api/addresses/refresh','/api/addresses/generate') else None
                if session:
                    with session.lock:session.active_operations+=1
                try:
                    if urlsplit(self.path).path.startswith(('/api/builders/wallet/','/api/wallet-builder/')):
                        with BUILDER_LOCK:self.handle_post()
                    else:self.handle_post()
                finally:
                    if session:
                        with session.lock:session.active_operations-=1
        def handle_post(self):
            nonlocal fee_service
            if not self.safe_endpoint():return self.json({'error':'This loopback endpoint is not authorised'},403)
            path=urlsplit(self.path).path
            if removed_browser_route(path):
                self.close_connection=True
                return self.json({'error':'Not found'},404)
            if path in ('/api/salary/context','/api/salary/tax-tables'):
                self.close_connection=True
                return self.json({'error':'Salary calculation inputs are read-only.'},405)
            if path in GUEST_ROUTES:
                return self.guest_request(path)
            if path=='/api/session':
                # Explicit browser header plus Host/Origin checks prevents cross-site form bootstrap.
                if self.headers.get('X-Wallaby-Request')!='1':return self.json({'error':'A same-origin wallet server request is required'},403)
                try:session=sessions.create()
                except ValueError as exc:return self.json({'error':str(exc)},429)
                return self.json({'token':session.token,'server_version':PACKAGE_VERSION,'server_build':SERVER_BUILD,'trusted_device_guest_version':1,'pinned_tunnel_mempool_version':1})
            session=self.authorized()
            if not session:return self.json({'error':'This client workspace is not authorised'},403)
            if path.startswith('/api/statements/upload/'):
                self.close_connection=True
                return self.json({'error':'Upload statements using the Bitaroo account card.'},410)
            if path==REMOTE_LOG_PATH:
                return self.remote_log_request(session)
            if path in (BITAROO_CREDENTIALS,BITAROO_SYNC):
                return self.bitaroo_request(session,path)
            if path==CLIENTS_PRESENCE:
                return self.clients_inventory(session, path)
            if path==CLIENTS_PATH:
                self.close_connection=True
                return self.json({'error':'Client inventory is a read-only GET endpoint.'},405)
            if path==DESKTOP_PREVIEW_PATH:
                self.close_connection=True
                return self.json({'error':'Funding preview is a read-only GET endpoint.'},405)
            if path in (TEMPLATE_VAULT_PATH,TRANSACTION_DRAFT_PATH,SALARY_VAULT_PATH,SALARY_MIGRATE_PATH,DESKTOP_PREPARATION_PATH,DESKTOP_WORKFLOW_PATH) or path.startswith((TEMPLATE_VAULT_PATH+'/',DESKTOP_PREPARATION_PATH+'/',DESKTOP_WORKFLOW_PATH+'/')):
                return self.private_desktop_data(session,path)
            try:
                length=int(self.headers.get('Content-Length','0'))
                if path in ('/api/descriptors/load','/api/descriptors/history') and length>4*1024*1024+10000:raise ValueError('Descriptor request is too large (maximum 4 MB of descriptor text)')
                if path=='/api/nodes/rpc' and length>4*1024*1024+4096:raise ValueError('Node RPC request is too large.')
                if path=='/api/messages/send' and length>20000:raise ValueError('Message request is too large.')
                if path.startswith('/api/builders/') and length>2*1024*1024+5000:raise ValueError('Builder draft is too large.')
                if path.startswith('/api/addresses/') and length>4096:raise ValueError('Address Book request is too large.')
                if path.startswith('/api/mobile/') and length>16384:raise ValueError('Mobile management request is too large.')
                if length<0 or length>MAX_FILE:raise ValueError('File is too large (maximum 256 MB per file)')
                if path.startswith('/api/auth/') and length>16384:raise ValueError('Authentication request is too large.')
                body=self.rfile.read(length)
                if len(body)!=length:raise ValueError('Incomplete upload')
                if not session.user() and not path.startswith('/api/auth/') and path!='/api/logout':
                    bootstrap=path in ('/api/users/save','/api/profile/load','/api/profile/clear') and not FamilyStore(session.preferences_path).snapshot()['users']
                    if not bootstrap:raise ValueError('Log in with your account password first.')
                if path in ('/api/profile/load','/api/profile/clear'):
                    if any(s.status in {'running','waiting'} for s in list(sessions.sessions.values())):raise ValueError('Finish or cancel active processes before replacing or clearing the shared profile.')
                    manager=ProfileArchive(session.preferences_path)
                    if path=='/api/profile/load':
                        from profile_bitaroo_keys import password_header, BackupPassphraseRequired
                        try:manager.load(parse_qs(urlsplit(self.path).query).get('name',[''])[0],body,password_header(self.headers))
                        except BackupPassphraseRequired as exc:return self.json({'error':str(exc),'code':'profile_passphrase_required'},428)
                    else:manager.replace()
                    bitaroo.reset();discovery.reset();fee_service.close();sessions.mobile.reset();sessions.auth.reset();sessions.close_all();sessions.user_activity.clear();sessions.nodes.reset()
                    fee_service=FeeService(sessions.nodes,busy=lambda:any(s.status in {'running','waiting'} for s in list(sessions.sessions.values())))
                    fee_service.log('Profile replaced; fee service reset and ready for new node connections.')
                    return self.json({'reset':True})
                if path.startswith('/api/upload/'):

                    slot=path.rsplit('/',1)[1];name=parse_qs(urlsplit(self.path).query).get('name',[''])[0]
                    if slot=='bitaroo' or account_id(slot) is not None:raise ValueError('Upload Bitaroo PDFs together as one validated package.')
                    return self.json(session.upload(slot,name,body))
                data=json.loads(body or b'{}',parse_float=Decimal) if path=='/api/nodes/rpc' else json.loads(body or b'{}')
                if path.startswith('/api/auth/'):
                    if path=='/api/auth/info':
                        if set(data)!={'user_id'}:raise ValueError('Choose a user for password authentication.')
                        return self.json(sessions.auth.metadata(data['user_id']))
                    if path=='/api/auth/start':return self.json(sessions.auth.start(session.token,data))
                    if path=='/api/auth/register':return self.json(sessions.auth.registration(session.token,data))
                    if path=='/api/auth/finish':
                        uid=sessions.auth.finish(session.token,data)
                        result=session.select_user(uid);session.password_authenticated=True;result['session_token']=sessions.rotate(session)
                        return self.json(result)
                    raise ValueError('Unknown authentication endpoint.')
                if path.startswith('/api/mobile/'):
                    if not session.user():raise ValueError('Select a user first.')
                    if path=='/api/mobile/pair':return self.json(sessions.mobile.invite(session.user_id,data.get('ssh')))
                    if path=='/api/mobile/approve':return self.json(sessions.mobile.approve(session.user_id,data.get('device_id'),data.get('comparison_code')))
                    if path=='/api/mobile/revoke':return self.json(sessions.mobile.revoke(session.user_id,data.get('device_id')))
                    raise ValueError('Unknown mobile management action.')
                if path in ('/api/addresses/refresh','/api/addresses/generate'):
                    if not session.user() or not session.access()['ownership_available']:raise ValueError('Complete Ownership before using Address Book.')
                    from address_destinations import AddressDestinations
                    addresses=AddressDestinations(session.preferences_path,sessions.nodes)
                    if path.endswith('/generate'):return self.json(addresses.generate(data.get('resource')))
                    addresses.refresh(foreground=True)
                    return self.json({'address_book':session.family()['address_book']})
                store=FamilyStore(session.preferences_path)
                if path.startswith('/api/builders/wallet/'):
                    if not session.user():raise ValueError('Select a family user first.')
                    _,_,_,kind,action=path.split('/')
                    workspace=BuilderWorkspace(session.preferences_path)
                    if action=='start':
                        self.require_builder_node(session,ownership=kind=='transaction');workspace.start(session.user_id,kind)
                    elif action=='save':workspace.save(session.user_id,kind,data)
                    elif action=='cancel':return self.json(workspace.cancel(sessions.nodes.hub,session.user_id,kind,data.get('confirmed')))
                    elif action=='complete':
                        workspace.owned(session.user_id,kind)
                        if kind!='wallet':raise ValueError('Complete the prepared transaction instead.')
                        row=workspace.read()['workspaces'][kind]
                        setups=sessions.nodes.hub.wallet_builder.read()['sessions']
                        if not row['operations'] or any(setups.get(o,{}).get('state')!='ready' or not set(setups[o]['routes'].values())<=set(setups[o].get('completion_confirmed',{})) for o in row['operations']):raise ValueError('Wait for every producing Core node to confirm wallet creation.')
                        workspace.finish(session.user_id,kind)
                    else:raise ValueError('Unknown builder operation.')
                    return self.json(workspace.snapshot(session.user_id,kind,sessions.nodes))
                if path.startswith('/api/wallet-builder/'):
                    if not session.user():raise ValueError('Select a family user first.')
                    if not path.endswith(('/cancel','/renewal-cancel')):self.require_builder_node(session)
                    workspace=BuilderWorkspace(session.preferences_path);workspace.owned(session.user_id,'wallet')
                    setup=sessions.nodes.hub.wallet_builder
                    if path.endswith('/renewal-cancel'):
                        return self.json(__import__('vault_refresh').cancel(sessions.nodes.hub,session.user_id))
                    if path.endswith('/renewal-complete'):
                        return self.json(__import__('vault_refresh').complete(sessions.nodes.hub,session.user_id))
                    if path.endswith('/renewal-finish'):
                        return self.json(__import__('vault_refresh').finish(sessions.nodes.hub,session.user_id,data.get('height')))
                    if path.endswith('/estimate'):
                        from vault_estimator import from_nodes
                        return self.json(from_nodes(sessions.nodes,data.get('date'),data.get('timezone'),selected_height=data.get('height')))
                    if path.endswith('/discover'):
                        foreground=data.get('foreground',True)
                        if type(foreground) is not bool:raise ValueError('Invalid identity check priority.')
                        work=workspace.owned(session.user_id,'wallet')
                        identities=False if work.get('renewal') else data.get('identities',True)
                        if type(identities) is not bool:raise ValueError('Invalid identity check request.')
                        retry=data.get('retry',False)
                        if type(retry) is not bool:raise ValueError('Invalid signer retry request.')
                        result={'nodes':[],'sessions':[]} if work.get('renewal') else setup.discover(foreground=foreground) if identities else setup.snapshot()
                        if identities:sessions.nodes.diagnostic_log.append('Wallet Builder','Automatic identity check requested · priority='+('foreground' if foreground else 'background'))
                        if work.get('renewal'):
                            sessions.nodes.hub.disc_signers.ensure('renewal-'+work['id'],force=not retry,private_accounts=True,priority=0 if foreground else 100)
                            result['renewal_signers']=__import__('vault_refresh').signers(sessions.nodes.hub,work)
                        return self.json(result)
                    if path.endswith('/create'):
                        if workspace.owned(session.user_id,'wallet').get('renewal'):raise ValueError('Return this public vault policy to Transaction Builder; do not create replacement signing keys.')
                        if workspace.owned(session.user_id,'wallet')['operations']:raise ValueError('A wallet ceremony is already active. Finish or cancel it before starting another.')
                        result=setup.start(session.user_id,data,workspace.owned(session.user_id,'wallet')['id']);workspace.attach(session.user_id,'wallet',result['created_id']);return self.json(result)
                    raise ValueError('Unknown Wallet Builder operation.')
                if path=='/api/nodes/inventory-refresh':
                    if not session.user():raise ValueError('Select a family user first.')
                    hub=sessions.nodes.hub
                    for connection in list(sessions.nodes.connections.values()):
                        if not sessions.nodes.rpc._unique(connection):continue
                        hub.inventory_times[connection['node_id']]=0
                        threading.Thread(target=hub.refresh_inventory,args=(connection['node_id'],connection['token']),kwargs={'requested':True},daemon=True).start()
                    return self.json({'queued':True})
                if path in ('/api/wallets/rename','/api/wallets/rename-cancel','/api/wallets/rename-route'):
                    if not session.user():raise ValueError('Select a family user first.')
                    queue=__import__('wallet_renames').RenameQueue(sessions.nodes.hub)
                    if path.endswith('rename-cancel'):return self.json(queue.cancel(session.user_id,data.get('id')))
                    if path.endswith('rename-route'):return self.json(queue.route_archive(session.user_id,data.get('id'),data.get('target'),data.get('node_id')))
                    return self.json(queue.rename(session.user_id,data.get('wallet_id'),data.get('filename'),data.get('dashboard_name')))
                if path=='/api/nodes/delete':
                    if not session.user():raise ValueError('Select a family user first.')
                    with BUILDER_LOCK:return self.json(__import__('node_removal').remove(sessions.nodes,data.get('node_id'),session.user_id,data.get('confirmed')))
                if path=='/api/wallets/archive-route':
                    if not session.user():raise ValueError('Select a family user first.')
                    return self.json(__import__('archive_queue').ArchiveQueue(sessions.nodes.hub).route(session.user_id,data.get('id'),data.get('node_id')))
                if path in ('/api/wallets/archive','/api/wallets/archive-cancel'):
                    if not session.user():raise ValueError('Select a family user first.')
                    queue=__import__('archive_queue').ArchiveQueue(sessions.nodes.hub)
                    if path.endswith('archive-cancel'):return self.json(queue.cancel(session.user_id,data.get('id')))
                    return self.json(queue.create(session.user_id,data.get('wallet_id'),data.get('sources')))
                if path=='/api/wallets/restore':
                    if not session.user():raise ValueError('Select a family user first.')
                    return self.json(__import__('wallet_lifecycle').request_restore(sessions.nodes.hub,session.user_id,data.get('request_hash'),data.get('confirmed'),node_id=data.get('node_id')))
                if path=='/api/wallets/retirement-cancel':
                    if not session.user():raise ValueError('Select a family user first.')
                    from wallet_retirement import cancel
                    return self.json(cancel(sessions.nodes.hub,session.user_id,data.get('request_hash'),data.get('confirmed')))
                if path=='/api/wallets/retire':
                    from wallet_retirement import propose
                    return self.json(propose(sessions.nodes.hub,session,data.get('wallet_id'),data.get('node_id'),data.get('confirmed')))
                if path=='/api/nodes/transfers/refresh-reviews':
                    if not session.user():raise ValueError('Select a family user first.')
                    return self.json(sessions.nodes.hub.transfers.refresh_reviews(data.get('transfer_ids'),data.get('confirmed')))
                if path=='/api/nodes/transfers/retry':
                    if not session.user():raise ValueError('Select a family user first.')
                    return self.json(sessions.nodes.hub.transfers.retry(data.get('transfer_id'),data.get('confirmed')))
                if path=='/api/nodes/rpc':
                    if not session.user():raise ValueError('Select a family user first.')
                    if not isinstance(data,dict) or not {'node_id','method'}<=set(data) or set(data)-{'node_id','method','params','wallet','timeout_seconds'}:raise ValueError('Invalid node RPC request.')
                    queued=sessions.nodes.rpc.queue(data['node_id'],data['method'],data.get('params',[]),data.get('wallet'),data.get('timeout_seconds',30),session.session_dir.name+':'+session.user_id)
                    session.record_activity('Nodes: queued '+queued['method']+' ('+queued['id']+').',session.user_id)
                    return self.json(queued,202)
                if path=='/api/presence/leave':
                    session.presence_connected=False
                    return self.json({'ok':True})
                if path=='/api/messages/send':
                    if not session.user():raise ValueError('Select a family user first.')
                    return self.json(WorkflowStore(session.preferences_path).send_message(session.user_id,data.get('user_id'),data.get('text')))
                if path=='/api/logout':
                    sessions.auth.release_login(session.token)
                    return self.json(session.select_user(None))
                if path=='/api/users/save':
                    target=data.get('id')
                    with sessions.account_profile_change(target):
                        store.save_user(data.get('name',''),data.get('colour','green'),target,data.get('revision'),gender=data.get('gender'),date_of_birth=data.get('date_of_birth'))
                    return self.json(session.family())
                if path in ('/api/users/delete','/api/config/reset'):
                    target=data.get('id')
                    if any(s.status in {'running','waiting'} and (path=='/api/config/reset' or s.user_id==target) for s in list(sessions.sessions.values())):raise ValueError('Cancel active jobs for affected users before deleting or resetting.')
                    if path=='/api/config/reset':store.reset(data.get('revision'))
                    else:
                        with sessions.account_profile_change(target):
                            if any(w['owner_id']==target for w in BuilderWorkspace(session.preferences_path).read()['workspaces'].values()):raise ValueError('Finish or cancel this user’s active builders before deleting the profile.')
                            store.delete_user(target,data.get('revision'))
                    sessions.auth.prune_users({u['id'] for u in store.snapshot()['users']})
                    WorkflowStore(session.preferences_path).prune_users([u['id'] for u in store.snapshot()['users']])
                    if path=='/api/config/reset':DescriptorStore(session.preferences_path).path.unlink(missing_ok=True)
                    for s in list(sessions.sessions.values()):
                        if s.user_id and not s.user():s.select_user(None)
                    return self.json(session.family())
                if path in ('/api/notifications/read','/api/notifications/delete'):
                    if not session.user():raise ValueError('Select a family user first.')
                    workflows=WorkflowStore(session.preferences_path)
                    if path.endswith('/delete') and str(data.get('id','')).startswith('node-conflict-'):raise ValueError('Resolve the node conflict to remove this notification.')
                    if path.endswith('/read'):sessions.nodes.notifications(session.user_id,read=True)
                    workflows.update_notifications(session.user_id,data.get('id') if path.endswith('/delete') else None)
                    return self.json(self.notices(session))
                if path=='/api/ownership/save':
                    if not session.user() or not session.inventory_ready:raise ValueError('Scan the current input files in Ownership first.')
                    store.save_ownership(data.get('rows'),data.get('revision'),session.inventory);session.confirm_transaction_refresh();return self.json(session.family())
                if path in ('/api/start',) and not session.user():raise ValueError('Select a family user first.')
                if path=='/api/clear':session.clear_slot(data['slot'])
                elif path=='/api/start':session.start(data,data.get('mode','cgt'))
                elif path=='/api/answer':session.answer(int(data['sequence']),data['answer'])
                elif path=='/api/cancel':session.cancel()
                elif path=='/api/close':sessions.close(session.token)
                else:return self.json({'error':'Not found'},404)
                return self.json({'ok':True})
            except (ValueError,KeyError,TypeError,FileNotFoundError) as exc:
                session.record_activity('Operation stopped: '+str(exc))
                return self.json({'error':str(exc)},400)
            except Exception as exc:return self.json({'error':str(exc)},500)
    class Server(ThreadingHTTPServer):
        daemon_threads=True
    class IPv6Server(Server):
        address_family=socket.AF_INET6
        def server_bind(self):
            self.socket.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,1)
            super().server_bind()
    listeners=[];v6_error=None
    if ipv6:
        try:listeners.append(IPv6Server(('::1',port),Handler))
        except OSError as exc:v6_error=exc
    selected_port=listeners[0].server_port if listeners else port
    if ipv4:
        try:listeners.append(Server(('127.0.0.1',selected_port),Handler))
        except OSError:
            for listener in listeners:listener.server_close()
            raise
    if not listeners:raise OSError('No requested loopback listener is available: '+str(v6_error))
    class ServerGroup:
        server_port=listeners[0].server_port
        has_ipv6=any(listener.address_family==socket.AF_INET6 for listener in listeners)
        has_ipv4=any(listener.address_family==socket.AF_INET for listener in listeners)
        listeners_started=False
        closed=False
        def __init__(self):self.reaper_stop=threading.Event();self.threads=[]
        def serve_forever(self):
            self.listeners_started=True
            for listener in listeners[1:]:
                thread=threading.Thread(target=listener.serve_forever,daemon=True);thread.start();self.threads.append(thread)
            listeners[0].serve_forever()
        def shutdown(self):
            if self.listeners_started:
                for listener in listeners:listener.shutdown()
        def server_close(self):
            if self.closed:return
            self.closed=True;self.reaper_stop.set()
            # The primary serve_forever has returned on CLI shutdown; stop
            # secondary listeners from this thread before closing their sockets.
            for listener,thread in zip(listeners[1:],self.threads):
                if thread.is_alive():listener.shutdown();thread.join(2)
            for listener in listeners:listener.server_close()
            bitaroo.close();discovery.close();fee_service.close();sessions.close_all()
    server=ServerGroup();bitaroo.start()
    def reap():
        while not server.reaper_stop.wait(60):
            sessions.expire()
            with sessions.nodes.diagnostic_log.lock:sessions.nodes.diagnostic_log.prune()
    threading.Thread(target=reap,daemon=True).start()
    return server,sessions


def main():
    parser=argparse.ArgumentParser(description='Run the headless Wallaby Dashboard Server')
    parser.add_argument('--agent-port',type=int,default=DEFAULT_AGENT_PORT,help='SSH loopback agent protocol port (default: 56443)')
    parser.add_argument('--no-browser',action='store_true',help=argparse.SUPPRESS);parser.add_argument('--port',type=int,default=38951,help='HTTP port (default: 38951; use 0 for an automatically selected port)')
    family=parser.add_mutually_exclusive_group()
    family.add_argument('--ipv4-only',action='store_true',help='Listen on IPv4 loopback only')
    family.add_argument('--ipv6-only',action='store_true',help='Listen on IPv6 loopback only')
    parser.add_argument('--state-dir',default=str(Path(os.environ.get('XDG_CACHE_HOME',Path.home()/'.cache'))/'wallaby-wallet-server'))
    parser.add_argument('--max-sessions',type=int,default=32,help='Maximum simultaneous client workspaces')
    parser.add_argument('--session-idle-hours',type=float,default=24,help='Expire disconnected idle workspaces after this interval')
    parser.add_argument('--config',default=str(ROOT/'config.cfg'),help='UTF-8 saved wallet names and ownership')
    parser.add_argument('--mobile-port',type=int,default=56444,help='SSH-loopback native mobile port (0 disables mobile connections)')
    parser.add_argument('--mobile-ssh-host-key',default='/etc/ssh/ssh_host_ed25519_key.pub',help='Local OpenSSH Ed25519 public host key for phone pairing')
    args=parser.parse_args()
    if not 0<=args.port<=65535 or not 0<=args.agent_port<=65535:parser.error('Ports must be from 0 to 65535')
    if args.port and args.port==args.agent_port:parser.error('Wallaby Dashboard and agent listeners need different ports')
    if not 0<=args.mobile_port<=65535:parser.error('Mobile port must be from 0 to 65535')
    if args.mobile_port and args.mobile_port in (args.port,args.agent_port):parser.error('Mobile, Desktop API and Agent listeners need different ports')
    if args.max_sessions<1 or args.session_idle_hours<=0:parser.error('Session limit and idle hours must be positive')
    server,sessions=create_server(args.state_dir,args.port,args.config,args.max_sessions,args.session_idle_hours*3600,ipv6=not args.ipv4_only,ipv4=not args.ipv6_only)
    try:agent=create_agent_server(sessions.nodes,args.agent_port,sessions.profile_gate,ipv6=not args.ipv4_only,ipv4=not args.ipv6_only)
    except OSError:
        server.server_close();raise
    agent.start()
    mobile=None
    if args.mobile_port:
        try:
            from mobile_transport import create_mobile_server
            mobile=create_mobile_server(sessions.mobile,'127.0.0.1',args.mobile_port,args.mobile_ssh_host_key,sessions.profile_gate)
        except (ValueError,OSError):
            agent.close();server.server_close();raise
    sessions.nodes.diagnostic_log.append('Service','Wallet Server '+LABEL+' listeners ready · pid='+str(os.getpid()))
    host='[::1]' if server.has_ipv6 else '127.0.0.1'
    url=f'http://{host}:{server.server_port}/'
    print(BRAND+' '+LABEL+' · '+str(ROOT),flush=True)
    print('Wallaby Wallet: '+url,flush=True)
    print(f'Wallaby Agent listener: loopback port {agent.server_port} (wallaby-agent JSON/HTTP v1 over SSH)',flush=True)
    if not server.has_ipv6 and not args.ipv4_only:print('IPv6 loopback is unavailable; using IPv4 loopback.',flush=True)
    def stop_service(signum,frame):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop_service)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        if mobile:mobile.shutdown();mobile.server_close()
        agent.close();server.server_close()

if __name__=='__main__':main()
