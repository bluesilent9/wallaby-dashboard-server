"""Editable descriptor display labels; Core names and descriptor IDs stay intact."""
import re
from pathlib import Path
from preferences import resource_id

def dashboard_name(record):
    return record.get("dashboard_name",record["name"])

def calculation_name(record):
    """Current descriptor label, without changing its saved source identity."""
    return dashboard_name(record) if record.get('kind')=='descriptor' else record['name']

def calculation_snapshot(snapshot):
    """A run-local view; original labels and rename history remain on disk."""
    from copy import deepcopy
    result=deepcopy(snapshot)
    for row in result.get('ownership',[]):row['name']=calculation_name(row)
    return result


def set_dashboard_name(record,label,user_id=None):
    """Keep readable rename lineage without changing calculation identity."""
    from datetime import datetime,timezone
    old=dashboard_name(record)
    if old!=label:
        history=record.setdefault('dashboard_name_history',[])
        if len(history)>=10000:raise ValueError('This wallet’s Wallaby Dashboard-name history is full.')
        event={'old_name':old,'new_name':label,'changed_utc':datetime.now(timezone.utc).isoformat()}
        if user_id is not None:event['user_id']=user_id
        history.append(event)
    record['dashboard_name']=label;record['display_name_set']=True

def suggest_wallet_name(name):
    stem=Path(name).stem.strip()
    stem=re.sub(r'(?i)(?<![a-z0-9])watch(?![a-z0-9])',' ',re.sub(r'[_-]+',' ',stem))
    suggested=re.sub(r'\s+',' ',re.sub(r'_+',' ',stem)).strip().title() or 'Wallet'
    suggested=re.sub(r'\bsmsf\b','SMSF',suggested,flags=re.I)
    if not re.search(r'\bwallet\b',suggested,re.I):suggested+=' Wallet'
    return suggested

def display_inventory(inventory,catalog):
    sources={w['id']:w['name'] for w in catalog['wallets']}
    suggestions={w['id']:w.get('setup_name') for w in catalog['wallets']}
    vaults={w['id']:__import__('policy_accounts').has_vault(w.get('raw',{})) for w in catalog['wallets']}
    watch={w['id']:bool(w.get('watch_only')) for w in catalog['wallets']}
    result=[]
    for item in inventory:
        item=dict(item)
        if item['kind']=='descriptor':
            if item['source'] not in sources:continue
            raw=sources.get(item['source'],item.get('source_name',item['name']))
            item['multisig']=__import__('policy_accounts').multisig_summary(next((w.get('raw',{}) for w in catalog['wallets'] if w['id']==item['source']),{}))
            item.update(core_source_name=raw,source_name=suggestions.get(item['source']) or raw,name=raw if item.get('extinct') else suggestions.get(item['source']) or suggest_wallet_name(raw),has_vault=vaults.get(item['source'],False),watch_only=watch.get(item['source'],False))
        result.append(item)
    return result

def display_summary(summary,snapshot):
    records={r['id']:r for r in snapshot['ownership']}
    summary=dict(summary);summary['wallets']=[dict(w) for w in summary['wallets']]
    for w in summary['wallets']:
        w['source_name']=w['name'];record=records.get(resource_id('descriptor',w['id']))
        w['name']=dashboard_name(record) if record and record.get('confirmed') else (w['name'] if w.get('extinct') else w.get('setup_name') or suggest_wallet_name(w['name']))
    return summary

def apply_display_names(core,wallets,resolved):
    descriptor_ids=getattr(core,'DESCRIPTOR_WALLETS',{})
    labels={uid:resolved[resource_id('descriptor',uid)]['name'] for uid in descriptor_ids.values()}
    renamed={}
    for name,rows in wallets.items():
        label=labels[descriptor_ids[name]] if name in descriptor_ids else name
        if label.casefold() in {n.casefold() for n in renamed}:raise ValueError('Wallet display names must be unique.')
        renamed[label]=rows
    for label,rows in renamed.items():
        for row in rows:row.sheet=label
    wallets.clear();wallets.update(renamed)
    core.DESCRIPTOR_WALLETS={labels[uid]:uid for uid in descriptor_ids.values()}
    # This snapshot is the CGT worker's private, in-memory copy, not descriptors.cfg.
    for w in getattr(core,'DESCRIPTOR_SNAPSHOT',{}).get('wallets',[]):
        if w['id'] in labels:w['name']=labels[w['id']]


def source_suggestions(item,users):
    """Suggestions use immutable imported source labels, never edited display names."""
    raw=item.get('source_name',item.get('source','')) if item['kind']=='descriptor' else item.get('source','')
    normalise=lambda value:' '.join(re.findall(r'[^\W_]+',str(value).casefold()))
    words=' '+normalise(raw)+' '
    matches=[u['id'] for u in users if normalise(u['name']) and ' '+normalise(u['name'])+' ' in words]
    return {'suggested_owner_id':matches[0] if len(matches)==1 else None,
            'smsf_detected':item['kind']=='descriptor' and ' smsf ' in words}
