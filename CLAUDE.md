# Sales Ops Dashboard

Merges Gong sales intelligence with Supabase product usage (call_logs, proposals, management_company) into a unified Sales Strategy & Ops view.

## Pipeline

`fetch-sales-ops-data.py` reads pre-computed `gong-sales-intel/data/sales-intel.json` + queries Supabase (call_logs, proposals, management_companies) → `data/sales-ops-data.json` → `generate-sales-ops.js` injects JSON into `template.html` → `output/Sales_Strategy_Ops.html`.

## Commands

```bash
# Full refresh:
npm run sales-ops
# Custom lookback:
python sales-ops-dashboard/fetch-sales-ops-data.py --days 14
python sales-ops-dashboard/fetch-sales-ops-data.py --start 2026-03-01 --end 2026-03-31
node sales-ops-dashboard/generate-sales-ops.js
# Open in browser:
start sales-ops-dashboard/output/Sales_Strategy_Ops.html
```

## Key Files

| File | Role |
|------|------|
| `fetch-sales-ops-data.py` | CLI with `--days N` (default: 7), `--start`/`--end` flags. Merges Gong intelligence + Supabase product metrics into unified payload |
| `generate-sales-ops.js` | Reads JSON + template, injects data, writes self-contained HTML |
| `template.html` | Interactive React dashboard (~63 KB) |
| `sales-ops-config.json` | Design tokens, benchmarks |

## Config

`sales-ops-config.json` — Design tokens, benchmarks.

## Data Paths

| Path | Contents |
|------|----------|
| `data/sales-ops-data.json` | Generated payload (gitignored) |
| `output/Sales_Strategy_Ops.html` | Generated dashboard (gitignored) |

## Dependencies

- `gong-sales-intel/data/sales-intel.json` — pre-computed Gong intelligence (must run `npm run sales-intel` first)
- `supabase/queries/call_logs.py` — Product usage metrics
- `supabase/queries/proposals.py` — AI completion data
- `supabase/queries/management_companies.py` — Customer list

## Gotchas

- Requires `gong-sales-intel/data/sales-intel.json` to exist. Run `npm run sales-intel` first if missing.
