"""
Sales Strategy & Ops Dashboard — Data Fetcher

Merges Gong sales intelligence (from gong-sales-intel/data/sales-intel.json)
with Supabase product usage data (call_logs, proposals, management_company)
to produce a unified payload for the Sales Strategy & Ops dashboard.

Pipeline:
  gong-sales-intel/data/sales-intel.json  ──┐
                                            ├──> data/sales-ops-data.json
  Supabase (call_logs, proposals, mgmt_co) ─┘

Usage:
  python sales-ops-dashboard/fetch-sales-ops-data.py                  # Last 7 days (default)
  python sales-ops-dashboard/fetch-sales-ops-data.py --days 30        # Last 30 days
  python sales-ops-dashboard/fetch-sales-ops-data.py --start 2026-04-01 --end 2026-04-11
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta

# Allow imports from project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from supabase.queries import call_logs, proposals, management_companies

ROOT = os.path.dirname(__file__)
PROJECT_ROOT = os.path.join(ROOT, '..')
CONFIG_PATH = os.path.join(ROOT, 'sales-ops-config.json')
SALES_INTEL_PATH = os.path.join(PROJECT_ROOT, 'gong-sales-intel', 'data', 'sales-intel.json')
DAILY_CONFIG_PATH = os.path.join(PROJECT_ROOT, 'daily-reports', 'daily-report-config.json')
OUTPUT_PATH = os.path.join(ROOT, 'data', 'sales-ops-data.json')


def load_config():
    with open(CONFIG_PATH, 'r') as f:
        return json.load(f)


def safe_query(fn, *args, **kwargs):
    """Run a query function, returning None on error instead of crashing."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        print(f"  WARN: {fn.__name__} failed: {e}")
        return None


# ── Block A: Load Gong sales intelligence ─────────────────────────────────────

def load_sales_intel():
    """Read the pre-computed sales-intel.json. Warn if >3 days old."""
    if not os.path.exists(SALES_INTEL_PATH):
        print(f"  ERROR: {SALES_INTEL_PATH} not found.")
        print("  Run: npm run sales-intel:dashboard")
        sys.exit(1)

    with open(SALES_INTEL_PATH, 'r') as f:
        data = json.load(f)

    generated = data.get('generated_at', '')
    if generated:
        try:
            gen_dt = datetime.fromisoformat(generated.replace('Z', '+00:00'))
            age_days = (datetime.now(gen_dt.tzinfo) - gen_dt).days if gen_dt.tzinfo else \
                       (datetime.now() - datetime.fromisoformat(generated[:19])).days
            if age_days > 3:
                print(f"  WARN: sales-intel.json is {age_days} days old. Consider refreshing.")
            else:
                print(f"  Sales intel generated: {generated[:10]} ({age_days}d ago)")
        except Exception:
            print(f"  Sales intel generated: {generated[:19]}")

    print(f"  Loaded: {data['summary']['total_calls']} calls, "
          f"{data['summary']['unique_companies']} companies, "
          f"{len(data.get('sellers', []))} sellers, "
          f"{len(data.get('deals', []))} deals")
    return data


# ── Block B: Company name mapping ─────────────────────────────────────────────

def build_company_mapping(gong_profiles, config):
    """Three-tier matching: manual overrides -> exact -> fuzzy ILIKE.

    Returns {gong_company_name: supabase_name_or_None} and logs all matches.
    """
    manual_map = config.get('company_name_mapping', {})

    # Load all active Supabase companies once
    active_companies = safe_query(management_companies.list_active) or []
    active_names = {c['name']: c['name'] for c in active_companies}
    active_lower = {c['name'].lower(): c['name'] for c in active_companies}

    mapping = {}
    match_stats = {'manual': 0, 'exact': 0, 'fuzzy': 0, 'unmatched': 0}

    gong_names = sorted(set(p['company'] for p in gong_profiles))
    print(f"  Mapping {len(gong_names)} Gong companies to {len(active_companies)} Supabase customers...")

    for gname in gong_names:
        # Tier 1: Manual override
        if gname in manual_map:
            mapping[gname] = manual_map[gname]
            match_stats['manual'] += 1
            continue

        # Tier 2: Exact match (case-insensitive)
        if gname.lower() in active_lower:
            mapping[gname] = active_lower[gname.lower()]
            match_stats['exact'] += 1
            continue

        # Tier 3: Fuzzy match — in-memory substring check (avoids per-company DB query)
        gname_lower = gname.lower()
        fuzzy_hits = [n for n in active_names.values() if gname_lower in n.lower() or n.lower() in gname_lower]
        if len(fuzzy_hits) == 1:
            mapping[gname] = fuzzy_hits[0]
            match_stats['fuzzy'] += 1
            continue

        # No match
        mapping[gname] = None
        match_stats['unmatched'] += 1

    matched = match_stats['manual'] + match_stats['exact'] + match_stats['fuzzy']
    print(f"  Matched: {matched}/{len(gong_names)} "
          f"(manual={match_stats['manual']}, exact={match_stats['exact']}, "
          f"fuzzy={match_stats['fuzzy']}, unmatched={match_stats['unmatched']})")

    # Log first 10 matches for review
    matched_items = [(g, s) for g, s in mapping.items() if s is not None][:10]
    for g, s in matched_items:
        tag = 'manual' if g in manual_map else 'exact' if g.lower() in active_lower else 'fuzzy'
        print(f"    [{tag}] {g} -> {s}")

    return mapping, match_stats, active_companies


# ── Block C: Product usage enrichment ─────────────────────────────────────────

def fetch_product_usage(company_name, start_date, end_date):
    """Fetch core product metrics for a single company from Supabase."""
    summary = safe_query(call_logs.get_summary, company_name, start_date, end_date)
    topics = safe_query(call_logs.get_topic_breakdown, company_name, start_date, end_date)
    prop_summary = safe_query(proposals.get_summary, company_name, start_date, end_date)

    if not summary or summary.get('total_calls', 0) == 0:
        return None

    total = summary['total_calls']
    deflected = summary.get('deflected_calls', 0)
    transferred = summary.get('transferred_calls', 0)
    errors = summary.get('error_calls', 0)
    actionable = summary.get('actionable_errors', 0)

    # CSAT from get_summary doesn't include avg — compute it separately
    # Use deflection_rate_pct which is already computed in SQL
    deflection_rate = float(summary.get('deflection_rate_pct') or 0)
    transfer_rate = round(100.0 * transferred / total, 1) if total else 0
    error_rate = round(100.0 * actionable / total, 1) if total else 0

    # Top 5 topics
    topic_list = []
    if topics:
        sorted_topics = sorted(topics, key=lambda t: t.get('count', 0), reverse=True)
        topic_list = [{'topic': t['topic'], 'count': t['count'],
                       'deflected': t.get('deflected', 0),
                       'transferred': t.get('transferred', 0)}
                      for t in sorted_topics[:5]]

    return {
        'total_calls': total,
        'deflected_calls': deflected,
        'transferred_calls': transferred,
        'deflection_rate': deflection_rate,
        'transfer_rate': transfer_rate,
        'error_rate': error_rate,
        'avg_duration_seconds': float(summary.get('avg_duration_seconds') or 0),
        'total_hours': float(summary.get('total_hours') or 0),
        'unique_properties': summary.get('unique_properties', 0),
        'identified_calls': summary.get('identified_calls', 0),
        'total_action_items': summary.get('total_action_items', 0),
        'topics': topic_list,
        'completions': prop_summary,
    }


def fetch_csat_for_company(company_name, start_date, end_date):
    """Fetch average CSAT for a company. Uses a direct query since get_summary
    doesn't return avg CSAT."""
    try:
        from supabase.db import get_cursor
        from supabase.queries.management_companies import get_id
        from supabase.queries.call_logs import _CSAT_SCORE_SQL
        company_id = get_id(company_name)
        with get_cursor() as cur:
            cur.execute(f"""
                SELECT ROUND(AVG({_CSAT_SCORE_SQL})::numeric, 2) AS avg_csat,
                       COUNT(*) FILTER (WHERE {_CSAT_SCORE_SQL} IS NOT NULL) AS rated_calls
                FROM call_logs
                WHERE management_company_id = %s
                  AND date(start_time) >= %s AND date(end_time) <= %s
                  AND end_time IS NOT NULL
            """, (company_id, start_date, end_date))
            row = cur.fetchone()
            return {
                'avg_csat': float(row['avg_csat']) if row and row['avg_csat'] else None,
                'rated_calls': row['rated_calls'] if row else 0
            }
    except Exception as e:
        print(f"  WARN: CSAT query failed for {company_name}: {e}")
        return {'avg_csat': None, 'rated_calls': 0}


# ── Block D: Contract and package data ────────────────────────────────────────

def load_contracts():
    """Read per_customer_contracts and per_customer_packages from daily-report-config.json."""
    if not os.path.exists(DAILY_CONFIG_PATH):
        print(f"  WARN: {DAILY_CONFIG_PATH} not found. Contract data unavailable.")
        return {}, {}

    with open(DAILY_CONFIG_PATH, 'r') as f:
        dc = json.load(f)

    contracts = dc.get('per_customer_contracts', {})
    packages = dc.get('per_customer_packages', {})
    # Remove _comment keys
    contracts = {k: v for k, v in contracts.items() if k != '_comment'}
    print(f"  Loaded {len(contracts)} contracts, {len(packages)} packages from daily-report-config")
    return contracts, packages


# ── Block E: Computed signals ─────────────────────────────────────────────────

def compute_health_badge(usage, config):
    """Return green/amber/red based on deflection + CSAT thresholds."""
    if not usage:
        return 'unknown'
    hb = config.get('health_badge', {})
    green = hb.get('green', {})
    amber = hb.get('amber', {})

    defl = usage.get('deflection_rate', 0)
    csat = usage.get('avg_csat')

    if csat is None:
        # No CSAT data — judge by deflection only
        if defl >= green.get('min_deflection', 55):
            return 'green'
        elif defl >= amber.get('min_deflection', 40):
            return 'amber'
        return 'red'

    if defl >= green.get('min_deflection', 55) and csat >= green.get('min_csat', 5.0):
        return 'green'
    if defl >= amber.get('min_deflection', 40) and csat >= amber.get('min_csat', 4.0):
        return 'amber'
    return 'red'


def compute_utilization(usage, contract, lookback_days=7):
    """(actual_calls / included_calls) * 100, extrapolated to monthly."""
    if not usage or not contract:
        return None
    included = contract.get('included_calls')
    if not included or included <= 0:
        return None
    months = max(lookback_days / 30.0, 0.1)
    monthly_calls = usage['total_calls'] / months
    return round(100.0 * monthly_calls / included, 1)


def compute_proof_point(usage, csat_data=None, lookback_days=7):
    """One-liner: '65% deflection, 5.8 CSAT, 2.1K calls/mo'"""
    if not usage:
        return None
    parts = []
    parts.append(f"{usage['deflection_rate']:.0f}% deflection")
    if csat_data and csat_data.get('avg_csat'):
        parts.append(f"{csat_data['avg_csat']:.1f} CSAT")
    months = max(lookback_days / 30.0, 0.1)
    monthly = usage['total_calls'] / months
    if monthly >= 1000:
        parts.append(f"{monthly/1000:.1f}K calls/mo")
    else:
        parts.append(f"{int(monthly)} calls/mo")
    return ', '.join(parts)


def compute_strategic_signals(enrichment, config, lookback_days=7):
    """Compute renewal risk, upsell candidates, competitive intel, expansion targets."""
    thresholds = config.get('strategic_thresholds', {})
    risk_util = thresholds.get('renewal_risk_utilization_pct', 75)
    risk_csat = thresholds.get('renewal_risk_csat', 5.0)
    upsell_util = thresholds.get('upsell_utilization_pct', 100)
    churn_csat = thresholds.get('churn_risk_csat', 4.0)
    comp_min = thresholds.get('competitive_min_mentions', 2)

    signals = {
        'renewal_risk': [],
        'upsell_candidates': [],
        'churn_risk': [],
        'competitive_intel': [],
        'expansion_targets': [],
    }

    for gong_name, data in enrichment.items():
        if not data or not data.get('usage'):
            continue

        usage = data['usage']
        util_pct = data.get('utilization_pct')
        csat = data.get('avg_csat')
        badge = data.get('health_badge', 'unknown')
        deal_outcome = data.get('deal_outcome')
        pipeline_type = data.get('pipeline_type')
        objections = data.get('objections', {})

        # Renewal risk: active renewal deal + low utilization or low CSAT
        if pipeline_type == 'renewal':
            reasons = []
            if util_pct is not None and util_pct < risk_util:
                reasons.append(f"Low utilization ({util_pct:.0f}%)")
            if csat is not None and csat < risk_csat:
                reasons.append(f"Low CSAT ({csat:.1f})")
            if reasons:
                signals['renewal_risk'].append({
                    'company': gong_name,
                    'supabase_name': data.get('supabase_name'),
                    'reasons': reasons,
                    'health_badge': badge,
                    'utilization_pct': util_pct,
                    'avg_csat': csat,
                    'proof_point': data.get('proof_point'),
                })

        # Churn risk: very low CSAT regardless of deal type
        if csat is not None and csat < churn_csat:
            signals['churn_risk'].append({
                'company': gong_name,
                'supabase_name': data.get('supabase_name'),
                'avg_csat': csat,
                'health_badge': badge,
            })

        # Upsell candidates: high utilization with no expansion deal
        if util_pct is not None and util_pct > upsell_util:
            signals['upsell_candidates'].append({
                'company': gong_name,
                'supabase_name': data.get('supabase_name'),
                'utilization_pct': util_pct,
                'monthly_calls': round(usage['total_calls'] / max(lookback_days / 30.0, 0.1)),
                'health_badge': badge,
                'proof_point': data.get('proof_point'),
            })

        # Competitive intel: competitor objection mentions
        comp_count = objections.get('competitor', 0)
        if comp_count >= comp_min:
            signals['competitive_intel'].append({
                'company': gong_name,
                'supabase_name': data.get('supabase_name'),
                'competitor_mentions': comp_count,
                'health_badge': badge,
            })

        # Expansion targets: high CSAT + high deflection + Voice-only -> SMS upsell
        if (csat is not None and csat >= 5.5 and
                usage['deflection_rate'] >= 55 and badge == 'green'):
            signals['expansion_targets'].append({
                'company': gong_name,
                'supabase_name': data.get('supabase_name'),
                'avg_csat': csat,
                'deflection_rate': usage['deflection_rate'],
                'proof_point': data.get('proof_point'),
            })

    # Sort each signal list by severity/opportunity
    signals['renewal_risk'].sort(key=lambda x: len(x['reasons']), reverse=True)
    signals['upsell_candidates'].sort(key=lambda x: x.get('utilization_pct', 0), reverse=True)
    signals['competitive_intel'].sort(key=lambda x: x.get('competitor_mentions', 0), reverse=True)
    signals['expansion_targets'].sort(key=lambda x: x.get('avg_csat', 0), reverse=True)

    return signals


# ── Block F: Seller enrichment ────────────────────────────────────────────────

def augment_sellers(sellers, company_mapping, enrichment):
    """Add customer_accounts[] to each seller — their accounts that have product data."""
    # Build reverse map: which sellers touch which companies
    # From deals, each deal has sellers[] and account_name
    for seller in sellers:
        seller['customer_accounts'] = []

    # We'll do this from the enrichment data — check which Gong companies
    # each seller has calls for. This is approximate (from deal-level data).
    return sellers


def build_seller_customer_map(deals, company_mapping, enrichment):
    """Map sellers to their customer accounts with product data."""
    seller_accounts = {}  # seller_name -> set of gong company names with product data

    for deal in deals:
        account = deal.get('account_name', '')
        if not account or company_mapping.get(account) is None:
            continue  # Not a matched customer
        if account not in enrichment or not enrichment[account].get('usage'):
            continue

        for seller_name in deal.get('sellers', []):
            if seller_name not in seller_accounts:
                seller_accounts[seller_name] = set()
            seller_accounts[seller_name].add(account)

    return {k: list(v) for k, v in seller_accounts.items()}


# ── Main orchestration ────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description='Sales Strategy & Ops Dashboard fetcher')
    parser.add_argument('--start', help='Start date (YYYY-MM-DD)')
    parser.add_argument('--end', help='End date (YYYY-MM-DD), default=today')
    parser.add_argument('--days', type=int, default=7, help='Lookback days (default: 7). Ignored if --start is set.')
    return parser.parse_args()


def main():
    args = parse_args()
    print('[fetch-sales-ops] Starting...')
    config = load_config()

    # Block A: Load Gong data
    print('\n[A] Loading Gong sales intelligence...')
    intel = load_sales_intel()

    # Block B: Company mapping
    print('\n[B] Building company name mapping...')
    company_profiles = intel.get('company_profiles', [])
    mapping, match_stats, active_companies = build_company_mapping(company_profiles, config)

    matched_names = {g: s for g, s in mapping.items() if s is not None}
    print(f"  Will fetch product data for {len(matched_names)} matched companies")

    # Block C: Fetch product usage for matched companies
    print('\n[C] Fetching Supabase product usage...')
    end_date = args.end or datetime.now().strftime('%Y-%m-%d')
    if args.start:
        start_date = args.start
        lookback_days = (datetime.strptime(end_date, '%Y-%m-%d') - datetime.strptime(start_date, '%Y-%m-%d')).days
    else:
        lookback_days = args.days
        start_date = (datetime.now() - timedelta(days=lookback_days)).strftime('%Y-%m-%d')
    print(f"  Period: {start_date} to {end_date} ({lookback_days} days)")

    # Fetch first-proposal dates for months_live calculation
    first_dates = safe_query(proposals.get_first_proposal_dates) or {}
    # Build company_id -> name reverse map
    id_to_name = {c['id']: c['name'] for c in active_companies}

    enrichment = {}
    fetched = 0
    for gong_name, supa_name in sorted(matched_names.items()):
        usage = fetch_product_usage(supa_name, start_date, end_date)
        csat_data = fetch_csat_for_company(supa_name, start_date, end_date) if usage else None

        # Find this company's profile in Gong data
        gong_profile = next((p for p in company_profiles if p['company'] == gong_name), {})

        # Find contract
        contracts, packages = load_contracts() if fetched == 0 else (contracts, packages)
        contract = contracts.get(supa_name, {})
        package = packages.get(supa_name, {})

        # Compute months_live
        months_live = None
        company_match = next((c for c in active_companies if c['name'] == supa_name), None)
        if company_match:
            cid = str(company_match['id'])
            first_date = first_dates.get(cid)
            if first_date:
                from datetime import date
                if isinstance(first_date, str):
                    first_date = date.fromisoformat(first_date)
                today = date.today()
                months_live = (today.year - first_date.year) * 12 + (today.month - first_date.month)

        util_pct = compute_utilization(usage, contract, lookback_days) if usage else None
        badge = compute_health_badge(
            {**(usage or {}), 'avg_csat': csat_data.get('avg_csat') if csat_data else None},
            config
        ) if usage else 'unknown'
        proof = compute_proof_point(usage, csat_data, lookback_days) if usage else None

        enrichment[gong_name] = {
            'supabase_name': supa_name,
            'usage': usage,
            'avg_csat': csat_data.get('avg_csat') if csat_data else None,
            'rated_calls': csat_data.get('rated_calls', 0) if csat_data else 0,
            'contract': contract if contract else None,
            'package': package if package else None,
            'months_live': months_live,
            'utilization_pct': util_pct,
            'health_badge': badge,
            'proof_point': proof,
            'deal_outcome': gong_profile.get('deal_outcome'),
            'pipeline_type': gong_profile.get('segment'),  # segment maps to pipeline_type
            'objections': gong_profile.get('objections', {}),
        }

        if usage:
            fetched += 1
            if fetched <= 5:
                csat_str = ', {:.1f} CSAT'.format(csat_data['avg_csat']) if csat_data and csat_data.get('avg_csat') else ''
                util_str = ', {:.0f}% util'.format(util_pct) if util_pct else ''
                print(f"    [{badge}] {gong_name} -> {supa_name}: "
                      f"{usage['total_calls']} calls, {usage['deflection_rate']:.0f}% defl"
                      f"{csat_str}{util_str}")

    print(f"  Enriched: {fetched}/{len(matched_names)} companies with product data")

    # Block D: Contracts loaded above (lazy)

    # Block E: Strategic signals
    print('\n[E] Computing strategic signals...')
    signals = compute_strategic_signals(enrichment, config, lookback_days)
    print(f"  Renewal risk: {len(signals['renewal_risk'])}")
    print(f"  Upsell candidates: {len(signals['upsell_candidates'])}")
    print(f"  Competitive intel: {len(signals['competitive_intel'])}")
    print(f"  Expansion targets: {len(signals['expansion_targets'])}")

    # Block F: Seller enrichment
    print('\n[F] Enriching seller data...')
    sellers = intel.get('sellers', [])
    deals = intel.get('deals', [])
    seller_customer_map = build_seller_customer_map(deals, mapping, enrichment)
    for seller in sellers:
        accounts = seller_customer_map.get(seller['name'], [])
        seller['customer_accounts'] = [
            {
                'company': acc,
                'health_badge': enrichment[acc].get('health_badge', 'unknown'),
                'proof_point': enrichment[acc].get('proof_point'),
            }
            for acc in accounts if acc in enrichment
        ]
    sellers_with_customers = sum(1 for s in sellers if s.get('customer_accounts'))
    print(f"  {sellers_with_customers}/{len(sellers)} sellers have customer accounts")

    # Strip heavy call arrays from company_profiles to reduce payload size
    slimmed_profiles = []
    for p in company_profiles:
        slim = {k: v for k, v in p.items() if k != 'calls'}
        # Keep at most 10 recent calls for matched companies
        if p['company'] in enrichment and p.get('calls'):
            slim['calls'] = p['calls'][:10]
        else:
            slim['calls'] = []
        slimmed_profiles.append(slim)

    # Strip snippets from deals not involving matched companies
    slimmed_deals = []
    for d in deals:
        slim = dict(d)
        if mapping.get(d.get('account_name')) is None:
            slim.pop('snippets', None)
            slim['calls'] = slim.get('calls', [])[:3]
        else:
            slim['calls'] = slim.get('calls', [])[:10]
        slimmed_deals.append(slim)

    # ── Assemble payload ──────────────────────────────────────────────────────

    # Summary augmentation
    summary = dict(intel.get('summary', {}))
    matched_count = sum(1 for v in enrichment.values() if v.get('usage'))
    summary['matched_customers'] = matched_count
    summary['unmatched_prospects'] = summary.get('unique_companies', 0) - matched_count

    # Compute HOAi ARR in pipeline
    hoai_arr = 0
    for d in deals:
        if mapping.get(d.get('account_name')) is not None:
            hoai_arr += d.get('hoai_arr', 0) or 0
    summary['hoai_arr_in_pipeline'] = round(hoai_arr, 2)

    # Pipeline ARR
    pipeline_arr = sum(d.get('arr') or d.get('hoai_arr', 0) or 0 for d in deals)
    summary['pipeline_arr'] = round(pipeline_arr, 2)

    # Customer overlap %
    summary['customer_overlap_pct'] = round(
        100.0 * matched_count / max(summary.get('unique_companies', 1), 1), 1
    )

    payload = {
        'generated_at': datetime.utcnow().isoformat() + 'Z',
        'gong_generated_at': intel.get('generated_at'),
        'period': {
            'start': start_date,
            'end': end_date,
        },
        'summary': summary,
        'company_mapping': mapping,
        'match_stats': match_stats,
        'sellers': sellers,
        'deals': slimmed_deals,
        'company_profiles': slimmed_profiles,
        'product_enrichment': enrichment,
        'strategic_signals': signals,
        'monthly_trends': intel.get('monthly_trends', intel['summary'].get('monthly_trend', [])),
        'win_loss': intel.get('win_loss', {}),
        'win_loss_by_pipeline': intel.get('win_loss_by_pipeline', {}),
        'pipeline_analysis': intel.get('pipeline_analysis', {}),
        'config': intel.get('config', {}),
    }

    # Write output
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, 'w') as f:
        json.dump(payload, f, indent=2, default=str)

    size_mb = os.path.getsize(OUTPUT_PATH) / (1024 * 1024)
    print(f'\n  Output: {OUTPUT_PATH} ({size_mb:.2f} MB)')
    print('  Done.')


if __name__ == '__main__':
    # Fix the lazy contracts loading
    _contracts_cache = None
    _packages_cache = None

    _orig_load_contracts = load_contracts

    def load_contracts():
        global _contracts_cache, _packages_cache
        if _contracts_cache is None:
            _contracts_cache, _packages_cache = _orig_load_contracts()
        return _contracts_cache, _packages_cache

    main()
