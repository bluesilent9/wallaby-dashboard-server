"""Account-scoped explicit Desktop preparation, Agent signatures and Send."""
import hashlib
import re
import time
from decimal import Decimal

from desktop_funding import FundingRefusal
from desktop_preparation import canonical, hex_string, integer, MAX_MONEY
from desktop_template_vault import VaultError, authenticated_account, fields
from password_auth import auth_lock
from workflow_diagnostics import event

PATH = '/api/client/v2/transaction-workflow'
SIGN = 'desktop_workflow_sign_v2'
TERMINAL_DECLINE = 'desktop_terminal_decline_v1'
SEND = 'desktop_workflow_send_v2'
AUTO_SEND = 'desktop_workflow_auto_send_v1'
RAW_BROADCAST = 'desktop_broadcast_raw_v1'
ORDINARY_BROADCAST = 'automatic_broadcast_v1'
ORDINARY_FINAL_HASH = 'desktop_automatic_final_hash'
AUTO_DELIVERY_SECONDS = 300
MAX_RAW_HEX = 768 * 1024
JOBS = 'desktop_workflows_v2'
CURSORS = 'desktop_v2_change_cursors'
MARKER = 'desktop_workflow_v2'
MAX_REQUEST = 256 * 1024
MAX_B64 = 384 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
MAX_JOBS = 24
MAX_HISTORY = 4096
RETAIN_SECONDS = 3600
LIFETIME = 1800
BINDING = {'intent_hash', 'transaction_hash'}


class WorkflowConflict(VaultError):
    def __init__(self, code, message):
        super().__init__(409, message)
        self.code = code


def hash_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def descriptor_id(value):
    match = re.fullmatch(r'\["descriptor","([0-9a-f]{64})"\]', value) if isinstance(value, str) and len(value)<100 else None
    if not match:
        raise ValueError('Choose a descriptor funding wallet.')
    return match[1]


def validate_intent(value):
    fields(value, {'request_id', 'network', 'max_fee_sats', 'edges'})
    if value['network']!='main' or not hex_string(value['request_id'],32):
        raise ValueError('Invalid transaction workflow identity or chain.')
    integer(value['max_fee_sats'],1,1_000_000)
    edges=value['edges']
    if not isinstance(edges,list) or not 1<=len(edges)<=256:
        raise ValueError('Supply 1–256 reviewed connections.')
    pairs=set()
    destinations=set()
    sources=set()
    combined_rate=Decimal(0)
    max_sources=set()
    has_fee=has_payment=False
    for edge in edges:
        fields(edge,{'from','to','script','amount_sats','fee_rate','max'})
        descriptor_id(edge['from'])
        target=edge['to']
        if not isinstance(target,str) or not 1<=len(target)<=256 or not target.isascii() or not target.isprintable():
            raise ValueError('Invalid receiving resource.')
        pair=edge['from'],target
        if pair in pairs or pair[0]==pair[1]:
            raise ValueError('Duplicate or self-directed connection.')
        pairs.add(pair)
        sources.add(pair[0])
        amount=integer(edge['amount_sats'],0,MAX_MONEY)
        maximum=edge['max']
        rate=edge['fee_rate']
        if type(maximum) is not bool or not isinstance(rate,str) or not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,8})?',rate):
            raise ValueError('Invalid fee contribution or maximum setting.')
        rate=Decimal(rate)
        if target=='network-fee':
            if edge['script'] is not None or amount or maximum or not 0<rate<=1000:
                raise ValueError('Invalid network fee connection.')
            has_fee=True
            combined_rate+=rate
        else:
            script=edge['script']
            if (rate or not isinstance(script,str) or not 4<=len(script)<=104 or len(script)%2
                    or not hex_string(script,len(script)) or maximum==bool(amount)):
                raise ValueError('Invalid reviewed payment or destination script.')
            if maximum:
                if pair[0] in max_sources:
                    raise ValueError('Only one maximum payment per wallet is supported.')
                max_sources.add(pair[0])
            payment_key=edge['from'],script
            if payment_key in destinations or edge['fee_rate']!='0':
                raise ValueError('Duplicate source and destination script or nonzero payment fee.')
            destinations.add(payment_key)
            has_payment=True
    if not has_fee or not has_payment or len(sources)>16 or len(destinations)>128 or combined_rate>1000:
        raise ValueError('Review payments and fees for no more than 16 funding wallets.')
    return sources


def planning_catalog(session,intent):
    """Build only the operational catalogue. Never load the browser workspace."""
    from address_book import shared_address_book, valid_address
    from address_destinations import AddressDestinations
    from builder_destinations import Destinations
    from descriptor_store import DescriptorStore
    from ownership import canonical_snapshot
    from preferences import FamilyStore,MissingOwnership,resource_id
    from vendor.embit.script import address_to_scriptpubkey
    from wallet_lifecycle import extinct_ids

    sources=validate_intent(intent)
    config=session.preferences_path
    family=FamilyStore(config).snapshot()
    try:
        own={r['id']:r for r in canonical_snapshot(config,family)['ownership']}
    except MissingOwnership:
        raise FundingRefusal('review_ownership_required') from None
    users={u['id'] for u in family['users']}
    extinct=extinct_ids(config)
    active={resource_id('descriptor',w['id']) for w in DescriptorStore(config).read()['wallets']
            if not w.get('extinct') and w['id'] not in extinct}
    owners={}
    for source in sources:
        row=own.get(source,{})
        if (source not in active or row.get('kind')!='descriptor' or not row.get('confirmed')
                or row.get('external') or row.get('owner_id') not in users):
            raise FundingRefusal('review_ownership_required')
        owners[source]=row['owner_id']
    book=AddressDestinations(config).overlay(shared_address_book(family,
        getattr(session,'address_book',None) or family.get('ownership_runs',{}).get(session.user_id,{}).get('address_book')))
    entries={e['id']:e for e in (book or {}).get('entries',[])}
    targets={e['to'] for e in intent['edges'] if e['to']!='network-fee'}
    required=sources|targets
    reservations=Destinations(config)
    try:
        bases=required|{reservations.get(t)['base'] for t in targets if t.startswith('receive-')}
    except (ValueError, KeyError, TypeError):
        raise FundingRefusal('review_destination_changed') from None
    wallets=[]
    for rid in sorted(bases):
        entry=entries.get(rid,{})
        kind='descriptor' if rid in active else entry.get('kind')
        if kind not in ('wallet','bitaroo','descriptor') or kind=='descriptor' and rid not in active:
            continue
        address=next((r['address'] for r in entry.get('addresses',[]) if valid_address(r.get('address'))),None) if entry.get('status')=='available' else None
        wallets.append({'id':rid,'kind':kind,'name':'Selected wallet','address':address,
                        'can_receive':bool(address),'can_send':rid in sources})
    try:
        catalog=reservations.enrich({'wallets':wallets},required,session.node_registry.hub,require_policy=True)
    except (ValueError, KeyError, TypeError):
        raise FundingRefusal('review_destination_changed') from None
    final={w['id']:w for w in catalog['wallets']}
    for edge in intent['edges']:
        if edge['to']=='network-fee':
            continue
        entry=final.get(edge['to'],{})
        try:
            if entry.get('can_receive') and address_to_scriptpubkey(entry['address']).data.hex()==edge['script']:
                continue
        except (ValueError, KeyError, TypeError):
            pass
        raise FundingRefusal('review_destination_changed')
    return catalog,owners


def prepare(session,intent,cursors):
    from signed_psbt import decode,utxos
    from unsigned_psbt import construct

    catalog,owners=planning_catalog(session,intent)
    edges=[{k:(str(v) if k=='amount_sats' else v) for k,v in edge.items() if k!='script'}
           for edge in intent['edges']]
    result=construct(session,catalog,edges,cursors,desktop=True)
    encoded=result['psbt']
    if len(encoded)>MAX_B64:
        raise ValueError('The prepared transaction exceeds the Desktop size limit.')
    decoded=decode(encoded.encode())
    spent=utxos(decoded)
    permitted={'p2pkh','p2sh','p2wpkh','p2wsh','p2tr'}
    if any(o.script_pubkey.script_type() not in permitted for o in spent+decoded['tx'].vout):
        raise ValueError('A selected input or output type is unsupported by the Desktop verifier.')
    estimate=result['estimate']
    fee=int(estimate['total_fee_sats'])
    tx=decoded['tx']
    if (sum(x.value for x in spent)-sum(x.value for x in tx.vout)!=fee
            or not 0<fee<=intent['max_fee_sats'] or fee>1000*len(tx.serialize())):
        raise ValueError('The prepared fee exceeds the reviewed limits.')
    maxima={e['from'] for e in intent['edges'] if e['max']}
    if set(owners)-maxima!={o['wallet_id'] for o in result['change']}:
        raise ValueError('A fixed payment has no change. Use maximum or adjust the reviewed amount.')
    fee_wallets={e['from'] for e in intent['edges'] if e['to']=='network-fee'}
    resolved={'edges':[{**original,'amount_sats':int(resolved['amount_sats'])}
                       for original,resolved in zip(intent['edges'],result['edges'],strict=True)],
              'input_wallets':result['input_wallets'],
              'change':[{**entry,'sats':int(entry['sats'])} for entry in result['change']],
              'fee_sats':fee,'wallet_fees_sats':{k:int(v) for k,v in estimate['wallet_fees_sats'].items() if k in fee_wallets},
              'vbytes':estimate['vbytes'],'output_policies':result['output_policies']}
    if set(resolved['input_wallets'])!=set(owners):
        raise ValueError('Funding inputs do not match the reviewed wallet roles.')
    return {'intent':intent,'resolved':resolved,'owners':owners,'psbt':encoded,
            'transaction_hash':hash_bytes(decoded['global'][b'\x00']),
            'outpoints':result['outpoints'],'proofs':{},'routes':[]}


def live_signers(hub,wallet):
    from agent_transactions import eligible
    return [n for n in eligible(hub,wallet,capability=SIGN,display=True)
            if 'partial_signing' in hub.caps.get(n['id'],set())]


def automatic_broadcast_ready(chain,rpc_methods,*,ordinary=False):
    states=('ready','downloading') if ordinary else ('ready',)
    return (chain.get('state') in states and chain.get('chain')=='main'
            and 'getrawtransaction' in rpc_methods)


def automatic_broadcast_request(request):
    return request['kind']==RAW_BROADCAST or ORDINARY_FINAL_HASH in request


def live_broadcasters(hub,row,capability=SEND):
    """List eligible nodes and retain automatic transport choice internally."""
    from preferences import resource_id
    automatic=capability==AUTO_SEND
    required=set(row['owners'])
    result=[]
    for node in hub.registry.presence()['nodes']:
        ident=node['id']
        chain=node.get('blockchain',{})
        if not node.get('rpc_ready'):
            continue
        if automatic:
            if not node.get('connected'):
                continue
            raw_ready=automatic_broadcast_ready(chain,node.get('rpc_methods',[]))
        else:
            raw_ready=chain.get('state')=='ready'
        caps=hub.caps.get(ident,set())
        inventory=hub.inventories.get(ident,{})
        loaded=set()
        if capability in caps and (inventory.get('complete') or inventory.get('loaded_complete')):
            loaded={resource_id('descriptor',w['id']) for w in inventory.get('wallets',[])
                    if w.get('id') and not w.get('signing_only') and not w.get('extinct') and not w.get('scanning')}
        route={'node_id':ident,'hostname':node['hostname']}
        if raw_ready and capability in caps and required<=loaded:
            if automatic:
                route['transport']=AUTO_SEND
            result.append(route)
        elif (automatic and ORDINARY_BROADCAST in caps and
              automatic_broadcast_ready(chain,node.get('rpc_methods',[]),ordinary=True)):
            result.append({**route,'transport':ORDINARY_BROADCAST})
    return result[:64]


def indices(row,wallet):
    return [i for i,uid in enumerate(row['resolved']['input_wallets']) if uid==wallet]


def progress(row,wallet):
    from multisig_psbt import progress as validated_progress
    return validated_progress(row['psbt'],row['proofs'],indices(row,wallet))


def broadcast_view(row,requests):
    broadcast=row.get('broadcast')
    if not broadcast or broadcast['state']!='pending' or 'deliver_by' not in broadcast:
        return broadcast
    request=requests.get(broadcast['request_hash'])
    if request is not None and not request.get('delivered') and time.time()>=broadcast['deliver_by']:
        return {**broadcast,'state':'error'}
    return broadcast


def workflow_state(row,broadcast):
    return ('cancelled' if row.get('cancelled') else
           {'pending':'broadcast_pending','complete':'broadcast','denied':'broadcast_refused','error':'broadcast_refused'}[broadcast['state']] if broadcast else
           'signed' if row.get('signed_psbt') else 'signing' if row['routes'] else 'prepared')


def snapshot(hub,row,requests):
    broadcast=broadcast_view(row,requests)
    state=workflow_state(row,broadcast)
    requirements=[]
    for wallet,owner in sorted(row['owners'].items()):
        result=progress(row,wallet)
        routes=[requests[r] for r in row['routes'] if r in requests and requests[r]['wallet_id']==wallet]
        prior={r['signer_id'] for r in routes}
        candidates=[]
        if (not result['complete'] and not broadcast and not row.get('cancelled')
                and not row.get('cancel_requested') and time.time()<row['expires']
                and not any(r['state']=='pending' for r in routes)):
            candidates=[{'node_id':n['id'],'signer_id':n['signer_id'],'hostname':n['hostname']}
                        for n in live_signers(hub,wallet) if n['signer_id'] not in prior][:64]
        requirements.append(dict(result,wallet_id=wallet,owner_id=owner,signers=candidates,
                                 requests=[{k:r[k] for k in ('node_id','signer_id','state')} for r in routes]))
    return {'version':2,'server_id':row['server_id'],'request_id':row['intent']['request_id'],
            'intent_hash':row['intent_hash'],'transaction_hash':row['transaction_hash'],'state':state,
            'psbt':row['psbt'],'resolved':row['resolved'],'requirements':requirements,
            'proofs':row['proofs'],'signed_psbt':row.get('signed_psbt'),
            'signed_transaction':row.get('signed_transaction'),
            'broadcast_nodes':live_broadcasters(hub,row) if state=='signed' and not row.get('cancel_requested') else [],
            'broadcast':None if not broadcast else {k:broadcast[k] for k in ('node_id','state','txid')}}


def same_owners(config,row):
    from ownership import canonical_snapshot
    from preferences import FamilyStore
    from wallet_lifecycle import extinct_ids
    extinct=extinct_ids(config)
    current={r['id']:r for r in canonical_snapshot(config,FamilyStore(config).snapshot())['ownership']}
    return all(descriptor_id(wallet) not in extinct and current.get(wallet,{}).get('owner_id')==owner and current[wallet].get('confirmed')
               and not current[wallet].get('external') for wallet,owner in row['owners'].items())


def binding(row,wallet=None,final_hash=None):
    return {'version':2,'request_id':row['intent']['request_id'],'intent_hash':row['intent_hash'],
            'transaction_hash':row['transaction_hash'],'intent':row['intent'],'resolved':row['resolved'],
            'wallet_id':wallet,'final_hash':final_hash}


def has_possible_approval(row, requests):
    """A transport handoff can outlive a Server restart or missing receipt."""
    if (row.get('reservation_uncertain') or row.get('proofs') or row.get('signed_psbt')
            or row.get('signed_transaction') or row.get('broadcast')):
        return True
    for key in row['routes']:
        route=requests.get(key)
        if route and route.get('terminal_unattempted') is True and route['state']=='denied':
            continue
        if route is None or route.get('delivered') or route['state'] not in ('pending','error','cancelled'):
            return True
    return False


def close_review(row, requests, finished_at):
    row.update(cancelled=True, finished_at=finished_at)
    for key in row['routes']:
        if requests[key]['state']!='denied':
            requests[key]['state']='cancelled'


def close_expired_undelivered_reviews(state, now):
    """Release reservations only if no approval was ever handed to an Agent."""
    requests=state['requests']
    for row in state.get(JOBS,{}).values():
        if (not row.get('cancelled') and not row.get('compacted') and row['expires']<=now
                and not has_possible_approval(row,requests)):
            close_review(row,requests,row['expires'])


def replace_matching_previews(state, account_scope, intent, now):
    """The same account explicitly prepared the same unsigned payment again."""
    terms={k:v for k,v in intent.items() if k!='request_id'}
    for key,row in state.get(JOBS,{}).items():
        if (key.startswith(account_scope) and not row.get('cancelled') and not row.get('compacted')
                and not row['routes'] and not has_possible_approval(row,state['requests'])
                and {k:v for k,v in row['intent'].items() if k!='request_id'}==terms):
            close_review(row,state['requests'],now)


def cancel_review(state,row):
    if row.get('broadcast') or row.get('signed_psbt') or row.get('signed_transaction'):
        raise WorkflowConflict('cancel_unavailable','A signed or submitted transaction cannot be cancelled here.')
    requests=state['requests']
    if has_possible_approval(row,requests):
        # Commit this request to stop delivery, even when the reply is a conflict.
        row['cancel_requested']=True
        return False
    if not row.get('cancelled'):
        if not row['routes']:
            current=state.setdefault(CURSORS,{})
            for key,(previous,reserved) in row.get('change_cursors',{}).items():
                if current.get(key)==reserved:
                    current[key]=previous
        close_review(row,requests,time.time())
    return True


def storage_slot(state, *, compact=False):
    """Free capacity only for settled workflows and keep their replay binding."""
    rows=state.get(JOBS,{})
    if len(rows)>=MAX_HISTORY:
        return False
    full=[(key,row) for key,row in rows.items() if not row.get('compacted')]
    if len(full)<MAX_JOBS:
        return True
    old=[(key,row) for key,row in full if row.get('finished_at',float('inf'))<time.time()-RETAIN_SECONDS
         and ((row.get('broadcast') or {}).get('state')=='complete'
              or row.get('cancelled') and not has_possible_approval(row,state['requests']))]
    if not old:
        return False
    if compact:
        key,row=min(old,key=lambda item:item[1]['finished_at'])
        requests=state['requests']
        for ident in row['routes']+([row['broadcast']['request_hash']] if row.get('broadcast') else []):
            if ident in requests:
                requests[ident].pop('proposal',None)
                requests[ident]['compacted']=True
        rows[key]={'compacted':True,'intent_hash':row['intent_hash']}
    return True


def request(hub,auth,session,token,path,value,trace=None):
    started=time.monotonic()
    tail=path.removeprefix(PATH)
    parts=tail[1:].split('/') if tail.startswith('/') else []
    if not tail and value is not None:
        if trace is not None and hex_string(value.get('request_id'),32):
            trace(value['request_id'])
        try:
            validate_intent(value)
        except (ValueError, KeyError, TypeError):
            raise FundingRefusal('review_invalid') from None
        action='prepare'
        ident=value['request_id']
        intent_hash=hash_bytes(canonical(value))
    elif len(parts) in (1,2) and hex_string(parts[0],32):
        ident=parts[0]
        if value is None:
            action='status' if len(parts)==1 else parts[1] if parts[1]=='automatic-broadcast-nodes' else ''
        else:
            action=parts[1] if len(parts)==2 else ''
        allowed={'sign':{'wallet_id','node_id','signer_id'},'send':{'node_id','final_hash'},
                 'send-automatic':{'node_id','final_hash'},'cancel':set(),'cancel-unconfirmed':set()}
        if action not in ('status','automatic-broadcast-nodes') or value is not None:
            if action not in allowed:
                raise VaultError(404,'Unknown Desktop transaction workflow operation.')
            fields(value,{'intent_hash'} if action=='cancel-unconfirmed' else BINDING|allowed[action])
            for key,field in value.items():
                if key=='wallet_id':
                    descriptor_id(field)
                elif not hex_string(field,32 if key=='node_id' else 64):
                    raise ValueError('Invalid transaction workflow binding.')
    else:
        raise VaultError(404,'Unknown Desktop transaction workflow operation.')

    def account():
        try:
            return authenticated_account(auth,session,token)
        except VaultError as exc:
            if exc.status!=409:
                raise
            raise WorkflowConflict('credentials_changed','The account credential changed. Sign in again.') from None

    with auth.lock,auth_lock(auth.path):
        uid,_,_,auth_state,credential=account()
        server_id=auth_state['server_id']
    account_scope=f'{server_id}:{uid}:'
    scope=account_scope+ident
    if trace is not None and action!='prepare':
        trace(ident)

    def check_login():
        if account()[4]!=credential:
            raise WorkflowConflict('credentials_changed','The account credential changed. Sign in again.')

    def lookup(state):
        row=state.get(JOBS,{}).get(scope)
        if row and row.get('deleted'):
            raise VaultError(410,'The Desktop transaction attempt was deleted.')
        if action=='prepare':
            if row and row['intent_hash']!=intent_hash:
                raise WorkflowConflict('review_id_conflict','This review ID already belongs to another transaction.')
        elif action=='cancel-unconfirmed':
            if row and row['intent_hash']!=value['intent_hash']:
                raise WorkflowConflict('binding_changed','The pinned transaction intent changed.')
            if not row or row.get('cancelled_before_prepare'):
                return row
        elif not row:
            raise VaultError(404,'Desktop transaction workflow not found.')
        if row and row.get('compacted'):
            raise VaultError(410,'The closed Desktop workflow has been retired and cannot be replayed.')
        if action not in ('prepare','cancel-unconfirmed') and value is not None and any(value[k]!=row[k] for k in BINDING):
            raise WorkflowConflict('binding_changed','The pinned transaction binding changed.')
        return row

    state=hub.read()
    row=lookup(state)
    if action in ('status','automatic-broadcast-nodes') or action=='prepare' and row:
        with auth.lock,auth_lock(auth.path):
            check_login()
            state=hub.read()
            row=lookup(state)
        if action=='automatic-broadcast-nodes':
            ready=(row.get('signed_transaction') and not row.get('broadcast') and not row.get('cancelled')
                   and not row.get('cancel_requested') and same_owners(session.preferences_path,row))
            routes=live_broadcasters(hub,row,AUTO_SEND) if ready else []
            return {'version':1,'nodes':[{key:route[key] for key in ('node_id','hostname')}
                                         for route in routes]}
        if action=='prepare':
            event(hub.registry.diagnostic_log,'prepare_retry',workflow=ident,started=started)
        return snapshot(hub,row,state['requests'])

    if action=='prepare':
        now=time.time()
        close_expired_undelivered_reviews(state,now)
        replace_matching_previews(state,account_scope,value,now)
        if not storage_slot(state):
            raise WorkflowConflict('workflow_capacity','Desktop workflow history is full. Finish or cancel an outstanding review.')
        base=dict(state.get(CURSORS,{}))
        cursors=dict(base)
        try:
            prepared=prepare(session,value,cursors)
        except FundingRefusal:
            raise
        except ValueError:
            raise FundingRefusal('funding_plan_invalid') from None
        changed={k:v for k,v in cursors.items() if v!=base.get(k,0)}
    destination=None
    if action=='sign':
        destination=next((n for n in live_signers(hub,value['wallet_id'])
                          if n['id']==value['node_id'] and n['signer_id']==value['signer_id']),None)
        if destination and (destination.get('archive_id') or destination.get('needs_verification')):
            from disc_signers import verify_selection
            try:
                verify_selection(hub,destination['id'],destination['wallet'],destination.get('archive_id'))
            except ValueError:
                raise WorkflowConflict('signer_unavailable','The selected signer could not be verified. Refresh eligible signing nodes.') from None
    broadcaster=None
    if action in ('send','send-automatic') and not row.get('broadcast'):
        nodes=live_broadcasters(hub,row,AUTO_SEND) if action=='send-automatic' else live_broadcasters(hub,row)
        broadcaster=next((node for node in nodes if node['node_id']==value['node_id']),None)

    cancellation_safe=True
    route=None
    with auth.lock,auth_lock(auth.path):
        check_login()
        with hub.edit() as state:
            rows=state.setdefault(JOBS,{})
            requests=state['requests']
            row=lookup(state)
            if action=='prepare' and not row:
                now=time.time()
                close_expired_undelivered_reviews(state,now)
                replace_matching_previews(state,account_scope,value,now)
                if not storage_slot(state,compact=True):
                    raise WorkflowConflict('workflow_capacity','Desktop workflow history is full. Finish or cancel an outstanding review.')
                if not same_owners(session.preferences_path,prepared):
                    raise WorkflowConflict('ownership_changed','Funding wallet ownership changed. Review the ownership assignments and prepare again.')
                live_cursors=state.setdefault(CURSORS,{})
                if any(live_cursors.get(k,0)!=base.get(k,0) for k in changed):
                    raise WorkflowConflict('change_cursor_conflict','A change script was reserved concurrently. Review the payment again.')
                points={tuple(p) for p in prepared['outpoints']}
                overlapping=[old for old in rows.values() if not old.get('compacted')
                             and points.intersection(tuple(p) for p in old['outpoints'])]
                if any((old.get('cancel_requested') or old.get('cancelled')
                        or (old.get('broadcast') or {}).get('state') in ('denied','error'))
                       and has_possible_approval(old,requests) for old in overlapping):
                    raise WorkflowConflict('inputs_held_for_approval','An earlier approval may have reached a node. These inputs stay reserved until its outcome can be established.')
                if any(not old.get('cancelled') for old in overlapping):
                    raise WorkflowConflict('inputs_reserved','Another Desktop review is using these inputs. Finish or cancel that review before preparing another payment from them.')
                live_cursors.update(changed)
                row=rows[scope]={**prepared,'server_id':server_id,'intent_hash':intent_hash,'expires':time.time()+LIFETIME,
                                 'change_cursors':{k:[base.get(k,0),v] for k,v in changed.items()}}
            elif action in ('cancel','cancel-unconfirmed'):
                if row is None:
                    if len(rows)>=MAX_HISTORY:
                        raise WorkflowConflict('workflow_capacity','Desktop workflow history is full. The cancellation could not be recorded.')
                    rows[scope]=dict(compacted=True,cancelled_before_prepare=True,intent_hash=value['intent_hash'])
                elif not row.get('cancelled_before_prepare'):
                    cancellation_safe=cancel_review(state,row)
            elif action=='sign':
                route=queue_sign(hub,session,row,scope,requests,value,destination)
            elif action in ('send','send-automatic'):
                route=queue_send(hub,session,row,scope,requests,value,broadcaster,
                                 automatic=action=='send-automatic')
    if route:
        approval,outcome=route
        event(hub.registry.diagnostic_log,outcome,workflow=ident,approval=approval,
              node=value['node_id'],started=started)
    if not cancellation_safe:
        raise WorkflowConflict('cancellation_uncertain','An earlier signing approval may have reached a node. New requests are stopped, but these inputs stay reserved.')
    if action=='cancel-unconfirmed':
        return {'state':'cancelled','request_id':ident,'intent_hash':value['intent_hash']}
    return snapshot(hub,row,requests)


def queue_sign(hub,session,row,scope,requests,value,destination):
    from agent_hub import digest
    wallet=value['wallet_id']
    if row.get('cancel_requested'):
        raise WorkflowConflict('cancellation_uncertain','This review is on hold while an earlier signing approval is unresolved.')
    if wallet not in row['owners'] or row.get('cancelled') or row.get('broadcast'):
        raise WorkflowConflict('funding_requirement_unavailable','This funding requirement is unavailable. Refresh signing status.')
    for key in row['routes']:
        prior=requests[key]
        if prior['wallet_id']!=wallet:
            continue
        if prior['signer_id']==value['signer_id']:
            if prior['node_id']!=value['node_id']:
                raise WorkflowConflict('signer_route_conflict','A signing request cannot change nodes.')
            return key,'sign_retry'
        if prior['state']=='pending':
            raise WorkflowConflict('approval_pending','A signing request is already pending for this wallet. Refresh the review to check its status.')
    if row.get('signed_psbt') or progress(row,wallet)['complete']:
        raise WorkflowConflict('signatures_complete','This wallet already has enough verified signatures. Refresh signing status.')
    if time.time()>=row['expires']:
        raise WorkflowConflict('review_expired','This review has expired. Check any previous signing requests before preparing again.')
    if not same_owners(session.preferences_path,row):
        raise WorkflowConflict('ownership_changed','Funding wallet ownership changed. Review the ownership assignments and prepare again.')
    if not destination:
        raise WorkflowConflict('signer_unavailable','The selected signer is no longer eligible. Refresh eligible signing nodes.')
    proposal={'kind':'sign_psbt_partial','request_id':digest({
        'scope':scope,'wallet':wallet,'node':destination['id'],'signer':destination['signer_id']}),
        'chain':'main','wallet':destination['wallet'],'psbt':row['psbt'],
        'desktop_workflow':binding(row,wallet)}
    ident=digest(proposal)
    requests[ident]={'kind':proposal['kind'],'node_id':destination['id'],'signer_id':destination['signer_id'],
                     MARKER:scope,'wallet_id':wallet,'proposal':proposal,'state':'pending','created_utc':hub.utc()}
    row['routes'].append(ident)
    return ident,'sign_queued'


def queue_send(hub,session,row,scope,requests,value,broadcaster,*,automatic=False):
    from agent_hub import digest
    if row.get('cancel_requested'):
        raise WorkflowConflict('cancellation_uncertain','This review is on hold while an earlier signing approval is unresolved.')
    tx=row.get('signed_transaction')
    if (not tx or row.get('cancelled') or value['final_hash']!=hash_bytes(bytes.fromhex(tx))):
        raise WorkflowConflict('send_not_ready','Send requires a complete transaction with the reviewed exact bytes.')
    if row.get('broadcast'):
        if row['broadcast']['node_id']!=value['node_id']:
            raise WorkflowConflict('broadcast_route_conflict','Send is already bound to a different node.')
        if automatic != ('deliver_by' in row['broadcast']):
            raise WorkflowConflict('broadcast_mode_conflict','Send is already queued with a different broadcast protocol. Check its status.')
        return row['broadcast']['request_hash'],'broadcast_retry'
    if not same_owners(session.preferences_path,row):
        raise WorkflowConflict('ownership_changed','Funding wallet ownership changed. Review the ownership assignments.')
    if not broadcaster:
        raise WorkflowConflict('broadcaster_unavailable','The selected broadcast node is unavailable. Refresh eligible broadcast nodes.')
    from signed_psbt import decode, final_transaction
    signed=final_transaction(row['signed_psbt'])
    if (signed.serialize().hex()!=tx or automatic and
            hash_bytes(decode(row['signed_psbt'].encode())['global'][b'\x00'])!=row['transaction_hash']):
        raise WorkflowConflict('binding_changed','Final signatures do not match the pinned transaction.')
    transport=broadcaster['transport'] if automatic else SEND
    raw=transport==AUTO_SEND
    ordinary=transport==ORDINARY_BROADCAST
    if automatic and not (raw or ordinary):
        raise WorkflowConflict('broadcaster_unavailable','The selected broadcast transport is unavailable.')
    txid=signed.txid().hex()
    proposal={'kind':RAW_BROADCAST if raw else 'broadcast_transaction',
              'request_id':digest({'scope':scope,'final':value['final_hash'],'node':value['node_id']}),
              'chain':'main','txid':txid}
    if automatic and len(tx)>MAX_RAW_HEX:
        raise WorkflowConflict('broadcast_size_limit','The finalized transaction exceeds the automatic Send size limit.')
    if not ordinary:
        proposal['desktop_workflow']=binding(row,final_hash=value['final_hash'])
    if raw:
        proposal.update(raw_tx=tx,node_id=value['node_id'])
    else:
        proposal['psbt']=row['signed_psbt']
    ident=digest(proposal)
    requests[ident]={'kind':proposal['kind'],'node_id':value['node_id'],MARKER:scope,
                     'proposal':proposal,'state':'pending','txid':txid,'created_utc':hub.utc()}
    if ordinary:
        requests[ident][ORDINARY_FINAL_HASH]=value['final_hash']
    row['broadcast']={'node_id':value['node_id'],'state':'pending','txid':None,'request_hash':ident}
    if automatic:
        row['broadcast']['deliver_by']=time.time()+AUTO_DELIVERY_SECONDS
    return ident,'broadcast_queued'


def accept_result(state,node,kind,payload,*,terminal_device=None):
    from multisig_psbt import validate_partial
    from signed_psbt import combine,decode,final_transaction,utxos
    if not isinstance(payload,dict) or not isinstance(payload.get('request_hash'),str):
        raise ValueError('Invalid Desktop workflow result.')
    req=state['requests'].get(payload['request_hash'])
    broadcast=kind=='broadcast_result'
    expected=('broadcast_transaction',RAW_BROADCAST) if broadcast else ('sign_psbt_partial',)
    if not req or req.get('kind') not in expected or req['node_id']!=node or MARKER not in req:
        raise ValueError('Unsolicited Desktop workflow result.')
    row=state.get(JOBS,{}).get(req[MARKER])
    if not row or row.get('compacted') or row.get('cancelled') or req['state']!='pending':
        return
    if req.get('delivered') is not True:
        raise ValueError('No Desktop request was delivered on this route.')
    ident=payload['request_hash']
    status=payload.get('status')
    if ident not in row['routes'] and (row.get('broadcast') or {}).get('request_hash')!=ident:
        raise ValueError('Desktop workflow result does not match the pinned route.')
    failure_fields={'request_hash','status','message'}
    if automatic_broadcast_request(req) and 'txid' in payload:
        if payload['txid']!=req['txid']:
            raise ValueError('Automatic Send result does not match its pinned transaction.')
        failure_fields.add('txid')
    if 'terminal_unattempted' in payload:
        if (broadcast or status!='denied' or payload['terminal_unattempted'] is not True
                or not terminal_device or req.get('terminal_decline_device')!=terminal_device
                or set(payload)-failure_fields-{'terminal_unattempted'}):
            raise ValueError('No terminal signing denial proof for the pinned device.')
        req.update(state='denied',terminal_unattempted=True)
        return
    if status in ('denied','error') and set(payload)<=failure_fields:
        req['state']=status
        if broadcast:
            row['broadcast']['state']=status
            if status=='denied':row['finished_at']=time.time()
        return
    if broadcast:
        fields(payload,{'request_hash','status','txid'})
        if status!='broadcast' or payload['txid']!=req['txid']:
            raise ValueError('The broadcast receipt differs from the authorised transaction.')
        # AgentHub independently checks the selected node's full transaction
        # before accepting this result in its receipt transaction.
        row['broadcast'].update(state='complete',txid=payload['txid'])
        row['finished_at']=time.time()
        req['state']='complete'
        return
    fields(payload,{'request_hash','status','psbt'})
    if status!='signed' or not isinstance(payload['psbt'],str) or len(payload['psbt'])>MAX_B64+16_384:
        raise ValueError('Invalid Desktop partial PSBT.')
    wallet=req['wallet_id']
    assigned=indices(row,wallet)
    base=decode(row['psbt'].encode())
    candidate=decode(payload['psbt'].encode())
    if candidate['global'][b'\x00']!=base['global'][b'\x00']:
        raise ValueError('The signer changed the pinned transaction.')
    spent=utxos(base)
    for i,scope in enumerate(candidate['inputs']):
        if b'\x01' in scope and scope[b'\x01']!=spent[i].serialize():
            raise ValueError('The signer changed a previous output.')
        if b'\x00' in scope:
            from vendor.embit.transaction import Transaction
            previous=Transaction.parse(scope[b'\x00'])
            point=base['tx'].vin[i]
            if previous.txid()!=point.txid or point.vout>=len(previous.vout) or previous.vout[point.vout].serialize()!=spent[i].serialize():
                raise ValueError('The signer changed a previous transaction.')
        if i not in assigned and any(k[0] in (2,7,8,19,20) for k in scope):
            raise ValueError('A signing result includes inputs outside its routed wallet.')
    proofs,new=validate_partial(row['psbt'],payload['psbt'].encode(),assigned,row['proofs'])
    if not new:
        raise ValueError('No new verified signatures for this routed wallet.')
    row['proofs'].update(proofs)
    req['state']='complete'
    if all(progress(row,uid)['complete'] for uid in row['owners']):
        final=combine(row['psbt'],{uid:{'proofs':row['proofs']} for uid in row['owners']},
                      row['resolved']['input_wallets'])
        transaction=final_transaction(final)
        if decode(final.encode())['global'][b'\x00']!=base['global'][b'\x00']:
            raise ValueError('Final transaction differs from the pinned unsigned bytes.')
        row.update(signed_psbt=final,signed_transaction=transaction.serialize().hex())

def deliverable(hub,state,request,caps):
    row=state.get(JOBS,{}).get(request[MARKER])
    if not row or row.get('cancelled') or row.get('cancel_requested'):
        return False
    sign=request['kind']=='sign_psbt_partial'
    ordinary=ORDINARY_FINAL_HASH in request
    raw=request['kind']==RAW_BROADCAST
    automatic=automatic_broadcast_request(request)
    required={SIGN,'partial_signing'} if sign else {ORDINARY_BROADCAST if ordinary else AUTO_SEND if raw else SEND}
    if not required<=set(caps) or automatic and request.get('delivered'):
        return False
    if not request.get('delivered') and (
            sign and time.time()>=row['expires']
            or automatic and time.time()>=row['broadcast']['deliver_by']
            or not same_owners(hub.config,row)):
        request['state']='error'
        if not sign:
            row['broadcast']['state']='error'
        return False
    return True
