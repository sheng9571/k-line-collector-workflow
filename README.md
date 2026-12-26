# k-line-collector-workflow

Public workflow repository for scheduling K-line data collection using private `k-line-collector` Docker images.

## Architecture

This repo is **public** to leverage GitHub Actions free runner minutes (2000 min/month). All collector source code lives inside private Docker images on ghcr.io — this repo contains only workflow YAML files and output reports.

```
k-line-collector-workflow/     ← Public (this repo)
├── .github/workflows/         ← GitHub Actions definitions
├── reports/                   ← Audit reports and symbol metadata
└── scripts/                   ← Helper scripts

k-line-collector/              ← Private (source code)
├── crypto/                    ← Crypto collector
├── forex/                     ← Forex collector
│   ├── mt5/                   ← MT5 implementation (Wine + Windows Python)
│   └── ctrader/               ← cTrader Open API implementation (pure Python)
└── tv/                        ← TradingView collector
```

## Workflows

### Crypto

| Workflow | Schedule | Description |
|----------|----------|-------------|
| [crypto-daily](/.github/workflows/crypto-daily.yml) | Daily UTC 02:04 | Collects yesterday's data for all 30 symbols × 15 timeframes |
| [crypto-backfill](/.github/workflows/crypto-backfill.yml) | Manual | Historical backfill with 10 parallel batches |
| [crypto-audit](/.github/workflows/crypto-audit.yml) | Sunday UTC 06:00 | Scans for missing candles, auto-triggers repair |
| [crypto-repair](/.github/workflows/crypto-repair.yml) | Manual / Auto | Fills gaps via Binance REST API |

### Forex

| Workflow | Schedule | Description |
|----------|----------|-------------|
| [forex-kline-collection](/.github/workflows/forex-kline-collection.yml) | Mon-Fri UTC 21:00 | Daily/backfill collection via MetaTrader 5 |
| [forex-symbol-update](/.github/workflows/forex-symbol-update.yml) | Manual | Updates broker symbol metadata and sessions |
| [forex-poc](/.github/workflows/forex-poc.yml) | Manual | Interactive MT5 debugging via noVNC |
| [forex-ctrader-daily](/.github/workflows/forex-ctrader-daily.yml) | Mon-Fri UTC 21:00 | cTrader daily collection |
| [forex-ctrader-backfill](/.github/workflows/forex-ctrader-backfill.yml) | Manual (self-continues) | cTrader historical backfill to HuggingFace; chained runs, optional `skip_hf_upload` preview |

### TradingView

| Workflow | Schedule | Description |
|----------|----------|-------------|
| [tv-fx-kline-collection](/.github/workflows/tv-fx-kline-collection.yml) | Manual | TradingView forex K-line collection |
| [tv-symbol-check-forex](/.github/workflows/tv-symbol-check-forex.yml) | Saturday UTC 07:00 | Validates forex symbols on TradingView |

## Usage

### Crypto Daily (Automatic)

Runs automatically every day at UTC 02:04. No action required.

### Crypto Backfill (Manual)

1. Go to Actions → Crypto Backfill → Run workflow
2. Select batch (1-10) or "all" for parallel execution
3. For specific symbols: enter comma-separated list (e.g., `BTCUSDT,ETHUSDT`)

### Crypto Audit + Repair

Runs automatically every Sunday. To run manually:

1. Actions → Crypto Audit → Run workflow
2. After completion, check `reports/crypto/audit.json` for gaps
3. Repair is auto-triggered; or run manually with specific symbols/timeframes

### Forex Collection

**Daily mode (scheduled):** Runs Mon-Fri, collects incremental updates.

**Backfill mode (manual):**
1. Actions → Forex K-line Collection → Run workflow
2. Set `mode: backfill`, select broker
3. Optionally specify symbols/timeframes

**Symbol update:**
1. Actions → Forex Symbol Update → Run workflow
2. PR is created automatically with updated metadata

### TradingView Collection

1. Actions → TV FX K-line Collection → Run workflow
2. Configure mode, config file, symbols/timeframes as needed

## Reports

```
reports/
├── REPORTS.md              # Root summary
├── crypto/
│   └── audit.json          # Crypto gap audit data
└── forex/
    └── symbols/
        ├── pepperstone.json   # Pepperstone symbol metadata
        ├── capitalcom.json    # Capital.com symbol metadata
        └── tv.json            # TradingView symbol info
```

### Audit JSON Schema

```json
{
  "market": "crypto",
  "source": "binance",
  "audited_at": "2026-07-31T12:00:00Z",
  "symbols_audited": 29,
  "timeframes_audited": 15,
  "results": [
    {
      "symbol": "BTCUSDT",
      "timeframe": "1m",
      "coverage_pct": 99.95,
      "missing_count": 5,
      "gaps": [{"start": "...", "end": "..."}]
    }
  ]
}
```

## Symbols

### Crypto (30 symbols)

BTCUSDT, ETHUSDT, BNBUSDT, XRPUSDT, SOLUSDT, TRXUSDT, DOGEUSDT, ZECUSDT, XLMUSDT, LINKUSDT, ADAUSDT, BCHUSDT, GRAMUSDT, LTCUSDT, SUIUSDT, HBARUSDT, AVAXUSDT, NEARUSDT, UNIUSDT, DOTUSDT, AAVEUSDT, POLUSDT, ATOMUSDT, ALGOUSDT, FILUSDT, INJUSDT, APTUSDT, SEIUSDT

### Crypto Timeframes (15)

1m, 3m, 5m, 15m, 30m, 1h, 2h, 4h, 6h, 8h, 12h, 1d, 3d, 1w, 1M

### Forex Timeframes (15 native MT5)

1min, 3min, 5min, 10min, 15min, 30min, 1h, 2h, 4h, 6h, 8h, 12h, D1, W1, M1

### Forex Brokers

| Broker | MT5 Server | Symbol Count |
|--------|------------|--------------|
| Pepperstone | Pepperstone-Demo | ~100+ |
| Capital.com | Capital.ComBah-Demo | ~100+ |

## Monthly Budget

| Workflow | Frequency | Est. per run | Monthly |
|----------|-----------|--------------|---------|
| crypto-daily | 30x | ~30 min | ~900 min |
| crypto-audit | 4x | ~60 min | ~240 min |
| crypto-repair | 4x | ~10 min | ~40 min |
| forex-kline-collection | 20x | ~60 min | ~1200 min |
| tv-symbol-check-forex | 4x | ~15 min | ~60 min |

**Total:** ~2440 min/month

GitHub Actions free tier: 2000 min/month for public repos.

## Troubleshooting

### Backfill batch times out

Check workflow warning for remaining symbols, re-run with:
- `batch`: specific batch number
- `symbols`: remaining symbols from warning

### Forex MT5 login fails

1. Run `forex-poc` workflow with `keep_alive_minutes: 45`
2. Access noVNC via OneTimeSecret link
3. Debug MT5 login manually

### Cache issues

Set `force_restart: true` to ignore existing state and start fresh.

## See Also

- [.github/README.md](/.github/README.md) — Workflow summary and schedule
- [.github/AGENTS.md](/.github/AGENTS.md) — Detailed technical reference for AI agents and maintainers
- [reports/REPORTS.md](/reports/REPORTS.md) — Latest audit results
