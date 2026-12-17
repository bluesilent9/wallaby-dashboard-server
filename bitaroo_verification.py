"""Compare published statement movements and stored account records without writing either."""
from collections import Counter, defaultdict
from datetime import date, datetime, timezone

MOVEMENT_TYPES = {
    'Buy Bitcoin','Sell Bitcoin','Buy Fee','Sell Fee','Trade Rebate',
    'Deposit','Withdrawal','Deposit Fee','Withdrawal Fee','Express Buy','Express Sell',
}


def movement_breakdown(rows):
    counts = Counter()
    for kind, count in rows:
        if count:
            counts[kind if kind in MOVEMENT_TYPES else 'Other movements'] += count
    return ', '.join(f'{name}: {count}' for name, count in sorted(counts.items()))


def annual_year(now):
    from bitaroo_api_sync import AU
    local = now.astimezone(AU)
    return local.year - (local.month < 7)


def year_label(end_year):
    return f'{end_year - 1}–{end_year % 100:02d}'


def compare(account, incoming, now):
    from bitaroo_api_sync import AU, dt, money, movement_rows
    target = annual_year(now)
    details = []
    mismatch = False
    complete_years = []
    discrepant_years = []
    periods = account.get('periods', {})
    stored_from_api = account.get('record_coverage_utc')
    starts = [date.fromisoformat(p['start']) for p in periods.values()]
    if account.get('bootstrap') in {'funded','empty'}:
        starts.append(date(2019, 7, 1))
    # Index appended records once. Previously matched API records duplicate PDF
    # movements already represented by the saved statement.
    additions = defaultdict(list)
    for event in account.get('events', {}).values():
        if event.get('appended', True):
            when = dt(event['utc'])
            for asset, kind, amount in movement_rows(event):
                additions[asset].append((when, kind, amount, event['type']))
    for year, new in sorted(incoming.items()):
        fy = int(year) + 1
        start, end = (date.fromisoformat(new[k]) for k in ('start','end'))
        saved = periods.get(year)
        saved_start = date.fromisoformat(saved['start']) if saved else None
        saved_end = date.fromisoformat(saved['end']) if saved else None
        prefix = f'FY {year_label(fy)} ({start.isoformat()} to {end.isoformat()})'
        saved_full = bool(saved and saved_start <= start and saved_end >= end)
        year_mismatch = False
        exact = True
        for asset in ('AUD','BTC'):
            supplied = [(dt(row['utc']), row['type'], money(row['amount']))
                        for row in new[asset.lower()]]
            prior = Counter((dt(row['utc']), row['type'], money(row['amount']))
                            for row in saved[asset.lower()]
                            if start <= dt(row['utc']).date() <= end) if saved else Counter()
            used = Counter(supplied)
            common = prior & used
            pdf_left = used - common
            saved_left = prior - common
            missing_types = Counter()
            for (_, kind, _), count in saved_left.items():
                missing_types[kind] += count
            missing = sum(missing_types.values())
            ambiguous = 0
            candidates = defaultdict(list)
            for row in pdf_left:
                candidates[row[1:]].append(row)
            # Match payment posting times and order fills using the same bounded
            # timestamp windows as sync, preferring an exact recorded second.
            pending = [row for row in additions[asset] if start <= row[0].date() <= end]
            pending.sort(key=lambda row: (not bool(pdf_left[(row[0].replace(microsecond=0), *row[1:3])]), row[0]))
            for when, kind, amount, event_type in pending:
                limit = 2 if event_type == 'trade' else 12 * 3600
                same = [r for r in candidates[(kind, amount)]
                        if pdf_left[r] and abs((r[0] - when).total_seconds()) <= limit]
                exact_second = [r for r in same if r[0].replace(microsecond=0) == when.replace(microsecond=0)]
                options = exact_second or same
                if len(options) == 1:
                    pdf_left[options[0]] -= 1
                elif options:
                    ambiguous += 1
                else:
                    missing += 1
                    missing_types[kind] += 1
            extra = sum(pdf_left.values())
            exact &= not (missing or extra or ambiguous)
            express = sum(n for (_, kind, _), n in pdf_left.items() if kind.startswith('Express'))
            year_mismatch |= bool(missing or extra and saved_full)
            if extra and not saved_full and not any(
                    saved_start and saved_start <= row[0].date() <= saved_end and count
                    for row,count in pdf_left.items()):
                details.append(f'{prefix} {asset}: some PDF rows fall outside independently stored coverage.')
            elif extra and saved:
                year_mismatch = True
            if missing or extra or ambiguous:
                details.append(f'{prefix} {asset}: {missing} stored movement(s) missing from the PDFs, '
                               f'{extra} PDF movement(s) missing from stored records, {ambiguous} ambiguous match(es).')
                if missing:
                    details.append(f'{asset} stored-only: {movement_breakdown(missing_types.items())}.')
                if extra:
                    breakdown=movement_breakdown((kind, count) for (_, kind, _), count in pdf_left.items())
                    details.append(f'{asset} PDF-only: {breakdown}.')
            else:
                details.append(f'{prefix} {asset}: all {len(supplied)} movements match in both directions.')
            if express:
                details.append(f'{asset}: {express} unmatched Express movement(s). Order-book sync cannot supply Express history.')
            for field, boundary in (('opening', start), ('closing', end)):
                saved_boundary = saved_start if field == 'opening' else saved_end
                if saved_boundary == boundary and money(new[field][asset]) != money(saved[field][asset]):
                    year_mismatch = True
                    details.append(f'{prefix} {asset}: {field} balance differs from the stored statement.')
        full_year = (start == date(fy - 1, 7, 1) and end == date(fy, 6, 30))
        # A verified incremental bridge must start within this FY or earlier
        # and reach its end. A date from a failed reconciliation is ineligible.
        coverage = bool(stored_from_api and starts and min(starts) <= start
                        and dt(stored_from_api).astimezone(AU).date() > end)
        if fy <= target and full_year and (saved_full or coverage) and exact and not year_mismatch:
            complete_years.append(fy)
        if year_mismatch and fy <= target:
            discrepant_years.append(fy)
        if not full_year:
            details.append(f'{prefix}: the PDFs do not cover the entire financial year.')
        elif not (saved_full or coverage):
            details.append(f'{prefix}: stored coverage through year end could not be established.')
        mismatch |= year_mismatch
    status = 'discrepancy' if mismatch else 'verified' if len(complete_years) == len(incoming) else 'partial'
    return {'status':status, 'financial_year':year_label(target), 'year':target, 'details':details[:40],
            'complete_years':complete_years, 'discrepant_years':discrepant_years}


def recorded_years(account):
    from bitaroo_api_sync import dt, yyyy
    years = {int(start) + 1 for start in account.get('periods', {})}
    years.update(yyyy(dt(event['utc'])) for event in account.get('events', {}).values())
    return years


def verified_years(account):
    years = set(account.get('verified_statement_years', []))
    legacy = account.get('verified_statement_year')
    if type(legacy) is int:
        years.add(legacy)
    return years


def legacy_years(ownership, files):
    from re import fullmatch
    years = set()
    for key in ownership.get('periods', {}):
        match = fullmatch(r'(\d{4})-(?:\d{2}|\d{4})', key)
        if match:
            years.add(int(match[1]) + 1)
    for name in files:
        if name.endswith('-AUD.pdf') and name.removesuffix('-AUD.pdf') + '-BTC.pdf' in files:
            years.add(int(name[:4]) + 1)
    return years


def grandfather(accounts, family, statement_accounts):
    from bitaroo_api_sync import key_for
    changed = False
    for name in ('david', 'marina'):
        matches = [u['id'] for u in family['users'] if u.get('name', '').strip().casefold() == name]
        if len(matches) != 1:
            continue
        uid = matches[0]
        for kind, field in (('personal', 'bitaroo_data'), ('smsf', 'bitaroo_smsf_data')):
            ident = key_for(uid, kind)
            account = accounts.setdefault(ident, {})
            if account.get('verification_grandfathered'):
                continue
            ownership = family.get('ownership_runs', {}).get(uid, {}).get(field, {})
            files = statement_accounts.get(ident, {}).get('files', {})
            years = recorded_years(account) | legacy_years(ownership, files)
            # This transition covers years completed at the introduction of the feature.
            account['verified_statement_years'] = sorted(verified_years(account) | {y for y in years if y <= 2026})
            account['verification_grandfathered'] = True
            changed = True
    return changed


def view(account, enabled, now=None, *, extra_years=()):
    year = annual_year(now or datetime.now(timezone.utc))
    verified = verified_years(account)
    applicable = (recorded_years(account) | verified | set(extra_years)) if enabled else set()
    years = [{'year':y, 'verified':y in verified} for y in sorted(applicable) if y <= year]
    all_verified = all(row['verified'] for row in years)
    # Retain the original latest-year fields for older Desktop builds.
    return {'financial_year':year_label(year), 'due':enabled and year not in verified,
            'status':'disabled' if not enabled else 'verified' if all_verified else 'due',
            'years':years, 'all_verified':enabled and all_verified}
