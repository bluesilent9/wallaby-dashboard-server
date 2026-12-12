"""Thirty-minute recorded-ownership checks; never asks or guesses tax answers."""
import hashlib,json
from datetime import datetime,timezone
from preferences import FamilyStore,resolve_ownership,resource_id
from ownership import canonical_snapshot
from descriptor_store import DescriptorStore
from descriptor_snapshot import fresh_history

def signature(snapshot):
 rows=sorted(snapshot.get('ownership',[]),key=lambda r:r['id'])
 return hashlib.sha256(json.dumps([snapshot.get('users',[]),rows],sort_keys=True).encode()).hexdigest()

def current(config,catalog,now=None):
 now=now or datetime.now(timezone.utc);snapshot=canonical_snapshot(config,FamilyStore(config).snapshot());check=snapshot.get('automatic_ownership_check',{})
 try:age=(now-datetime.fromisoformat(check['completed_utc'].replace('Z','+00:00'))).total_seconds()
 except (ValueError,KeyError,TypeError):return False
 return bool(0<=age<1800 and check.get('catalog_fingerprint')==DescriptorStore.fingerprint(catalog) and check.get('ownership_hash')==signature(snapshot) and fresh_history(config,catalog,now))

def check(config,catalog,snapshot=None):
 raw=snapshot or FamilyStore(config).snapshot();data=canonical_snapshot(config,raw)
 inventory=[{'id':resource_id('descriptor',w['id']),'kind':'descriptor','source':w['id'],'name':w['name']} for w in catalog['wallets']]
 # Uploaded exchange and other source identities remain recorded even before
 # their first transaction's FY. No active wallet name is used as an owner hint.
 inventory += [dict(r) for r in data.get('ownership',[]) if r.get('kind')!='descriptor']
 resolve_ownership(data,inventory)
 marker={'completed_utc':datetime.now(timezone.utc).isoformat(),'catalog_fingerprint':DescriptorStore.fingerprint(catalog),'ownership_hash':signature(data)}
 with FamilyStore(config).transaction() as latest:
  if signature(canonical_snapshot(config,latest))!=signature(data):raise ValueError('Ownership changed during its background check; it will be checked again.')
  latest['automatic_ownership_check']=marker
 return data
