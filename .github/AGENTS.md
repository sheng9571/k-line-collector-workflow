# k-line-collector-workflow — Agent & Maintainer Guide

## 1. Architecture

### Repository Structure

```
k-line-collector-workflow/          # Public repo (this repo)
├── .github/
│   └── workflows/                  # GitHub Actions workflow definitions
│       ├── crypto-audit.yml
│       ├── crypto-backfill.yml
│       ├── crypto-daily.yml
│       ├── crypto-repair.yml
│       ├── forex-kline-collection.yml
│       ├── forex-poc.yml
│       ├── forex-symbol-update.yml
│       ├── tv-fx-kline-collection.yml
│       └── tv-symbol-check-forex.yml
├── reports/
│   ├── crypto/                     # Crypto audit reports
│   │   └── audit.json
│   └── forex/
│       └── symbols/                # Forex symbol metadata
│           ├── pepperstone.json
│           ├── capitalcom.json
│           └── tv.json
├── scripts/
│   └── generate_symbol_summary.py  # TV symbol check report generator
└── README.md

k-line-collector/                   # Private repo (source code)
├── common/                         # Shared utilities
├── crypto/                         # Crypto collector (Python)
├── forex/                          # Forex collector (Python + MT5)
│   ├── src/
│   ├── credentials.enc.yaml        # SOPS-encrypted broker credentials
│   ├── brokers.yaml                # Broker configuration
│   └── symbols/                    # Symbol lists per broker
└── tv/                             # TradingView collector (Node.js)
    └── config/
        └── forex.yaml              # TV forex collection config
```

### Docker Images

| Image | Base | Purpose |
|-------|------|---------|
| `ghcr.io/{owner}/k-line-collector:latest` | python:3.12-slim | Crypto collection via Binance API |
| `ghcr.io/sheng9571/k-line-collector/forex-mt5:latest` | Wine + MT5 + noVNC | Forex collection via MetaTrader 5 |
| `ghcr.io/sheng9571/k-line-collector/tv-collector:latest` | node:20-slim | TradingView WebSocket collection |

### Data Storage

| Market | Storage | Format |
|--------|---------|--------|
| Crypto | HuggingFace (`HF_REPO_CRYPTO`) | Parquet shards by symbol/timeframe/year-month |
| Forex | HuggingFace (`HF_REPO_FOREX`) | Parquet shards by broker/symbol/timeframe |

---

## 2. Crypto Workflows

### crypto-daily.yml

**Schedule:** Daily at UTC 02:04 (after Binance daily close)

**Flow:**
1. Restore `last_ts` cache (last processed timestamp per symbol/timeframe)
2. Run `crypto daily` command in Docker
3. Fetch new candles since last timestamp
4. Upload to HuggingFace
5. Save updated `last_ts` cache

**Key Environment Variables:**
- `HF_TOKEN_CRYPTO` — HuggingFace write token
- `HF_REPO_CRYPTO` — Target dataset repository
- `LAST_TS_CACHE_PATH` — Input cache file path
- `LAST_TS_OUTPUT_PATH` — Output cache file path

**Concurrency:** `crypto-daily`, cancel-in-progress

### crypto-backfill.yml

**Trigger:** Manual only (`workflow_dispatch`)

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `symbols` | Comma-separated symbols | empty (use batches) |
| `batch` | Batch number 1-10 or "all" | all |

**Batches (10 total):**
| Batch | Symbols |
|-------|---------|
| 1 | BTCUSDT, ETHUSDT, BNBUSDT |
| 2 | XRPUSDT, SOLUSDT, TRXUSDT |
| 3 | DOGEUSDT, ZECUSDT, XLMUSDT |
| 4 | LINKUSDT, ADAUSDT |
| 5 | BCHUSDT, GRAMUSDT, LTCUSDT |
| 6 | SUIUSDT, HBARUSDT, AVAXUSDT |
| 7 | NEARUSDT, UNIUSDT, DOTUSDT |
| 8 | AAVEUSDT, POLUSDT, ATOMUSDT |
| 9 | ALGOUSDT, FILUSDT, INJUSDT |
| 10 | APTUSDT, SEIUSDT |

**Timeout:** 350 minutes per job, `--deadline-minutes 315` enforced

**Remaining Symbols:** If timeout occurs, remaining symbols are written to `/tmp/remaining_symbols.txt` and logged as a warning.

### crypto-audit.yml

**Schedule:** Sunday at UTC 06:00

**Flow:**
1. Run `crypto audit` command
2. Scan all parquet shards on HuggingFace
3. Detect missing candles (gaps)
4. Generate `reports/crypto/audit.json`
5. Commit and push reports
6. Auto-trigger `crypto-repair.yml`

**Output Schema:**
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
      "gaps": [{"start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:05:00Z"}]
    }
  ]
}
```

### crypto-repair.yml

**Trigger:** Manual or auto-triggered by crypto-audit

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `symbols` | Comma-separated symbols to repair | empty (all) |
| `timeframes` | Comma-separated timeframes to repair | empty (all) |

**Flow:**
1. Read `reports/crypto/audit.json` for gap information
2. For each gap, fetch candles from Binance REST API (`/api/v3/klines`)
3. Write repaired data to parquet
4. Upload to HuggingFace
5. Output `repair_report.json`

**Rate Limits:** Binance allows ~1200 requests/minute. Repair typically uses <500 requests.

---

## 3. Forex Workflows

### forex-kline-collection.yml

**Schedule:** Mon-Fri at UTC 21:00 (Tue-Sat 05:00 UTC+8)

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `broker` | pepperstone / capitalcom / all | pepperstone |
| `mode` | daily / backfill | daily |
| `symbols` | Comma-separated canonical symbols | empty (all) |
| `timeframes` | Comma-separated timeframes | empty (all 15) |
| `force_restart` | Ignore existing state | false |
| `skip_hf_upload` | Debug mode (no upload) | false |
| `keep_alive_minutes` | noVNC debug access | 0 |

**Timeframes (15 native MT5):**
`1min, 3min, 5min, 10min, 15min, 30min, 1h, 2h, 4h, 6h, 8h, 12h, D1, W1, M1`

**Flow:**
1. Start forex-mt5 Docker container with Wine + MT5 + noVNC
2. Start Cloudflare tunnel for remote noVNC access
3. Publish noVNC URL via OneTimeSecret (for debugging)
4. Copy symbol JSON from `reports/forex/symbols/{broker}.json`
5. Restore state from cache
6. Run MT5 collection via Wine Python
7. Upload to HuggingFace
8. Save state to cache
9. If `needs_more=true`, trigger continuation run

**State Persistence:**
- `run_state.json` — Current progress (symbols todo/done/failed)
- `last_ts_cache.json` — Last timestamp per symbol/timeframe (daily mode)

**Continuation:** When GitHub Actions 6-hour limit approaches, the collector sets `needs_more=true` and the workflow auto-triggers a new run with the same parameters.

**Brokers:**
| Broker | MT5 Server |
|--------|------------|
| pepperstone | Pepperstone-Demo |
| capitalcom | Capital.ComBah-Demo |

### forex-symbol-update.yml

**Trigger:** Manual only

**Purpose:** Updates broker symbol metadata and trading session schedules.

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `brokers` | Comma-separated or "all" | all |
| `keep_alive_minutes` | noVNC debug access | 0 |

**Flow:**
1. Start forex-mt5 container
2. For each broker:
   - Export symbol metadata via `main.py --export-only`
   - Export session schedules via `run_export_sessions.py`
3. Merge session data into symbol JSON via `merge_sessions.py`
4. Create PR with changes (auto-merge enabled)

**Output:** `reports/forex/symbols/{broker}.json`

### forex-poc.yml

**Trigger:** Manual only

**Purpose:** Interactive MT5 debugging session via noVNC.

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `keep_alive_minutes` | Minutes to keep runner alive | 45 |
| `broker` | Broker to use | empty (all) |

**Features:**
- Builds Docker image from source (not pre-built)
- Cloudflare tunnel + OneTimeSecret for secure noVNC access
- Captures screenshots on exit
- Uploads logs as artifacts

---

## 4. TradingView Workflows

### tv-fx-kline-collection.yml

**Trigger:** Manual only

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `mode` | daily / backfill | daily |
| `config_file` | Config path relative to tv/ | config/forex.yaml |
| `timeframes` | Override timeframes | empty (use config) |
| `symbols` | Override symbols (TV format) | empty (use config) |
| `skip_hf_upload` | Collect only | true |

**TV Symbol Format:** `PROVIDER:SYMBOL` (e.g., `FOREXCOM:USDTHB`, `SAXO:AUDDKK`)

**Flow:**
1. Start tv-collector container
2. Copy config from collector repo
3. Restore state from cache
4. Run Node.js collector with TV WebSocket
5. Save state to cache

### tv-symbol-check-forex.yml

**Schedule:** Saturday at UTC 07:00

**Purpose:** Validates all forex symbols in config against TradingView.

**Flow:**
1. Start tv-collector container
2. Run `symbol-check` mode
3. Query TradingView for each symbol's `chart.infos`
4. Generate `reports/forex/symbols/tv.json`
5. Create PR with changes (auto-merge)

**Exit Status:**
- Green: All symbols found
- Red: One or more symbols `not_found` or `timeout`

---

## 5. Secrets Reference

| Secret | Used By | Purpose |
|--------|---------|---------|
| `GHCR_PAT` | All | GitHub Container Registry access |
| `K_LINE_COLLECTOR_PAT` | All | Private k-line-collector repo access |
| `HF_TOKEN_CRYPTO` | Crypto | HuggingFace write token (crypto) |
| `HF_REPO_CRYPTO` | Crypto | HuggingFace repo ID (crypto) |
| `HF_TOKEN_FOREX` | Forex | HuggingFace write token (forex) |
| `HF_REPO_FOREX` | Forex | HuggingFace repo ID (forex) |
| `SOPS_AGE_KEY` | Forex | Age key for SOPS credential decryption |
| `TV_SESSION` | TV | TradingView session cookie |
| `TV_SIGNATURE` | TV | TradingView signature cookie |
| `TURSO_DATABASE_URL` | TV | Turso database URL |
| `TURSO_AUTH_TOKEN` | TV | Turso auth token |
| `OTS_USERNAME` | Forex, TV | OneTimeSecret API username |
| `OTS_API_KEY` | Forex, TV | OneTimeSecret API key |
| `OTS_PASSPHRASE` | Forex, TV | Passphrase for OTS secrets |

---

## 6. Troubleshooting

### Common Issues

| Symptom | Cause | Solution |
|---------|-------|----------|
| Crypto daily completes with 0 candles | No new data since last run | Normal if run twice same day |
| Forex collection hangs at MT5 login | Broker credentials expired | Update `credentials.enc.yaml` |
| TV symbol check fails with timeout | TradingView rate limit | Increase delay between requests |
| Backfill batch times out | Too many symbols | Re-run with remaining symbols only |
| Cache restore fails | Cache key mismatch | Force restart with fresh state |

### Logs

**Container logs** are captured at the end of each workflow:
```yaml
- name: Container logs
  if: always()
  run: docker logs <container> 2>&1 | tail -100
```

**Artifacts** (forex-poc only):
- Screenshots: `/tmp/final-screenshots/`
- Logs: `container-stdout.log`, `container-stderr.log`

### Manual Re-runs

**Crypto repair specific symbols:**
```
workflow_dispatch:
  symbols: BTCUSDT,ETHUSDT
  timeframes: 1m,5m
```

**Forex backfill single symbol:**
```
workflow_dispatch:
  broker: pepperstone
  mode: backfill
  symbols: EURUSD
  force_restart: true
```

---

## 7. Adding New Workflows

### New Market Checklist

1. Create `{market}-daily.yml` for daily collection
2. Create `{market}-backfill.yml` for historical backfill
3. Create `{market}-audit.yml` for integrity checks
4. Add output directory to `reports/{market}/`
5. Update root README.md with new workflows
6. Add secrets to repository settings

### Workflow Template

```yaml
name: {Market} Daily Collection

on:
  schedule:
    - cron: '0 2 * * *'  # Daily at UTC 02:00
  workflow_dispatch:

concurrency:
  group: {market}-daily
  cancel-in-progress: true

jobs:
  collect:
    runs-on: ubuntu-latest
    steps:
      - name: Login to ghcr.io
        uses: docker/login-action@v3
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GHCR_PAT }}

      - name: Clone collector repo
        run: |
          git clone --depth 1 \
            https://x-access-token:${{ secrets.K_LINE_COLLECTOR_PAT }}@github.com/sheng9571/k-line-collector.git

      - name: Run collection
        run: |
          docker run --rm \
            -e HF_TOKEN=${{ secrets.HF_TOKEN_{MARKET} }} \
            -e HF_REPO=${{ secrets.HF_REPO_{MARKET} }} \
            -v ${{ github.workspace }}/k-line-collector/{market}:/app/{market}:ro \
            ghcr.io/${{ github.repository_owner }}/k-line-collector:latest \
            {market} daily
```

---

## 8. Budget and Limits

### GitHub Actions Free Tier

- 2000 minutes/month for public repos
- 6-hour max job duration
- 500 MB cache per repo

### Monthly Estimate

| Workflow | Frequency | Est. per run | Monthly |
|----------|-----------|--------------|---------|
| crypto-daily | 30x | ~30 min | ~900 min |
| crypto-audit | 4x | ~60 min | ~240 min |
| crypto-repair | 4x | ~10 min | ~40 min |
| forex-kline-collection | 20x | ~60 min | ~1200 min |
| tv-symbol-check-forex | 4x | ~15 min | ~60 min |

**Total:** ~2440 min/month (may exceed free tier when forex is active)

### Optimization Tips

1. Use `--deadline-minutes` to avoid 6-hour timeout
2. Clean old caches aggressively (each run creates new cache)
3. Use continuation runs for long backfills
4. Run backfills in parallel batches
