"""Owner-approved corrections derived from a complete Bitaroo statement pair."""
import base64
import binascii
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import PurePosixPath
import re
import stat
import tempfile
import uuid
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

MAX_ARCHIVE = 12 * 1024 * 1024
MAX_PDF = 16 * 1024 * 1024
PAGE_SIZE = 20
TRANSACTIONS = {'Buy Bitcoin', 'Sell Bitcoin', 'Express Buy', 'Express Sell'}


def bounds(year):
    return date(year - 1, 7, 1), date(year, 6, 30)


def parse_zip(year, encoded):
    import tax_core_v107 as core
    from bitaroo_api_sync import parse_statements
    from bitaroo_verification import annual_year
    if type(year) is not int or not 2020 <= year <= annual_year(datetime.now(timezone.utc)):
        raise ValueError('Choose a completed financial year.')
    if not isinstance(encoded, str) or len(encoded) > ((MAX_ARCHIVE + 2) // 3) * 4:
        raise ValueError('Select one Bitaroo ZIP up to 12 MiB.')
    files = []
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_ARCHIVE:
            raise ValueError('Select one Bitaroo ZIP up to 12 MiB.')
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) != 2:
                raise ValueError('The ZIP must contain exactly one AUD PDF and one BTC PDF.')
            for index, info in enumerate(entries):
                path = PurePosixPath(info.filename)
                mode = stat.S_IFMT(info.external_attr >> 16)
                if (path.is_absolute() or '..' in path.parts or '\\' in info.filename
                        or path.suffix.lower() != '.pdf' or info.is_dir()
                        or mode not in (0, stat.S_IFREG) or info.flag_bits & 1
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or not 0 < info.file_size <= MAX_PDF):
                    raise ValueError('The ZIP must contain two readable, unencrypted statement PDFs.')
                with archive.open(info) as source:
                    data = source.read(MAX_PDF + 1)
                if len(data) > MAX_PDF or not data.startswith(b'%PDF-'):
                    raise ValueError('The ZIP must contain two readable, unencrypted statement PDFs.')
                files.append((f'statement-{index}.pdf', data))
    except (BadZipFile, binascii.Error, RuntimeError, NotImplementedError, OSError, EOFError) as exc:
        raise ValueError('The Bitaroo ZIP is not readable.') from exc
    sides = set()
    with tempfile.TemporaryDirectory(prefix='wallaby-annual-') as folder:
        from pathlib import Path
        for name, data in files:
            path = Path(folder) / name
            path.write_bytes(data)
            try:
                reader = core.PdfReader(path)
                if reader.is_encrypted or not 1 <= len(reader.pages) <= 600:
                    raise ValueError
                first = core.clean_text(reader.pages[0].extract_text(extraction_mode='layout') or '')
                side, _, start, end = core.inspect_bitaroo_statement(path)
            except Exception as exc:
                raise ValueError('The ZIP does not contain readable Bitaroo AUD and BTC statements.') from exc
            date_range = core.RANGE_RE.search(first)
            date_zone = re.match(r'\s*\(([^()]+)\)', first[date_range.end():]) if date_range else None
            table_zones = re.findall(r'Date\s*&\s*Time\s*\(([^()]+)\)', first, re.I)
            if not date_zone or date_zone[1] != 'UTC' or any(zone != 'UTC' for zone in table_zones):
                raise ValueError('Both Bitaroo PDFs must be exported in UTC.')
            if (start, end) != bounds(year):
                raise ValueError(f'Both PDFs must cover 1 July {year-1} to 30 June {year}.')
            sides.add(side)
    if sides != {'AUD','BTC'}:
        raise ValueError('The ZIP must contain exactly one AUD PDF and one BTC PDF.')
    statement=parse_statements(files, 'UTC', verification=True)[str(year-1)]
    from bitaroo_api_sync import dt
    start,end=bounds(year)
    if any(not start<=dt(row['utc']).date()<=end for asset in ('aud','btc') for row in statement[asset]):
        raise ValueError('Both PDFs must contain movements within the selected UTC financial year.')
    return statement


def number(value):
    from bitaroo_api_sync import money
    return format(money(value).normalize(), 'f')


def movement(asset, when, kind, amount):
    from bitaroo_api_sync import dt
    return asset, dt(when).isoformat(), kind, number(amount)


def snapshot(report, year):
    start, end = bounds(year)
    rows = []
    api_rows = []
    opening = {}
    for asset, values, starts, closes in (
            ('AUD',report.aud_rows,report.aud_start_bal,report.aud_close_bal),
            ('BTC',report.btc_rows,report.start_bal,report.close_bal)):
        prior = max((fy for fy in closes if fy < year-1),default=None)
        opening[asset] = number(starts.get(year-1,closes.get(prior,'0')))
        for row in values:
            if start <= row.dt.date() <= end:
                key = movement(asset,row.dt.replace(tzinfo=timezone.utc).isoformat(),row.tx_type,row.amount)
                rows.append(key)
                if row.source_file == 'Bitaroo API':
                    api_rows.append(key)
    return {'rows':[list(row) for row in sorted(rows)],'opening':opening}, Counter(api_rows)


def differences(before, api, statement):
    from bitaroo_api_sync import dt
    current = Counter(tuple(row) for row in before['rows'])
    expected = Counter(movement(asset,row['utc'],row['type'],row['amount'])
                       for asset in ('AUD','BTC') for row in statement[asset.lower()])
    old = current - expected
    new = expected - current
    # A uniquely matched API posting can differ slightly from the statement.
    options = defaultdict(list)
    for row in new:
        options[(row[0],row[2],row[3])].append(row)
    for row, count in sorted(old.items()):
        if not api[row]:
            continue
        asset, when, kind, amount = row
        tolerance = 2 if kind in TRANSACTIONS or 'Buy' in kind or 'Sell' in kind else 12*3600
        matches = [candidate for candidate in options[(asset,kind,amount)]
                   if new[candidate] and abs((dt(when)-dt(candidate[1])).total_seconds()) <= tolerance]
        if len(matches) == 1:
            chosen = matches[0]
            if sum(1 for other in old if old[other] and api[other] and
                   (other[0],other[2],other[3]) == (asset,kind,amount)
                   and abs((dt(other[1])-dt(chosen[1])).total_seconds()) <= tolerance) == 1:
                taken = min(count,api[row],new[chosen])
                old[row] -= taken
                new[chosen] -= taken
    # Same time and type are displayed together across the two statement assets.
    groups = defaultdict(lambda: {'old':[], 'new':[]})
    for side, items in (('old',old),('new',new)):
        for (asset,when,kind,amount), count in sorted(items.items()):
            if count:
                groups[(when,kind)][side].append([asset,when,kind,amount,count])
    result = []
    for (when,kind),group in sorted(groups.items()):
        for index in range(0,max(len(group['old']),len(group['new'])),4):
            result.append({'id':uuid.uuid4().hex,'when':when,'kind':kind,
                           'old':group['old'][index:index+4],'new':group['new'][index:index+4]})
    for asset in ('AUD','BTC'):
        target = number(statement['opening'][asset])
        if target != before['opening'][asset]:
            result.insert(0,{'id':uuid.uuid4().hex,'when':statement['start'],'kind':'Opening balance',
                             'asset':asset,'old_amount':before['opening'][asset],'new_amount':target})
    return result


def summary(rows):
    return ', '.join(f'{asset} {amount}' + (f' × {count}' if count>1 else '')
                     for asset,_,_,amount,count in rows)


def review_view(review, page=0):
    if not review:
        return None
    pending = review['pending']
    page = min(page,max(0,(len(pending)-1)//PAGE_SIZE))
    rows = []
    for item in pending[page*PAGE_SIZE:(page+1)*PAGE_SIZE]:
        if 'asset' in item:
            before,after=(f"{item['asset']} {item[k]}" for k in ('old_amount','new_amount'))
        else:
            before,after=summary(item['old']),summary(item['new'])
        rows.append({'id':item['id'],'when':item['when'],'kind':item['kind'],
                     'before':before,'after':after})
    return {'id':review['id'],'year':review['year'],'rows':rows,'pending':len(pending),'page':page}


def project(report, corrections):
    """Apply accepted owner corrections to the same ledger used in balances and CGT."""
    from bitaroo_api_sync import dt, money
    import tax_core_v107 as core
    for year, projection in sorted(corrections.items()):
        year = int(year)
        start,end = bounds(year)
        before,_ = snapshot(report,year)
        reference = projection['base']
        amended = projection['current']
        pdf = projection.get('statement')
        if before == reference and pdf is not None:
            rows = {
                asset:[core.BitarooRow(dt(r['utc']).replace(tzinfo=None),r['type'],money(r['amount']),
                                       money(r['balance']),asset,'Verified Bitaroo statement',0,r['trade_occurrence'])
                       for r in pdf[asset.lower()]] for asset in ('AUD','BTC')
            }
            opening = {asset:money(value) for asset,value in pdf['opening'].items()}
            closing = {asset:money(value) for asset,value in pdf['closing'].items()}
            trades = [core.Trade(dt(t['utc']).replace(tzinfo=None),t['side'],money(t['qty']),money(t['aud']),
                                 money('0'),'Verified Bitaroo statement',t['occurrence']) for t in pdf['trades']]
            fees = {dt(when).replace(tzinfo=None):[money(value) for value in values]
                    for when,values in pdf['fees'].items()}
        else:
            current = Counter(tuple(row) for row in before['rows'])
            raw = Counter(tuple(row) for row in reference['rows'])
            corrected = Counter(tuple(row) for row in amended['rows'])
            removed = raw - corrected
            if removed-current:
                raise ValueError('Saved Bitaroo records changed after an approved financial-year correction.')
            current = (current-removed) + (corrected-raw)
            rows = {'AUD':[],'BTC':[]}
            opening = {asset:money(amended['opening'][asset] if amended['opening'][asset]!=reference['opening'][asset]
                                   else before['opening'][asset]) for asset in rows}
            closing = dict(opening)
            for (asset,when,kind,amount), count in sorted(current.items()):
                amount = money(amount)
                for _ in range(count):
                    closing[asset] += amount
                    rows[asset].append(core.BitarooRow(dt(when).replace(tzinfo=None),kind,amount,closing[asset],
                                                       asset,'Corrected Bitaroo history',0))
            trades = core.pair_trades(rows['AUD'],rows['BTC'])
            fees = core.sell_fees(rows['AUD'])
        for asset,values,starts,closes in (
                ('AUD',report.aud_rows,report.aud_start_bal,report.aud_close_bal),
                ('BTC',report.btc_rows,report.start_bal,report.close_bal)):
            values[:] = [r for r in values if not start <= r.dt.date() <= end] + rows[asset]
            starts[year-1],closes[year-1]=opening[asset],closing[asset]
        if pdf:
            report.ranges[year-1]=(start,end)
            report.years[year-1]=('Verified Bitaroo statement','Verified Bitaroo statement')
        elif year-1 not in report.ranges:
            observed=max((r.dt.date() for asset in rows for r in rows[asset]), default=start)
            report.ranges[year-1]=(start,observed)
            report.years[year-1]=('Corrected Bitaroo history','Corrected Bitaroo history')
        report.trades[:]=[t for t in report.trades if not start<=t.dt.date()<=end]+trades
        for when in list(report.fee_rows):
            if start<=when.date()<=end:
                del report.fee_rows[when]
        report.fee_rows.update(fees)


def apply_one(snapshot, item):
    if 'asset' in item:
        snapshot['opening'][item['asset']] = item['new_amount']
        return
    rows=Counter(tuple(row) for row in snapshot['rows'])
    removed=Counter({tuple(row[:4]):row[4] for row in item['old']})
    if removed-rows:
        raise ValueError('The records changed. Upload the ZIP again.')
    added=Counter({tuple(row[:4]):row[4] for row in item['new']})
    snapshot['rows']=[list(row) for row in sorted(((rows-removed)+added).elements())]
