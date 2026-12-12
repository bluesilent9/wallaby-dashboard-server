"""Explicit Desktop preparation and an independent, pinned Agent approval flow."""
import hashlib
import json
import re
import time

from desktop_template_vault import VaultError, authenticated_account, fields
from password_auth import auth_lock
from vendor.embit.script import Script
from vendor.embit.transaction import Transaction

PATH = '/api/client/v1/transaction-preparation'
MAX_REQUEST = 16_384
MAX_PSBT = 512_000
MAX_MONEY = 2_100_000_000_000_000
SIGN_WINDOW = 900
ALLOWED_OUTPUTS = {'p2wpkh', 'p2pkh'}
BINDING_FIELDS = {'intent_hash', 'transaction_hash'}


def hex_string(value, length):
    return isinstance(value, str) and len(value) == length and re.fullmatch('[0-9a-f]+', value)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Invalid transaction integer.')
    return value


def script_hex(value, kinds):
    if not isinstance(value, str) or len(value) not in (44, 50) or not hex_string(value, len(value)):
        raise ValueError('Invalid output script.')
    script = Script(bytes.fromhex(value))
    if script.script_type() not in kinds:
        raise ValueError('Unsupported output script.')
    return script


def validate(value):
    from preferences import resource_id
    fields(value, {'request_id', 'network', 'wallet_id', 'inputs', 'payments', 'change', 'fee_sats'})
    if value['network'] != 'main' or not hex_string(value['request_id'], 32):
        raise ValueError('Invalid preparation identity or network.')
    uid = value['wallet_id']
    match = re.fullmatch(r'\["descriptor","([0-9a-f]{64})"\]', uid) if isinstance(uid, str) and len(uid)<128 else None
    if not match or uid != resource_id('descriptor', match[1]):
        raise ValueError('Supply a canonical sending wallet.')
    integer(value['fee_sats'],1,1_000_000)
    automatic=value['inputs'] is None and value['change']=='auto'
    if value['inputs'] is None and not automatic or value['change']=='auto' and not automatic:
        raise ValueError('Automatic selection requires null inputs and auto change.')
    for name in ('inputs','payments'):
        if name=='inputs' and automatic:continue
        if not isinstance(value[name],list) or not 1<=len(value[name])<=32:
            raise ValueError('Supply 1–32 inputs and payment outputs.')
    outpoints=set()
    for item in value['inputs'] or []:
        fields(item, {'txid','vout'})
        if not hex_string(item['txid'],64):
            raise ValueError('Invalid outpoint transaction ID.')
        point=item['txid'],integer(item['vout'],0,2**32-1)
        if point in outpoints:
            raise ValueError('Duplicate input.')
        outpoints.add(point)
    unique=set()
    for output in value['payments']+([value['change']] if value['change'] is not None and not automatic else []):
        change=output is value['change']
        fields(output, {'script','sats','index'} if change else {'script','sats'})
        script=script_hex(output['script'],{'p2wpkh'} if change else ALLOWED_OUTPUTS)
        if output['script'] in unique:
            raise ValueError('Duplicate output script.')
        unique.add(output['script'])
        integer(output['sats'],546,MAX_MONEY)
        if change:
            integer(output['index'],0,2**31-1)
    return match[1]


def funding(session, intent):
    """Read current Core wallet data without opening any builder workspace."""
    from descriptor_store import DescriptorStore
    from node_chain import NodeChain, RegistryRPC, satoshis
    from preferences import FamilyStore
    from unsigned_psbt import public_change_candidate
    from builder_history import planning_history
    from node_wallets import NodeWalletLoader

    descriptor_id=validate(intent)
    config=session.preferences_path
    ownership=FamilyStore(config).snapshot()['ownership']
    if not any(row['id']==intent['wallet_id'] and row.get('confirmed') is True
               and row.get('owner_id')==session.user_id and row.get('kind')=='descriptor'
               and row.get('source')==descriptor_id and not row.get('external')
               for row in ownership):
        raise ValueError('The sending wallet must be confirmed and owned by this account.')
    if not session.node_registry.ready_for_builders():
        raise ValueError('Connect a synchronised Bitcoin Core node.')
    store=DescriptorStore(config).read()
    wallet=next((w for w in store['wallets'] if w['id']==descriptor_id),None)
    if (not wallet or wallet.get('extinct') or wallet.get('vault_evidence')
            or descriptor_id in __import__('wallet_lifecycle').extinct_ids(config)
            or not all(r['desc'].startswith('wpkh(') for r in wallet['raw']['descriptors'])):
        raise ValueError('This sending wallet policy is unsupported.')
    client=NodeChain(RegistryRPC(session.node_registry),store)
    available={(row['txid'],row['vout']):row for row in client.wallet_unspent(wallet)}
    coins=[]
    automatic=intent['inputs'] is None
    selected=intent['inputs']
    if automatic:
        valid=[r for r in available.values() if type(r.get('confirmations')) is int and r['confirmations']>=1
               and r.get('safe') is True and r.get('solvable') is True
               and isinstance(r.get('scriptPubKey'),str) and re.fullmatch('0014[0-9a-f]{40}',r['scriptPubKey'])]
        selected=[]
        selected_total=0
        required=sum(o['sats'] for o in intent['payments'])+intent['fee_sats']
        minimum_change=546
        for candidate in sorted(valid,key=lambda r:(-satoshis(r['amount']),r['txid'],r['vout']))[:32]:
            selected.append({'txid':candidate['txid'],'vout':candidate['vout']})
            selected_total+=satoshis(candidate['amount'])
            if selected_total==required or selected_total>=required+minimum_change:break
        if selected_total<required or 0<selected_total-required<minimum_change:
            raise ValueError('Insufficient supported funds for the exact payment and fee.')
    for point in selected:
        txid,vout=point['txid'],point['vout']
        row=available.get((txid,vout))
        if (not row or type(row.get('confirmations')) is not int or row['confirmations']<1
                or row.get('safe') is not True or row.get('solvable') is not True):
            raise ValueError('A selected input is unavailable or unconfirmed.')
        client.hints[txid]=wallet['node_sources']
        prev=client.transaction(txid)
        if prev.txid().hex()!=txid or not 0<=vout<len(prev.vout):
            raise ValueError('Selected previous transaction does not match.')
        if len(prev.vin)==1 and prev.vin[0].txid==bytes(32) and row['confirmations']<100:
            raise ValueError('A selected coinbase input has not matured.')
        output=prev.vout[vout]
        raw=output.script_pubkey.data.hex()
        if output.value!=satoshis(row['amount']) or raw!=row['scriptPubKey'] or output.script_pubkey.script_type()!='p2wpkh':
            raise ValueError('Selected prevout does not match a supported wallet output.')
        coins.append(dict(point,value=output.value,raw=prev.serialize()))

    change=intent['change']
    automatic_change=sum(c['value'] for c in coins)-sum(p['sats'] for p in intent['payments'])-intent['fee_sats'] if automatic else 0
    if (automatic and automatic_change) or (not automatic and change):
        history=planning_history(session,store)
        live={n['id'] for n in client.nodes()}
        indices=set()
        for replica in wallet.get('node_sources',[]):
            if replica['node_id'] not in live:
                continue
            raw=client.rpc.call(replica['node_id'],'listdescriptors',[False],replica['wallet_name'])
            policies={NodeWalletLoader.descriptor_key(r['desc']):r for r in raw['descriptors']}
            for item in wallet['raw']['descriptors']:
                match=policies.get(NodeWalletLoader.descriptor_key(item['desc']))
                if not match or match.get('internal')!=item.get('internal') or match.get('active')!=item.get('active'):
                    raise ValueError('The funding wallet policy changed.')
                item['next_index']=max(item.get('next_index') or 0,match.get('next_index') or match.get('next') or 0)
            internals=[r for r in policies.values() if r.get('internal') is True and r.get('active') is True
                       and r['desc'].startswith('wpkh(')]
            if len(internals)!=1:
                raise ValueError('An unambiguous active internal descriptor is required.')
            next_index=internals[0].get('next_index',internals[0].get('next'))
            indices.add(integer(next_index,0,2**31-1))
        if len(indices)!=1:
            raise ValueError('The current change descriptor is unavailable.')
        spk,_,_,index,_=public_change_candidate(store,history,descriptor_id)
        if index!=next(iter(indices)):
            raise ValueError('Saved and live change cursors differ.')
        if automatic:
            change={'script':spk.data.hex(),'index':index,'sats':automatic_change}
        elif change['script']!=spk.data.hex() or change['index']!=index:
            raise ValueError('The reviewed change script does not match the current internal wallet policy.')
    elif automatic:
        change=None
    resolved={**intent,'inputs':selected,'change':change}
    validate(resolved)
    return resolved,coins


def build(intent, coins):
    import base64
    from unsigned_psbt import record
    from signed_psbt import decode, utxos
    from vendor.embit.transaction import TransactionInput, TransactionOutput
    outputs=intent['payments']+([intent['change']] if intent['change'] else [])
    if [(c['txid'],c['vout']) for c in coins]!=[(p['txid'],p['vout']) for p in intent['inputs']]:
        raise ValueError('Funding does not match the pinned outpoints.')
    tx=Transaction(version=2,locktime=0,
                   vin=[TransactionInput(bytes.fromhex(c['txid']),c['vout'],sequence=4294967293) for c in coins],
                   vout=[TransactionOutput(o['sats'],Script(bytes.fromhex(o['script']))) for o in outputs])
    total=sum(c['value'] for c in coins)
    fee=intent['fee_sats']
    if total>MAX_MONEY or total-sum(o.value for o in tx.vout)!=fee:
        raise ValueError('The pinned transaction fee differs from the reviewed fee.')
    raw=tx.serialize()
    maximum_size=len(raw)+(2+109*len(coins)+3)//4
    payment_total=sum(p['sats'] for p in intent['payments'])
    if not maximum_size<=fee<=min(1_000_000,payment_total//10,100*len(raw)):
        raise ValueError('The exact fee is outside Desktop payment and fee-rate limits.')
    inputs=[]
    for c in coins:
        prev=Transaction.parse(c['raw'])
        if (prev.txid().hex()!=c['txid'] or not 0<=c['vout']<len(prev.vout)
                or prev.vout[c['vout']].value!=c['value']
                or prev.vout[c['vout']].script_pubkey.script_type()!='p2wpkh'):
            raise ValueError('A pinned prevout does not match its supported previous transaction.')
        inputs.append(record(b'\x00',c['raw'])+record(b'\x01',prev.vout[c['vout']].serialize())+b'\x00')
    psbt=base64.b64encode(b'psbt\xff'+record(b'\x00',raw)+b'\x00'+b''.join(inputs)+b'\x00'*len(outputs)).decode()
    if len(psbt)>MAX_PSBT:
        raise ValueError('Prepared PSBT is too large.')
    utxos(decode(psbt.encode()))
    return psbt,hashlib.sha256(raw).hexdigest()


def signers(hub, row, *, display=True):
    from agent_transactions import eligible
    from collections import Counter
    available=[n for n in eligible(hub,row['intent']['wallet_id'],capability='desktop_preparation_sign_v1',display=display)
               if 'partial_signing' in hub.caps.get(n['id'],set())
               and not n.get('archive_id') and not n.get('needs_verification')]
    counts=Counter(n['id'] for n in available)
    return [n for n in available if counts[n['id']]==1][:64]


def public(hub, row, requests):
    queued=requests.get(row.get('agent_request'),{})
    if row.get('cancelled'):
        state='cancelled'
    elif row.get('signed_psbt'):
        state='signed'
    elif queued.get('state')=='pending':
        state='awaiting_signature'
    else:
        state='prepared'
    agents=[n for n in signers(hub,row) if not n.get('archive_id') and not n.get('needs_verification')] if state=='prepared' and not row.get('agent_request') and time.time()<row['expires'] else []
    return {'version':1,'server_id':row['server_id'],'request_id':row['intent']['request_id'],
            'intent_hash':row['intent_hash'],'transaction_hash':row['transaction_hash'],
            'psbt':row['psbt'],'state':state,
            'resolved':{'inputs':row['resolved']['inputs'],'change':row['resolved']['change']},
            'signers':[{'node_id':n['id'],'signer_id':n['signer_id'],'hostname':n['hostname']} for n in agents],
            'signed_psbt':row.get('signed_psbt'),'signed_transaction':row.get('signed_transaction')}


def request(hub, auth, session, token, path, value):
    from agent_hub import digest
    tail=path.removeprefix(PATH)
    parts=tail.removeprefix('/').split('/') if tail.startswith('/') else []
    create=not tail and value is not None
    if create:
        validate(value)
        ident=value['request_id']
        intent_hash=hashlib.sha256(canonical(value)).hexdigest()
        action='create'
    elif len(parts) in (1,2) and hex_string(parts[0],32):
        ident=parts[0]
        action='get' if len(parts)==1 and value is None else parts[1] if len(parts)==2 and value is not None else ''
        if action not in ('get','sign','cancel'):
            raise VaultError(404,'Unknown preparation endpoint.')
        if action!='get':
            fields(value,BINDING_FIELDS | ({'node_id','signer_id'} if action=='sign' else set()))
            for field in value:
                if not hex_string(value[field],32 if field=='node_id' else 64):
                    raise ValueError('Invalid preparation binding.')
    else:
        raise VaultError(404,'Unknown preparation endpoint.')

    with auth.lock,auth_lock(auth.path):
        uid,_,_,state,binding=authenticated_account(auth,session,token)
        server_id=state['server_id']
    key=':'.join((server_id,uid,ident))

    def existing(state):
        row=state.get('desktop_preparations',{}).get(key)
        if action=='create':
            if row and row['intent_hash']!=intent_hash:
                raise VaultError(409,'This request ID is bound to different reviewed fields.')
        elif not row:
            raise VaultError(404,'Preparation not found.')
        elif value is not None and any(value[k]!=row[k] for k in BINDING_FIELDS):
            raise VaultError(409,'The preparation binding does not match.')
        return row

    def check_login():
        if authenticated_account(auth,session,token)[4]!=binding:
            raise VaultError(409,'The account credential changed. Sign in again.')

    state=hub.read()
    row=existing(state)
    if action=='get' or action=='create' and row:
        with auth.lock,auth_lock(auth.path):
            check_login()
            state=hub.read()
            row=existing(state)
        return public(hub,row,state['requests'])
    if action=='create':
        if len(state.get('desktop_preparations',{}))>=64:
            raise VaultError(409,'Desktop preparation history is full.')
        resolved,coins=funding(session,value)
        psbt,tx_hash=build(resolved,coins)
    destination=None
    if action=='sign' and row.get('signed_psbt') and not row.get('agent_request'):
        raise VaultError(409,'This preparation is already signed.')
    if action=='sign' and not row.get('agent_request'):
        if time.time()>=row['expires'] or row.get('cancelled'):
            raise VaultError(409,'The preparation is expired or closed.')
        # Rebuild from live prevouts and policy before routing to an Agent.
        resolved,coins=funding(session,row['resolved'])
        if build(resolved,coins)!=(row['psbt'],row['transaction_hash']):
            raise VaultError(409,'The pinned funding facts changed.')
        destination=next((n for n in signers(hub,row,display=False)
                          if n['id']==value['node_id'] and n['signer_id']==value['signer_id']
                          and not n.get('archive_id') and not n.get('needs_verification')),None)
        if not destination:
            raise VaultError(409,'The selected live signer is unavailable.')

    with auth.lock,auth_lock(auth.path):
        check_login()
        with hub.edit() as state:
            rows=state.setdefault('desktop_preparations',{})
            queued=state['requests']
            row=existing(state)
            if action=='create' and not row:
                if len(rows)>=64:
                    raise VaultError(409,'Desktop preparation history is full.')
                proposed={(c['txid'],c['vout']) for c in resolved['inputs']}
                for previous in rows.values():
                    if previous.get('cancelled'):
                        continue
                    old=previous['resolved']
                    if (previous.get('agent_request') or time.time()<previous['expires']) and (
                            proposed.intersection((p['txid'],p['vout']) for p in old['inputs'])
                            or resolved['change'] and old['change'] and resolved['change']['script']==old['change']['script']):
                        raise VaultError(409,'An existing Desktop preparation reserves an input or change script.')
                row=rows[key]={'server_id':server_id,'intent':value,'resolved':resolved,'intent_hash':intent_hash,
                               'transaction_hash':tx_hash,'psbt':psbt,'expires':time.time()+SIGN_WINDOW}
            elif action=='cancel':
                if row.get('signed_psbt'):
                    raise VaultError(409,'A signed transaction cannot be cancelled here.')
                row['cancelled']=True
                if row.get('agent_request'):
                    queued[row['agent_request']]['state']='cancelled'
            elif action=='sign':
                if row.get('cancelled') or row.get('signed_psbt') and not row.get('agent_request'):
                    raise VaultError(409,'The preparation is closed.')
                if row.get('agent_request'):
                    previous=queued[row['agent_request']]
                    if previous['node_id']!=value['node_id'] or previous['signer_id']!=value['signer_id']:
                        raise VaultError(409,'A different signer was already selected.')
                else:
                    if not destination or time.time()>=row['expires']:
                        raise VaultError(409,'The preparation is expired or the signer is unavailable.')
                    proposal={'kind':'sign_psbt_partial','request_id':digest({'desktop':key,'node':destination['id'],
                              'signer':destination['signer_id'],'transaction':row['transaction_hash']}),
                              'chain':'main','wallet':destination['wallet'],'psbt':row['psbt'],
                              'desktop_review':{'version':1,'intent_hash':row['intent_hash'],
                                  'transaction_hash':row['transaction_hash'],
                                  **{k:row['resolved'][k] for k in ('inputs','payments','change','fee_sats')}}}
                    rid=digest(proposal)
                    queued[rid]={'kind':'sign_psbt_partial','node_id':destination['id'],'proposal':proposal,
                                 'desktop_preparation':key,'signer_id':destination['signer_id'],'state':'pending',
                                 'created_utc':hub.utc()}
                    row['agent_request']=rid
    return public(hub,row,queued)


def accept_result(state, node, payload):
    """Called inside the existing Agent receipt transaction."""
    from signed_psbt import decode, validate_upload, combine, final_transaction
    if not isinstance(payload,dict) or not isinstance(payload.get('request_hash'),str):
        raise ValueError('Invalid Desktop signing result.')
    result=state['requests'].get(payload['request_hash'])
    if (not result or result.get('kind')!='sign_psbt_partial' or result['node_id']!=node
            or not result.get('desktop_preparation')):
        raise ValueError('Unsolicited Desktop signing result.')
    row=state['desktop_preparations'].get(result['desktop_preparation'])
    if not row or row.get('agent_request')!=payload['request_hash']:
        raise ValueError('Desktop signing request binding failed.')
    if row.get('cancelled') or result['state']!='pending':
        return
    if payload.get('status') in ('denied','error') and set(payload)<={'request_hash','status','message'}:
        result['state']=payload['status']
        return
    fields(payload,{'request_hash','status','psbt'})
    candidate=payload['psbt']
    if payload['status']!='signed' or not isinstance(candidate,str) or len(candidate)>MAX_PSBT:
        raise ValueError('Invalid Desktop signed PSBT.')
    original=row['psbt']
    indices=list(range(len(row['resolved']['inputs'])))
    proofs=validate_upload(original,candidate.encode(),indices)
    encoded=combine(original,{'source':{'proofs':proofs}},['source']*len(indices))
    tx=final_transaction(encoded)
    unsigned=decode(original.encode())['global'][b'\x00']
    if tx.txid().hex()!=Transaction.parse(unsigned).txid().hex():
        raise ValueError('Signed transaction changed the pinned transaction.')
    row.update(signed_psbt=encoded,signed_transaction=tx.serialize().hex())
    result['state']='complete'
