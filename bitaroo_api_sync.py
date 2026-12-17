"""Conservative, authenticated, read-only Bitaroo account synchronisation."""
import base64
import binascii
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
import json
import hashlib
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bitaroo_credentials import ACCOUNTS, BitarooStore
from desktop_template_vault import VaultError, authenticated_account
from password_auth import auth_lock, durable_json
from storage import data_directory, storage_lock

PATH = '/api/bitaroo/sync'
MAX_BODY = 64 * 1024 * 1024
MAX_REPLY = 4 * 1024 * 1024
MIN_FY_END = 2020  # FY ending 2020 covers the exchange’s start.
RECENT_CAP = 50  # Observed, not promised by Bitaroo.
SYNC_INTERVAL = 30 * 60
SYNC_MAX_AGE = 2 * SYNC_INTERVAL
AU = ZoneInfo('Australia/Sydney')
ZERO = Decimal(0)


def key_for(uid, kind):
    return uid + (':smsf' if kind == 'smsf' else '')


def money(value):
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool) or len(str(value)) > 64:
        raise ValueError('Invalid money value.')
    out = Decimal(value)
    if not out.is_finite() or abs(out) > Decimal('1e15') or out.as_tuple().exponent < -30:
        raise ValueError('Invalid money value.')
    return out


def dt(value):
    if type(value) is int:
        out = datetime.fromtimestamp(value / 1000, timezone.utc)
    elif isinstance(value, str) and len(value) < 64:
        out = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if out.tzinfo is None:
            raise ValueError('Missing timestamp offset.')
        out = out.astimezone(timezone.utc)
    else:
        raise ValueError('Invalid timestamp.')
    if out.year < 2018 or out > datetime.now(timezone.utc) + timedelta(days=2):
        raise ValueError('Invalid timestamp.')
    return out


def yyyy(value):
    local = value.astimezone(AU)
    return local.year + int(local.month >= 7)


def unique(rows):
    by_id = {}
    for row in rows:
        old = by_id.setdefault(row['id'], row)
        if old != row:
            raise ValueError('Conflicting Bitaroo records.')
    return sorted(by_id.values(), key=lambda r: (r['utc'], r['id']))


def ident(row, field):
    n = row[field]
    if type(n) is not int or not 0 < n < 2**63:
        raise ValueError('Invalid Bitaroo ID.')
    return n


def trade(row):
    n = ident(row, 'recordId')
    if row['side'] not in ('buy','sell') or money(row['amount']) <= 0 or money(row['price']) <= 0:
        raise ValueError('Invalid Bitaroo trade.')
    return {'id': f'trade:{n}', 'utc': dt(row['timestamp']).isoformat(), 'type': 'trade',
            'side': row['side'], 'qty': str(money(row['amount'])), 'price': str(money(row['price'])),
            'fee': str(money(row['fee'])), 'order': ident(row, 'orderId')}


def payment(row, kind):
    n = ident(row, kind+'Id')
    state = row['status']
    if state in {'pending','declined','cancelled','canceled','failed','requested','processing','approved','created','rejected','expired'}:
        return None
    if state not in {'processed','completed','confirmed'} or row['assetSymbol'] not in ('aud','btc'):
        raise ValueError('Unrecognised Bitaroo payment status or asset.')
    amount = money(row['amount']); fee = money(row.get('fee') or '0')
    if amount <= 0 or fee < 0:
        raise ValueError('Invalid Bitaroo payment.')
    return {'id': f'{kind}:{n}', 'utc': dt(row['timestamp']).isoformat(), 'type': kind,
            'asset': row['assetSymbol'].upper(), 'amount': str(amount), 'fee': str(fee)}


class FetchError(Exception):
    pass


class BitarooAPI:
    def __init__(self, key, pause=time.sleep):
        self.key=key
        self.pause=pause

    def _get(self, path):
        # No proxy, redirects, mutable host, or dynamic request method. Never
        # relay upstream errors, headers, keys, or response bodies to logs/UI.
        conn=HTTPSConnection('api.bitaroo.com.au', timeout=8)
        try:
            conn.request('GET', path, headers={'Authorization':'Bearer '+self.key,'Accept':'application/json'})
            response=conn.getresponse()
            if response.status in (401,403):
                raise FetchError('Bitaroo rejected the API key. Check or replace it.')
            if response.status==429:
                raise FetchError('Bitaroo rate-limited the request. The server will retry later.')
            if response.status!=200:
                raise FetchError('Bitaroo did not return the requested records.')
            body=bytearray()
            deadline=time.monotonic()+12
            while True:
                if time.monotonic()>=deadline:raise FetchError('Bitaroo took too long to return the records.')
                part=response.read1(min(65536,MAX_REPLY+1-len(body)))
                if not part:break
                body.extend(part)
                if len(body)>MAX_REPLY:raise ValueError('Response too large.')
            rows=json.loads(body,parse_float=Decimal)
            if not isinstance(rows,list) or len(rows)>100_000 or any(not isinstance(r,dict) for r in rows):
                raise ValueError('Expected a list of records.')
            return rows
        finally:
            conn.close()
            self.pause(0.4)

    def fetch(self, first_fy=None, today=None, progress=lambda _:None):
        today=today or datetime.now(timezone.utc)
        current=yyyy(today)
        first_fy=max(MIN_FY_END,min(current,first_fy or MIN_FY_END))
        progress('Fetching recent Bitaroo orders and trade fills.')
        trades=unique([trade(r) for r in self._get('/v1/trades')])
        orders=self._get('/v1/orders?historyOnly=true')
        order_ids={ident(r,'orderId') for r in orders}
        if len(order_ids)!=len(orders):raise ValueError('Duplicate orders returned.')
        for r in orders:
            dt(r['timestamp'])
            if r['side'] not in {'buy','sell'}:raise ValueError('Invalid Bitaroo order.')
            if money(r['filled'])<0:raise ValueError('Invalid Bitaroo order amount.')
        progress('Fetching Bitaroo deposits and withdrawals.')
        payments=[]
        any_payments=False
        for fy in range(current,first_fy-1,-1):
            for kind in ('deposit','withdrawal'):
                for asset in ('aud','btc'):
                    rows=self._get(f'/v2/payments/{kind}s?fy={fy}&asset={asset}')
                    any_payments |= bool(rows)
                    for row in rows:
                        if row.get('assetSymbol')!=asset:raise ValueError('Payment response has the wrong asset.')
                        normal=payment(row,kind)
                        # Bitaroo can include a boundary row in two year queries.
                        # Canonical Sydney time is recorded; dedupe by stable ID.
                        if normal:payments.append(normal)
        progress('Checking Bitaroo balances against the record history.')
        balances={}
        for row in self._get('/v1/balances'):
            asset=row['assetSymbol'].upper()
            balance=money(row['balance'])
            if asset not in {'AUD','BTC'} or asset in balances or balance<0:
                raise ValueError('Invalid account balance.')
            balances[asset]=str(balance)
        if set(balances)!={'AUD','BTC'}:raise ValueError('Account balance response is incomplete.')
        return {'trades':trades,'payments':unique(payments),'balances':balances,
                'orders':len(orders),'unmatched_orders':any(money(r['filled'])>0 and r['orderId'] not in {t['order'] for t in trades} for r in orders),
                'historical_funding':first_fy==MIN_FY_END,'payment_activity':any_payments,
                'order_activity':bool(orders)}


def request_data(value):
    if not isinstance(value,dict) or set(value)-{'kind','api_key','enabled','files','timezone','verify'} or value.get('kind') not in ACCOUNTS:
        raise ValueError('Choose Personal or SMSF.')
    if not set(value)&{'api_key','enabled','files'}:
        raise ValueError('No Bitaroo settings changed.')
    key=value.get('api_key')
    if 'api_key' in value and (not isinstance(key,str) or key and not re.fullmatch(r'[A-Za-z0-9_~+/=-]{16}\.[A-Za-z0-9_~+/=-]{40}',key)):
        raise ValueError('Enter the complete Bitaroo API key (ID and secret), or use the delete button to remove it.')
    if 'enabled' in value and type(value['enabled']) is not bool:
        raise ValueError('Invalid Bitaroo account setting.')
    zone=value.get('timezone','Australia/Sydney')
    if not isinstance(zone,str) or len(zone)>64:raise ValueError('Invalid timezone.')
    try:ZoneInfo(zone)
    except (ZoneInfoNotFoundError,ValueError):raise ValueError('Invalid timezone.') from None
    files=[]
    uploads=value.get('files',[])
    if not isinstance(uploads,list) or len(uploads)>128:raise ValueError('Select at most 128 PDF statements.')
    for row in uploads:
        if not isinstance(row,dict) or set(row)!={'name','base64'}:
            raise ValueError('Invalid Bitaroo PDF selection.')
        name=row['name']
        if not isinstance(name,str) or len(name)>255 or not re.fullmatch(r'[^/\\\x00-\x1f]+\.pdf',name,re.I):
            raise ValueError('Select PDF statement files only.')
        try:raw=base64.b64decode(row['base64'],validate=True)
        except (binascii.Error,ValueError,TypeError):raise ValueError('Invalid PDF upload.') from None
        if not raw.startswith(b'%PDF-') or len(raw)>20*1024*1024:
            raise ValueError('Select readable Bitaroo PDFs below 20 MB each.')
        files.append((name,raw))
    if 'verify' in value and (value['verify'] is not True or not files or 'enabled' in value):
        raise ValueError('Select matching AUD and BTC statements to verify.')
    return value['kind'],key,value.get('enabled'),files,zone


def parse_statements(files, zone, *, verification=False):
    """Serialize statement ledger values, never PDF bytes, names, hashes or counts."""
    import tax_core_v107 as core
    from bitaroo_upload import retain
    with tempfile.TemporaryDirectory(prefix='wallaby-statement-') as tmp:
        dest=Path(tmp)/'input'
        try:
            retain(core,files,None,dest,zone,allow_partial=verification)
            grouped={}
            for path in dest.iterdir():
                side,fy,start,end=core.inspect_bitaroo_statement(path)
                previous=grouped.setdefault((fy, start, end),{})
                if side in previous:raise ValueError('Duplicate statement period.')
                previous[side]=path
            periods={}
            for (fy,start,end),pair in sorted(grouped.items()):
                if set(pair)!={'AUD','BTC'}:raise ValueError('Upload matching AUD and BTC statements together.')
                report=core.ReportSet();report.add(fy,*[str(pair[a]) for a in ('AUD','BTC')])
                def rows(values):
                    return [{'utc':r.dt.replace(tzinfo=timezone.utc).isoformat(),'type':r.tx_type,
                             'amount':str(r.amount),'balance':str(r.balance),'trade_occurrence':r.trade_occurrence}
                            for r in values]
                periods[str(fy)]={'start':start.isoformat(),'end':end.isoformat(),
                    'opening':{'AUD':str(report.aud_start_bal[fy]),'BTC':str(report.start_bal[fy])},
                    'closing':{'AUD':str(report.aud_close_bal[fy]),'BTC':str(report.close_bal[fy])},
                    'aud':rows(report.aud_rows),'btc':rows(report.btc_rows),
                    'trades':[{'utc':t.dt.replace(tzinfo=timezone.utc).isoformat(),'side':t.side,
                               'qty':str(t.btc),'aud':str(t.aud),'occurrence':t.occurrence}
                              for t in report.trades],
                    'fees':{d.replace(tzinfo=timezone.utc).isoformat():[str(a) for a in xs]
                            for d,xs in report.fee_rows.items()}}
        except (ArithmeticError,AttributeError,IndexError,KeyError,OSError,TypeError,ValueError):
            raise ValueError('Could not read matching Bitaroo AUD and BTC statements. Existing history was not changed.') from None
    return periods


def movement_rows(item):
    # Trade fees in the fill feed are signed AUD ledger entries. Provisional
    # calculations are additionally checked against BOTH balances before use.
    fee=money(item['fee'])
    if item['type']=='trade':
        qty=money(item['qty']);gross=(qty*money(item['price'])).quantize(Decimal('.01'))
        is_buy=item['side']=='buy'
        title='Buy Bitcoin' if is_buy else 'Sell Bitcoin'
        legs=[('AUD',title,-gross if is_buy else gross),('BTC',title,qty if is_buy else -qty)]
        if fee:legs.append(('AUD',('Buy Fee' if is_buy else 'Sell Fee') if fee<0 else 'Trade Rebate',fee))
        return legs
    deposit=item['type']=='deposit';amount=money(item['amount'])
    title='Deposit' if deposit else 'Withdrawal'
    legs=[(item['asset'],title,amount if deposit else -amount)]
    if fee:legs.append((item['asset'],title+' Fee',-fee))
    return legs


def balances_match(calculated, fetched):
    return all(abs(calculated[a]-money(fetched[a]))<=Decimal('.01' if a=='AUD' else '.00000001') for a in ('AUD','BTC'))


def statement_rows(periods, kind):
    rows=[]
    for period in periods.values():
        if kind=='trade':
            # Express rows are separate and cannot establish order-book overlap.
            keys={(r['utc'],r['trade_occurrence']) for r in period['btc'] if r['type'] in {'Buy Bitcoin','Sell Bitcoin'}}
            rows.extend(t for t in period['trades'] if (t['utc'],t['occurrence']) in keys)
        else:
            asset_kind='Deposit' if kind=='deposit' else 'Withdrawal'
            for asset in ('AUD','BTC'):
                rows.extend(dict(r,asset=asset) for r in period[asset.lower()] if r['type']==asset_kind)
    return rows


def match_record(item, candidate):
    if item['type']=='trade':
        return (candidate['side']==item['side'] and money(candidate['qty'])==money(item['qty'])
                and abs(money(candidate['aud'])-money(item['qty'])*money(item['price']))<=Decimal('.01')
                and abs((dt(candidate['utc'])-dt(item['utc'])).total_seconds())<=2)
    return (candidate['asset']==item['asset'] and abs(money(candidate['amount']))==money(item['amount'])
            and abs((dt(candidate['utc'])-dt(item['utc'])).total_seconds())<=12*3600)


def reconcile(account, fetched, now, *, diagnostic=lambda _: None):
    """Return a candidate ledger, plus a precise coverage status."""
    periods=account.get('periods',{});previous=account.get('events',{})
    baseline=account.get('bootstrap')
    events=unique(fetched['trades']+fetched['payments'])
    latest=max(periods.values(),key=lambda p:p['end'],default=None)
    last_day=date.fromisoformat(latest['end']) if latest else None
    # A date on a PDF is not a timestamp. Only the newest export can have
    # later API activity on its end date; earlier covered days still fail closed.
    last_row=max((dt(r['utc']) for asset in ('aud','btc') for r in latest[asset]),
                 default=None) if latest else None
    if not periods and (not baseline or (baseline=='empty' and not previous and (events or fetched['payment_activity'] or fetched['order_activity']))):
        if not fetched['historical_funding']:
            diagnostic('The API did not cover earlier payment history.')
            return None,'gap','Upload Bitaroo statements: earlier funding history has not been checked.'
        if not events and not fetched['order_activity'] and not fetched['payment_activity'] and all(money(value)==0 for value in fetched['balances'].values()):
            return {'events':{},'bootstrap':'empty','record_coverage_utc':now.isoformat()},'ok','API connected. Bitaroo reports no activity.'
        diagnostic('Recent API records have no saved Bitaroo record to anchor them.')
        return None,'unverified','Upload Bitaroo statements to establish an overlap before importing new API records.'
    saved=dict(previous);overlap=False;unmatched=[]
    trade_overlap=0
    held={}
    matched_saved_trade=None
    trade_boundary=None
    for kind in ('trade','deposit','withdrawal'):
        candidates=statement_rows(periods,kind)
        used=set();group=[item for item in events if item['type']==kind]
        anchor=None;rest=[]
        if kind=='trade':
            trade_boundary=max((dt(r['utc']) for r in
                                candidates+[r for r in previous.values() if r['type']=='trade']), default=None)
        def matches(item):
            indexes=[i for i,c in enumerate(candidates) if i not in used and match_record(item,c)]
            # Prefer a match at the same second to a payment of the same
            # amount elsewhere in the statement's allowed timestamp window.
            if kind!='trade':
                instant=dt(item['utc']).replace(microsecond=0)
                exact=[i for i in indexes if dt(candidates[i]['utc']).replace(microsecond=0)==instant]
                return exact or indexes
            return indexes
        # Reserve the PDF rows already claimed by known API IDs before
        # considering new ones. The API may no longer include every old ID.
        for prior in previous.values():
            if prior['type']!=kind or prior.get('appended',True):continue
            same=matches(prior)
            if len(same)!=1:
                diagnostic(f'{kind}: stored statement match is absent or ambiguous')
                return None,'gap','Saved Bitaroo records cannot be matched uniquely. Check the statements.'
            used.add(same[0])
        # Process precise payments first, so an older loose match cannot
        # consume a row that carries another record's exact timestamp.
        def priority(item):
            precise=kind!='trade' and any(
                dt(c['utc']).replace(microsecond=0)==dt(item['utc']).replace(microsecond=0)
                and match_record(item,c) for c in candidates)
            return (not precise,dt(item['utc']))
        for item in sorted(group,key=priority):
            stamp=dt(item['utc'])
            prior=saved.get(item['id'])
            if prior is not None:
                if {k:v for k,v in prior.items() if k!='appended'}!=item:
                    numeric={'qty','price','fee','amount'}
                    changed=[k for k in sorted(item) if k not in prior or (
                        money(prior[k]) != money(item[k]) if k in numeric else
                        dt(prior[k]) != dt(item[k]) if k=='utc' else prior[k]!=item[k])]
                    if changed:
                        diagnostic(f'{kind.capitalize()}: a previously saved API record changed fields: '+', '.join(changed)+'.')
                        return None,'discrepancy','Bitaroo returned a changed record.'
                overlap=True;anchor=max(anchor or stamp,stamp)
                if kind=='trade':
                    trade_overlap+=1
                    matched_saved_trade=max(matched_saved_trade or stamp,stamp)
                continue
            same=matches(item)
            if len(same)==1:
                used.add(same[0]);anchor=max(anchor or stamp,stamp);overlap=True
                saved[item['id']]=dict(item,appended=False)
                if kind=='trade':
                    trade_overlap+=1
                    matched_stamp=dt(candidates[same[0]]['utc'])
                    matched_saved_trade=max(matched_saved_trade or matched_stamp,matched_stamp)
            elif same:
                diagnostic(f'{kind}: the record matches more than one statement row one-to-one')
                return None,'unverified','Bitaroo history could not be matched uniquely.'
            else:rest.append(item)
        if kind=='trade' and (trade_boundary or len(group)>=RECENT_CAP) and (
                matched_saved_trade is None or trade_boundary is not None and matched_saved_trade < trade_boundary):
            diagnostic(f'Order book: {len(group)} API fill(s), {trade_overlap} authentic overlap(s); '
                       'the latest saved order-book record was outside the verified overlap.')
            return None,'unverified','Order-book coverage could not be verified.'
        for item in rest:
            stamp=dt(item['utc'])
            local_day=stamp.date()
            if kind=='trade' and anchor is not None and stamp<=anchor:
                # Older overlapping records can be individually unmatchable
                # without breaking a verified bridge to the newest saved fill.
                held[kind]=held.get(kind,0)+1
                continue
            # The newest statement's closing balances already account for
            # pre-statement activity, even when an earlier PDF is absent.
            if last_day and local_day<=last_day:
                if local_day!=last_day or last_row is None or stamp.replace(microsecond=0)<=last_row:
                    held[kind]=held.get(kind,0)+1
                    continue
            unmatched.append(item)
    if not overlap and (periods or previous):
        diagnostic('No returned API ID or unique statement record matched the stored history.')
        return None,'unverified','No verifiable overlap with saved Bitaroo history.'
    if not events and baseline=='empty' and not previous and not fetched['order_activity'] and not fetched['payment_activity'] and all(money(value)==0 for value in fetched['balances'].values()):
        return {'events':{},'bootstrap':'empty','record_coverage_utc':now.isoformat()},'ok','API connected. Bitaroo reports no activity.'
    if periods:
        closing=periods[max(periods)]['closing']
        calculated={a:money(closing[a]) for a in ('AUD','BTC')}
    else:calculated={'AUD':ZERO,'BTC':ZERO}
    for e in [x for x in previous.values() if x.get('appended',True)]+unmatched:
        for asset,_,amount in movement_rows(e):calculated[asset]+=amount
    balanced=balances_match(calculated,fetched['balances'])
    if trade_overlap:
        diagnostic(f'Order book: {trade_overlap} verified matching fill(s). '
                   'The overlap covers the latest saved order-book record.')
    for kind,count in held.items():
        diagnostic(f'{kind.capitalize()}: {count} older record(s) could not be individually matched; '
                   'they were held back from the ledger.')
    if not balanced:
        assets=', '.join(a for a in ('AUD','BTC') if abs(calculated[a]-money(fetched['balances'][a]))
                         > Decimal('.01' if a=='AUD' else '.00000001'))
        diagnostic(f'{assets} balance comparison differs from the available records. '
                   'The balance check does not establish a missing order-book fill.')
    diagnostic('Express completeness is checked separately with AUD and BTC statement verification.')
    if fetched['unmatched_orders']:
        diagnostic('Some recent filled orders have no individual fill in the returned API window.')
        if not trade_overlap or len(fetched['trades'])<RECENT_CAP:
            return None,'unverified','Some filled Bitaroo orders could not be matched to trades.'
    if not trade_overlap and (held or not balanced):
        return None,'unverified','Available Bitaroo records could not be fully verified.'
    for e in unmatched:saved[e['id']]=e
    patch={'events':saved,'bootstrap':baseline}
    if balanced and not held and not fetched['unmatched_orders']:
        patch['record_coverage_utc']=now.isoformat()
    if trade_overlap:
        patch['order_book_continuity_verified']=True
        return patch,'ok','Order-book updates verified.'
    return patch,'ok','Bitaroo account updates are in sync.'


def import_periods(account, incoming):
    periods=dict(account.get('periods',{}))
    for fy,period in incoming.items():
        old=periods.get(fy)
        if old and (period['start']!=old['start'] or period['end']<old['end']):
            raise ValueError('The selected statement period would roll back saved records.')
        if old and period['end']==old['end'] and period!=old:
            raise ValueError('A statement conflicts with existing records for the same period.')
        periods[fy]=period
    # Refuse a contradictory export rather than deleting already verified events.
    events=dict(account.get('events',{}))
    for name,event in list(events.items()):
        day=dt(event['utc']).date().isoformat()
        if any(period['start']<=day<=period['end'] for period in incoming.values()):
            matches=sum(match_record(event,r) for r in statement_rows(incoming,event['type']))
            if matches==1:events[name]=dict(event,appended=False)
            elif matches or event.get('appended',True):
                raise ValueError('Uploaded statements overlap an API record but do not uniquely match it.')
    return {'periods':periods,'events':events,'bootstrap':None}


def content_fingerprint(accounts):
    useful={ident:{'periods':acct.get('periods',{}),'events':{k:v for k,v in acct.get('events',{}).items()
                   if v.get('appended',True)},'bootstrap':acct.get('bootstrap'),'enabled':acct.get('enabled'),
                   'annual_corrections':acct.get('annual_corrections',{})}
            for ident,acct in accounts.items() if ready(acct) or 'enabled' in acct}
    return hashlib.sha256(json.dumps(useful,sort_keys=True).encode()).hexdigest() if useful else None


def legacy_periods(config, ident, zone):
    from statement_records import StatementRecords,statement_access
    store=StatementRecords(config)
    with statement_access(config):
        row=store.read()['accounts'].get(ident)
        if not row:return {}
        folder=store.verify(row)
        files=[(name,(folder/name).read_bytes()) for name in row['files']]
    # Earlier retained statements are imported on demand. They are not deleted
    # until a separate, explicitly authorised migration can verify all copies.
    return parse_statements(files,zone)


class LedgerStore:
    def __init__(self, config):
        self.config=Path(config);self.path=data_directory(config)/'bitaroo-sync.json'
    def read(self):
        try:
            with self.path.open(encoding='utf8') as handle:
                data=json.load(handle)
        except FileNotFoundError:return {'version':1,'revision':0,'accounts':{}}
        if (not isinstance(data,dict) or set(data)!={'version','revision','accounts'}
                or data['version']!=1 or type(data['revision']) is not int or not isinstance(data['accounts'],dict)
                or any(not re.fullmatch('[0-9a-f]{32}(:smsf)?',k) or not isinstance(v,dict) for k,v in data['accounts'].items())):
            raise ValueError('Invalid Bitaroo ledger storage.')
        return data
    def write(self,data):
        durable_json(self.path,data)
    def discard(self,keys=None):
        with storage_lock(self.config):
            data=self.read()
            drop=set(data['accounts']) if keys is None else set(keys)
            if drop&data['accounts'].keys():
                for k in drop:data['accounts'].pop(k,None)
                data['revision']+=1
                self.write(data)
    def dates(self):
        return {k:max(p['end'] for p in a['periods'].values())
                for k,a in self.read()['accounts'].items() if a.get('periods')}
    def ready(self):
        return {key for key,acct in self.read()['accounts'].items() if ready(acct)}


def ready(acct):
    return bool(acct.get('periods') or acct.get('bootstrap') or acct.get('annual_corrections'))


def report_set(core, account, *, corrected=True):
    report=core.ReportSet()
    fields={'AUD':(report.aud_rows,report.aud_start_bal,report.aud_close_bal),
            'BTC':(report.btc_rows,report.start_bal,report.close_bal)}
    for fy,p in sorted(account.get('periods',{}).items()):
        n=int(fy);start=date.fromisoformat(p['start']);end=date.fromisoformat(p['end'])
        report.ranges[n]=(start,end);report.years[n]=('Bitaroo statement','Bitaroo statement')
        for asset,(rows,opens,closes) in fields.items():
            opens[n]=money(p['opening'][asset]);closes[n]=money(p['closing'][asset])
            for r in p[asset.lower()]:
                rows.append(core.BitarooRow(dt(r['utc']).replace(tzinfo=None),r['type'],money(r['amount']),money(r['balance']),
                                            asset,'Bitaroo statement',0,r['trade_occurrence']))
        for t in p['trades']:
            report.trades.append(core.Trade(dt(t['utc']).replace(tzinfo=None),t['side'],
                                          money(t['qty']),money(t['aud']),ZERO,'Bitaroo statement',t['occurrence']))
        for utc,amounts in p['fees'].items():
            report.fee_rows[dt(utc).replace(tzinfo=None)].extend(money(a) for a in amounts)
    report.reconstruct_opening_lots()
    existing=max(report.ranges,default=None)
    closing={a:(fields[a][2][existing] if existing is not None else ZERO) for a in fields}
    occurrences=Counter((t.dt,t.side) for t in report.trades)
    for e in sorted(account.get('events',{}).values(),key=lambda r:(r['utc'],r['id'])):
        if not e.get('appended',True):continue
        when=dt(e['utc']);fy=yyyy(when)-1;day=when.astimezone(AU).date();stamp=when.replace(tzinfo=None)
        if fy not in report.ranges:
            report.ranges[fy]=(date(fy,7,1),day);report.years[fy]=('Bitaroo API','Bitaroo API')
            for a in fields:fields[a][1][fy]=closing[a];fields[a][2][fy]=closing[a]
        else:report.ranges[fy]=(report.ranges[fy][0],max(report.ranges[fy][1],day))
        occ=None
        if e['type']=='trade':
            occ=occurrences[(stamp,e['side'])];occurrences[(stamp,e['side'])]+=1
            gross=(money(e['qty'])*money(e['price'])).quantize(Decimal('.01'))
            report.trades.append(core.Trade(stamp,e['side'],money(e['qty']),gross,ZERO,'Bitaroo API',occ))
            if e['side']=='sell' and money(e['fee'])<0:report.fee_rows[stamp].append(-money(e['fee']))
        for asset, kind, amount in movement_rows(e):
            rows,_,closes=fields[asset];closing[asset]+=amount;closes[fy]=closing[asset]
            rows.append(core.BitarooRow(stamp,kind,amount,closing[asset],asset,'Bitaroo API',0,occ if asset=='BTC' and kind in {'Buy Bitcoin','Sell Bitcoin'} else None))
    if not report.ranges and account.get('bootstrap')=='empty':
        checked=datetime.fromtimestamp(account.get('last_success') or time.time(),timezone.utc).astimezone(AU).date()
        fy=checked.year-int(checked.month<7);report.ranges[fy]=(date(fy,7,1),checked)
        report.years[fy]=('Bitaroo API','Bitaroo API')
        for _,opens,closes in fields.values():opens[fy]=closes[fy]=ZERO
    if corrected and account.get('annual_corrections'):
        from bitaroo_annual_review import project
        project(report,account['annual_corrections'])
        report.opening_lots.clear()
        report.reconstruct_opening_lots()
    for rows,_,_ in fields.values():rows.sort(key=lambda r:r.dt)
    report.trades.sort(key=lambda t:(t.dt,t.occurrence))
    return report


def connection_status(account, configured, now):
    if not configured:
        return 'red', 'missing_key', 'Add a read-only Bitaroo API key.'
    state=account.get('state')
    if state in ('retry','failure'):
        return 'red', 'api_failed', account.get('message') or 'Bitaroo did not return the requested records.'
    if state=='ok' and 0 <= now-account.get('last_success',0) < SYNC_MAX_AGE:
        return 'green', '', ''
    if state=='ok':
        return 'red', 'check_overdue', 'No successful Bitaroo check in the last hour.'
    if state in ('gap','unverified','discrepancy','express'):
        message=account.get('message') or 'The recent Bitaroo records could not be verified.'
        if message=='Activity on the final statement day could not be verified.':
            message='Bitaroo will recheck the saved overlap and recent records.'
        return 'red', 'history_unverified', message
    return 'pending', 'checking', 'Waiting for the first successful Bitaroo check.'


def statuses(uid, ledgers, credentials, *, activity=None, years=None, now=None):
    from bitaroo_verification import view
    from bitaroo_annual_review import review_view
    now=time.time() if now is None else now
    data={}
    for kind in ACCOUNTS:
        acct=ledgers.get(key_for(uid,kind),{})
        configured=kind in credentials and acct.get('activated',False)
        enabled=acct.get('enabled',kind=='personal')
        if not enabled:
            status,issue,message='disabled','','Bitaroo account disabled.'
        else:
            status,issue,message=connection_status(acct,configured,now)
        fresh=0 <= now-acct.get('last_success',0) < SYNC_MAX_AGE
        key_health=('missing' if not configured else 'checking' if issue=='checking'
                    else 'error' if not fresh or issue=='api_failed' else 'working')
        history=[]
        if issue in ('history_unverified','api_failed'):
            for line in acct.get('history_details',[]):
                if (line!=message and not line.startswith(('statement end-date continuation:',
                        'Express completeness')) and 'verified matching fill(s)' not in line):
                    history.append(line)
        verification=view(acct,enabled,now=datetime.fromtimestamp(now,timezone.utc),extra_years=(years or {}).get(kind,()))
        data[kind]=dict(status=status,message=message,configured=configured,key_health=key_health,issue=issue,
                        ready=ready(acct) and (acct.get('bootstrap')!='empty' or bool(acct.get('periods'))),
                        history_details=history,
                        verification=verification,verified=status=='green' and verification['all_verified'],
                        verification_result=acct.get('verification_result'),
                        annual_review=review_view(acct.get('annual_review')))
    return {'verification_version':1,'key_controls_version':1,'annual_zip_version':1,'accounts':data,
            'activity':activity or {'active':False,'phase':'','lines':[]}}


class SyncService:
    def __init__(self,sessions,busy,fetch_factory=BitarooAPI):
        self.sessions=sessions;self.busy=busy;self.fetch_factory=fetch_factory
        self.ledgers=LedgerStore(sessions.preferences_path);self.keys=BitarooStore(sessions.preferences_path)
        self.stop=threading.Event();self.wake=threading.Event();self.lock=threading.RLock()
        self.phase={};self.epoch=0;self.thread=threading.Thread(target=self._loop,daemon=True,name='bitaroo-low-priority')
    def start(self):self.thread.start()
    def close(self):self.stop.set();self.wake.set();self.thread.join(2)
    def reset(self):
        with self.lock:self.epoch+=1;self.phase.clear()
        self.wake.set()
    def activity(self,uid):
        with self.lock:
            a=self.phase.get(uid,{'active':False,'phase':'','lines':[]})
            return dict(a,lines=list(a['lines']))
    def progress(self,uid,text,active=True):
        with self.lock:
            a=self.phase.setdefault(uid,{'lines':[]})
            a.update(active=active,phase=text)
            a['lines']=(a['lines']+[text])[-25:]
        with self.sessions.lock: live=list(self.sessions.sessions.values())
        for session in live:
            session.record_activity(text,user_id=uid)
    def _verification_context(self):
        from bitaroo_verification import grandfather
        from preferences import FamilyStore
        from statement_records import StatementRecords
        data=self.ledgers.read()
        family=FamilyStore(self.ledgers.config).snapshot()
        statements=StatementRecords(self.ledgers.config).read()['accounts']
        if grandfather(data['accounts'],family,statements):
            data['revision']+=1
            self.ledgers.write(data)
        return data,family,statements

    @staticmethod
    def _enabled(family,uid,kind,account):
        if 'enabled' in account:
            return account['enabled']
        runs=family.get('ownership_runs',{})
        latest=max(runs.values(),key=lambda run:run.get('completed_utc',''),default={})
        settings=latest.get('settings',{})
        setting='non_bitaroo_smsf' if kind=='smsf' else 'non_bitaroo'
        return family.get('bitaroo_accounts',{}).get(
            key_for(uid,kind),uid not in settings.get(setting,[uid] if kind=='smsf' else []))

    def _statuses(self,uid,data,family,statements,keys):
        from bitaroo_verification import legacy_years
        runs=family.get('ownership_runs',{})
        run=runs.get(uid,{})
        fields={'personal':'bitaroo_data','smsf':'bitaroo_smsf_data'}
        years={}
        accounts={}
        for kind,field in fields.items():
            ident=key_for(uid,kind)
            accounts[ident]=dict(data['accounts'].get(ident,{}))
            accounts[ident]['enabled']=self._enabled(family,uid,kind,accounts[ident])
            years[kind]=legacy_years(run.get(field,{}),statements.get(ident,{}).get('files',{}))
        result=statuses(uid,accounts,keys,activity=self.activity(uid),years=years)
        for kind,entry in result['accounts'].items():
            entry['ready'] |= bool(statements.get(key_for(uid,kind),{}).get('statement_date'))
        return result

    def notices(self):
        auth=self.sessions.auth
        with auth.lock,auth_lock(auth.path),storage_lock(self.ledgers.config):
            state=auth.read() or {}
            keys=self.keys.read(state['server_id']) if state.get('server_id') else {}
            data,family,statements=self._verification_context()
        pending=[]
        actions={'missing_key':'Add a read-only API key in Ownership.',
                 'api_failed':'The API key could not retrieve records. Check the connection in Ownership.',
                 'check_overdue':'The API has not returned records recently. Check the connection in Ownership.',
                 'history_unverified':'Recent API history could not be verified. Check the details in Ownership.'}
        for user in family['users']:
            uid=user['id']
            for kind,row in self._statuses(uid,data,family,statements,keys.get(uid,{}))['accounts'].items():
                if row['status']=='disabled':
                    continue
                label=f"{user['name']} · Bitaroo {'SMSF' if kind=='smsf' else 'Personal'}"
                common=dict(account_id=key_for(uid,kind),severity='red',target='ownership',dismissible=False)
                reason=row['issue']
                if reason in actions:
                    pending.append(dict(common,reason=reason,text=f'{label}. {actions[reason]}'))
                for year in row['verification']['years']:
                    if not year['verified']:
                        fy=year['year']
                        pending.append(dict(common,reason='financial_year',year=fy,
                                            text=f'{label}. Verify the {fy-1} - {fy} Financial Year in Ownership.'))
        return pending

    def _get(self,uid,state):
        with storage_lock(self.ledgers.config):
            data,family,statements=self._verification_context()
            keys=self.keys.read(state['server_id']).get(uid,{})
            return self._statuses(uid,data,family,statements,keys)

    def annual_request(self,session,token,uid,value):
        from copy import deepcopy
        import tax_core_v107 as core
        from bitaroo_annual_review import apply_one, differences, parse_zip, review_view, snapshot
        from bitaroo_verification import verified_years

        kind,action=value.get('kind'),value.get('annual_action')
        fields={'upload':{'year','zip'},'accept':{'review_id','discrepancy_id'},'page':{'review_id','page'}}
        if (kind not in ACCOUNTS or not isinstance(action,str) or action not in fields
                or set(value)!={'kind','annual_action'}|fields[action]):
            raise ValueError('Invalid Bitaroo annual review request.')
        ident=key_for(uid,kind)
        if action=='upload':
            year=value['year']
            statement=parse_zip(year,value['zip'])
            current=self.ledgers.read()['accounts'].get(ident,{})
            legacy=legacy_periods(self.ledgers.config,ident,'UTC') if not current.get('periods') else None
        else:
            if not all(isinstance(value[k],str) and re.fullmatch(r'[0-9a-f]{32}',value[k])
                       for k in fields[action]-{'page'}):
                raise ValueError('Invalid Bitaroo review identifier.')
            if action=='page' and (type(value['page']) is not int or not 0<=value['page']<=10000):
                raise ValueError('Invalid Bitaroo review page.')
        auth=self.sessions.auth
        with auth.lock,auth_lock(auth.path),storage_lock(self.ledgers.config):
            actual,_,_,state,_=authenticated_account(auth,session,token)
            if actual!=uid:
                raise VaultError(409,'The signed-in account changed.')
            data,family,statements=self._verification_context()
            account=data['accounts'].setdefault(ident,{})
            if not self._enabled(family,uid,kind,account):
                raise ValueError('Enable this Bitaroo account before changing its settings.')
            review=account.get('annual_review')
            if action!='upload' and (not review or review['id']!=value['review_id']):
                raise VaultError(409,'The review changed. Reopen the Bitaroo account.')
            if action=='page':
                return {'annual_review':review_view(review,value['page'])}

            if action=='upload':
                if legacy and not account.get('periods'):
                    account.update(import_periods(account,legacy))
                report=report_set(core,account)
                existing,api=snapshot(report,year)
                pending=differences(existing,api,statement)
                if len(pending)>200000:
                    raise ValueError('This Bitaroo review has too many differences to display.')
                raw,_=snapshot(report_set(core,account,corrected=False),year)
                review={'id':uuid.uuid4().hex,'year':year,'pending':pending,'statement':statement,
                        'raw':raw,'effective':existing}
                account['annual_review']=review
            else:
                year=review['year']
                item=next((row for row in review['pending'] if row['id']==value['discrepancy_id']),None)
                if item is None:
                    # A repeated click cannot apply the correction a second time.
                    keys=self.keys.read(state['server_id']).get(uid,{})
                    return self._statuses(uid,data,family,statements,keys)
                existing,_=snapshot(report_set(core,account),year)
                raw,_=snapshot(report_set(core,account,corrected=False),year)
                if raw!=review['raw'] or existing!=review['effective']:
                    raise VaultError(409,'The Bitaroo records changed. Upload the ZIP again to refresh the comparison.')
                updated=deepcopy(existing)
                apply_one(updated,item)
                review['pending'].remove(item)
                review['effective']=updated
                account.setdefault('annual_corrections',{})[str(year)]={
                    'base':raw,'current':updated,'statement':review['statement'] if not review['pending'] else None}

            years=verified_years(account)
            account.pop('verified_statement_year',None)
            if review['pending']:
                years.discard(year)
            else:
                years.add(year)
                if not account.get('periods') and not account.get('events'):
                    # Give a previously empty ledger an authoritative overlap anchor.
                    account['periods']={str(year-1):review['statement']}
                    account.get('annual_corrections',{}).pop(str(year),None)
                    account['next_sync']=0
                    account['generation']=uuid.uuid4().hex
            account['verified_statement_years']=sorted(years)
            account.pop('verification_result',None)
            # Validate the corrected projection before the atomic commit.
            if action=='accept':
                effective,_=snapshot(report_set(core,account),year)
                review['effective']=effective
            if not review['pending']:
                # Only the bounded review receipt is needed after completion.
                for field in ('statement','raw','effective'):
                    review.pop(field,None)
            data['revision']+=1
            self.ledgers.write(data)
            keys=self.keys.read(state['server_id']).get(uid,{})
            result=self._statuses(uid,data,family,statements,keys)
        self.wake.set()
        return result

    def request(self,session,token,value=None):
        auth=self.sessions.auth
        with auth.lock,auth_lock(auth.path):
            uid,_,_,state,_=authenticated_account(auth,session,token)
            if value is None:return self._get(uid,state)
            if 'reveal_key' in value:
                kind=value.get('kind')
                if set(value)!={'kind','reveal_key'} or value['reveal_key'] is not True or kind not in ACCOUNTS:
                    raise ValueError('Invalid saved key request.')
                with storage_lock(self.ledgers.config):
                    slot=self.keys.read(state['server_id']).get(uid,{}).get(kind,{})
                    account=self.ledgers.read()['accounts'].get(key_for(uid,kind),{})
                    from preferences import FamilyStore
                    family=FamilyStore(self.ledgers.config).snapshot()
                    key=slot.get('key') if account.get('activated') and self._enabled(family,uid,kind,account) else None
                return {'api_key':key}
        if 'annual_action' in value:
            return self.annual_request(session,token,uid,value)
        kind,key,enabled,files,zone=request_data(value)
        verifying=value.get('verify',False)
        verification=None
        ident=key_for(uid,kind)
        current=self.ledgers.read()['accounts'].get(ident,{})
        # Keep pre-upgrade accepted history as the continuity anchor, even if
        # the user only enters a key and doesn't re-upload their PDF files.
        legacy=legacy_periods(self.ledgers.config,ident,zone) if (files or key) and not current.get('periods') else None
        parsed=parse_statements(files,"Australia/Sydney" if verifying else zone,verification=verifying) if files else None
        comparison_fields=('periods','events','bootstrap','record_coverage_utc')
        if verifying:
            from bitaroo_verification import compare
            snapshot=self.ledgers.read()['accounts'].get(ident,{})
            expected={field:snapshot.get(field) for field in comparison_fields}
            reference=dict(snapshot)
            if legacy and not reference.get('periods'):
                reference.update(import_periods(reference,legacy))
            verification=compare(reference,parsed,datetime.now(timezone.utc))
        with auth.lock,auth_lock(auth.path),storage_lock(self.ledgers.config):
            current,_,_,state,_=authenticated_account(auth,session,token)
            if current!=uid:raise ValueError('The signed-in account changed.')
            server_id=state['server_id'];all_keys=self.keys.read(server_id);slots=all_keys.setdefault(uid,{})
            data,family,statements=self._verification_context()
            acct=data['accounts'].setdefault(ident,{})
            if (parsed is not None or key) and enabled is not True and not self._enabled(family,uid,kind,acct):
                raise ValueError('Enable this Bitaroo account before changing its settings.')
            if verifying:
                if {field:acct.get(field) for field in comparison_fields}!=expected:
                    raise VaultError(409,'Bitaroo records changed during verification. Select the same PDFs again.')
                from bitaroo_verification import verified_years
                years=verified_years(acct)
                years.update(verification['complete_years'])
                years.difference_update(verification['discrepant_years'])
                acct['verified_statement_years']=sorted(years)
                acct.pop('verified_statement_year',None)
                acct['verification_result']=verification
            else:
                if legacy and not acct.get('periods'):acct.update(import_periods(acct,legacy))
                if parsed is not None:acct.update(import_periods(acct,parsed))
            if enabled is not None:acct['enabled']=enabled
            if key is not None:
                if key and (slots.get(kind,{}).get('key')!=key or not acct.get('activated')):
                    slots[kind]={'key':key,'generation':uuid.uuid4().hex}
                    acct.update(activated=True,state='pending',message='Checking Bitaroo API key and history.',failures=0,last_success=0,needs_identity=True)
                elif not key:
                    slots.pop(kind,None);acct.update(activated=False,last_success=0,failures=0)
                self.keys.save(server_id,all_keys)
            if not verifying or key is not None:
                acct.update(generation=uuid.uuid4().hex,next_sync=0)
            data['revision']+=1;self.ledgers.write(data)
            result=self._statuses(uid,data,family,statements,slots)
            if verification is not None:
                result['verification_result']=verification
        self.wake.set()
        return result
    def _choose(self):
        auth=self.sessions.auth
        with auth.lock,auth_lock(auth.path),storage_lock(self.ledgers.config):
            state=auth.read() or {};server_id=state.get('server_id')
            if not server_id:return None
            keys=self.keys.read(server_id)
            data,family,_=self._verification_context()
            ledgers=data['accounts']
            existing={u['id'] for u in family['users']}
            choices=[]
            for uid,slots in keys.items():
                if uid not in existing:continue
                for kind,key in slots.items():
                    account=ledgers.get(key_for(uid,kind),{})
                    due=account.get('next_sync',0)
                    if (account.get('state')=='gap' and not account.get('continuity_check_version')
                            or account.get('message')=='Activity on the final statement day could not be verified.'):
                        due=0
                    if account.get('activated') and self._enabled(family,uid,kind,account) and due<=time.time():
                        choices.append((due,uid,kind,key,account,server_id))
            return min(choices,key=lambda item:item[:3]) if choices else None
    def _loop(self):
        try:__import__('os').setpriority(__import__('os').PRIO_PROCESS,0,19)
        except OSError:pass
        # Allow payment/trade refreshes to defer to interactive server work.
        while not self.stop.is_set():
            try:
                if not self.busy() and (item:=self._choose()) is not None:self._run(*item[1:])
            except (ArithmeticError,AttributeError,KeyError,OSError,TypeError,ValueError):
                pass
            self.wake.wait(15);self.wake.clear()
    def _run(self,uid,kind,key,account,server_id):
        auth=self.sessions.auth;ident=key_for(uid,kind)
        with self.lock:epoch=self.epoch
        message='Bitaroo background update ended.'
        def pause(wait):
            if self.stop.wait(wait):raise FetchError('Bitaroo sync stopped.')
            while self.busy() and not self.stop.wait(3):pass
            if self.stop.is_set():raise FetchError('Bitaroo sync stopped.')
        try:
            with self.lock:self.phase.pop(uid,None)
            self.progress(uid,'Bitaroo background update started.')
            now=datetime.now(timezone.utc)
            first=None
            if account.get('last_success') and not account.get('needs_identity'):
                first=max(MIN_FY_END,yyyy(datetime.fromtimestamp(account['last_success'],timezone.utc))-1)
            candidate=self.fetch_factory(key['key'],pause=pause).fetch(first_fy=first,today=now,progress=lambda s:self.progress(uid,s))
            # A recent-only funding sweep cannot certify an empty account.
            if not candidate['historical_funding'] and not account.get('periods') and account.get('bootstrap')=='empty' and not candidate['trades'] and not candidate['payments']:
                candidate['historical_funding']=True  # the initial sweep was complete
            self.progress(uid,'Reconciling Bitaroo history and checking for duplicates.')
            details=[]
            patch,code,message=reconcile(account,candidate,now,diagnostic=details.append)
            for reason in details:
                self.progress(uid,'Bitaroo reconciliation: '+reason)
            changes=dict(state=code,message=message,history_details=details,
                         order_book_continuity_verified=False,continuity_check_version=1,failures=0,last_success=time.time(),next_sync=time.time()+SYNC_INTERVAL)
            if patch is not None:changes.update(patch,needs_identity=False)
        except (ArithmeticError,AttributeError,KeyError,OSError,TypeError,ValueError,FetchError,HTTPException,RecursionError) as exc:
            failures=account.get('failures',0)+1
            message=str(exc) if isinstance(exc,FetchError) else 'Bitaroo returned incomplete data or could not be reached. The server will retry.'
            changes=dict(state='failure',message=message,history_details=[],continuity_check_version=1,
                         failures=failures,next_sync=time.time()+min(SYNC_INTERVAL,300*2**min(failures,3)))
        try:
            if self.stop.is_set():return
            with self.sessions.profile_gate.access(False),auth.lock,auth_lock(auth.path),storage_lock(self.ledgers.config):
                if self.epoch!=epoch or (auth.read() or {}).get('server_id')!=server_id:return
                actual=self.keys.read(server_id).get(uid,{}).get(kind)
                if actual!=key:return
                data=self.ledgers.read();row=data['accounts'].setdefault(ident,{})
                if row.get('generation')!=account.get('generation'):return
                row.update(changes);data['revision']+=1;self.ledgers.write(data)
        finally:
            if self.epoch==epoch:self.progress(uid,message,active=False)
