# k-line-collector-workflow — Agent & Maintainer Guide

## 1. Overview

This repository contains GitHub Actions workflows for collecting K-line (candlestick) data from multiple sources:

| Market | Source | Method | Storage |
|--------|--------|--------|---------|
| Crypto | Binance | REST API + WebSocket | HuggingFace Parquet |
| Forex | MetaTrader 5 | Wine + MT5 terminal | HuggingFace Parquet |
| Forex (TV) | TradingView | WebSocket | HuggingFace Parquet |

The workflows orchestrate Docker containers that contain the actual collection logic (private `k-line-collector` repo).

---

## 2. Repository Layout

```
k-line-collector-workflow/
├── .github/
│   ├── workflows/              # 9 workflow YAML files
│   │   ├── crypto-audit.yml
│   │   ├── crypto-backfill.yml
│   │   ├── crypto-daily.yml
│   │   ├── crypto-repair.yml
│   │   ├── forex-kline-collection.yml
│   │   ├── forex-poc.yml
│   │   ├── forex-symbol-update.yml
│   │   ├── tv-fx-kline-collection.yml
│   │   └── tv-symbol-check-forex.yml
│   ├── README.md               # Workflow summary and schedule
│   ├── AGENTS.md               # Detailed workflow documentation
│   └── CLAUDE.md               # Points to AGENTS.md
├── reports/
│   ├── REPORTS.md              # Root audit summary
│   ├── crypto/
│   │   └── audit.json          # Crypto gap audit results
│   └── forex/
│       └── symbols/            # Broker symbol metadata
│           ├── pepperstone.json
│           ├── capitalcom.json
│           └── tv.json
├── scripts/
│   └── generate_symbol_summary.py
├── README.md                   # User-facing overview (this file's sibling)
├── AGENTS.md                   # This file (agent/maintainer guide)
└── CLAUDE.md                   # Points to AGENTS.md
```

---

## 3. Workflow Reference

### 3.1 Crypto Workflows

| Workflow | Trigger | Concurrency | Purpose |
|----------|---------|-------------|---------|
| `crypto-daily.yml` | Cron UTC 02:04 | cancel-in-progress | Daily incremental collection |
| `crypto-backfill.yml` | Manual | no cancel | Historical backfill (10 parallel batches) |
| `crypto-audit.yml` | Cron Sun UTC 06:00 | cancel-in-progress | Gap detection + auto-repair trigger |
| `crypto-repair.yml` | Manual / workflow_call | cancel-in-progress | Fill gaps via Binance REST API |

**Data flow:**
```
Binance API → Docker container → Parquet files → HuggingFace upload
```

**State management:**
- `crypto-last-ts-{run_id}` cache stores last processed timestamp per symbol/timeframe
- Each run creates new cache, old caches are auto-deleted

### 3.2 Forex Workflows

| Workflow | Trigger | Concurrency | Purpose |
|----------|---------|-------------|---------|
| `forex-kline-collection.yml` | Cron Mon-Fri UTC 21:00 | per broker/mode | MT5 K-line collection |
| `forex-symbol-update.yml` | Manual | none | Update symbol metadata, create PR |
| `forex-poc.yml` | Manual | none | Interactive MT5 debugging via noVNC |
| `forex-ctrader-symbol-update.yml` | Manual | none | Export cTrader symbol list, create PR |
| `forex-ctrader-coverage.yml` | Manual | single group `forex-ctrader-coverage`, no-cancel | Find earliest data per symbol/TF → auto-merged PR |
| `forex-ctrader-backfill.yml` | Manual (+ self-dispatched continuation) | per broker, no-cancel | Historical backfill → HF |
| `forex-ctrader-daily.yml` | Cron Mon-Fri 21:00 UTC + Manual | cancel-in-progress per broker | Daily incremental |
| `forex-ctrader-audit.yml` | Cron Sun 08:00 UTC + Manual | none | Gap detection → triggers repair |
| `forex-ctrader-repair.yml` | Manual + workflow_call from audit | none | Gap filling |

**Data flow:**
```
MT5 Terminal (Wine) → Python script → Parquet files → HuggingFace upload
```

**State management (MT5):**
- `forex-daily-state-{broker}` — Daily mode state
- `forex-backfill-state-{broker}` — Backfill mode state
- `forex-backfill-state-manually` — Manual single-symbol state

**cTrader state management:**
- `forex-ctrader-backfill-state-{broker}-{chain_id}-{run_id}` — Backfill chain state (`chain_id` = first run ID; restored only on continuation, never in `skip_hf_upload` previews)
- `forex-ctrader-last-ts-{broker}-{run_id}` — Daily last-ts cache
- `forex-ctrader-coverage-state-{broker}-{chain_id}-{run_id}` — Coverage chain state (`chain_id` = first run ID; restored only on continuation)

**cTrader secrets:**
- `TURSO_DATABASE_URL` — Turso database URL (cTrader token storage)
- `TURSO_AUTH_TOKEN` — Turso auth token
- `HF_TOKEN_FOREX` — HuggingFace write token (shared with MT5)
- `HF_REPO_FOREX` — HuggingFace repo ID (shared with MT5)

**Continuation mechanism:**
When approaching GitHub's 6-hour limit, the collector sets `needs_more=true` in output, triggering a new workflow run with the same parameters after a 30-second delay.

### 3.3 TradingView Workflows

| Workflow | Trigger | Concurrency | Purpose |
|----------|---------|-------------|---------|
| `tv-fx-kline-collection.yml` | Manual | no cancel | TV forex K-line collection |
| `tv-symbol-check-forex.yml` | Cron Sat UTC 07:00 | no cancel | Validate symbols, create PR |

**Data flow:**
```
TradingView WebSocket → Node.js container → Parquet files → HuggingFace upload
```

---

## 4. Docker Images

| Image | Registry | Technology |
|-------|----------|------------|
| `k-line-collector:latest` | `ghcr.io/{owner}/` | Python 3.12 |
| `forex-mt5:latest` | `ghcr.io/sheng9571/k-line-collector/` | Wine + MT5 + noVNC |
| `tv-collector:latest` | `ghcr.io/sheng9571/k-line-collector/` | Node.js 20 |

Images are built from the private `k-line-collector` repository and pushed to GitHub Container Registry.

---

## 5. Secrets

| Secret | Workflows | Purpose |
|--------|-----------|---------|
| `GHCR_PAT` | All | Container registry access |
| `K_LINE_COLLECTOR_PAT` | All | Private repo clone |
| `HF_TOKEN_CRYPTO` | Crypto | HuggingFace write token (crypto) |
| `HF_REPO_CRYPTO` | Crypto | HuggingFace repo ID (crypto) |
| `HF_TOKEN_FOREX` | Forex | HuggingFace write token (forex) |
| `HF_REPO_FOREX` | Forex, TV | HuggingFace repo ID (forex) |
| `SOPS_AGE_KEY` | Forex | Age key for SOPS credential decryption |
| `TV_SESSION` | TV | TradingView session cookie |
| `TV_SIGNATURE` | TV | TradingView signature cookie |
| `TURSO_DATABASE_URL` | TV | Turso database URL |
| `TURSO_AUTH_TOKEN` | TV | Turso auth token |
| `OTS_USERNAME` | Forex, TV | OneTimeSecret API username |
| `OTS_API_KEY` | Forex, TV | OneTimeSecret API key |
| `OTS_PASSPHRASE` | Forex, TV | Passphrase for OTS secrets |

---

## 6. Common Operations

### Re-run failed crypto backfill batch

```yaml
workflow_dispatch:
  batch: "3"
  symbols: "GRAMUSDT,LTCUSDT"  # From warning message
```

### Force fresh forex collection

```yaml
workflow_dispatch:
  broker: pepperstone
  mode: backfill
  force_restart: true
```

### Debug MT5 interactively

```yaml
workflow_dispatch (forex-poc):
  keep_alive_minutes: "45"
  broker: pepperstone
```
Then access noVNC via OneTimeSecret link in workflow logs.

### Manual crypto repair

```yaml
workflow_dispatch (crypto-repair):
  symbols: "BTCUSDT,ETHUSDT"
  timeframes: "1m,5m"
```

---

## 7. Output Formats

### audit.json (crypto)

```json
{
  "market": "crypto",
  "source": "binance",
  "audited_at": "2026-07-31T12:00:00Z",
  "symbols_audited": 29,
  "timeframes_audited": 15,
  "total_storage": {
    "shard_count": 1234,
    "total_bytes": 12345678
  },
  "results": [
    {
      "symbol": "BTCUSDT",
      "timeframe": "1m",
      "coverage_pct": 99.95,
      "missing_count": 5,
      "gaps": [
        {"start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:05:00Z"}
      ]
    }
  ]
}
```

### Symbol metadata (forex)

```json
{
  "broker": "pepperstone",
  "exported_at": "2026-07-31T12:00:00Z",
  "symbols": [
    {
      "name": "EURUSD",
      "description": "Euro vs US Dollar",
      "digits": 5,
      "trade_contract_size": 100000,
      "sessions": {
        "trade": [{"day": 1, "from": "00:05", "to": "23:55"}]
      }
    }
  ]
}
```

### tv.json (TradingView symbol check)

```json
{
  "checked_at": "2026-07-31T12:00:00Z",
  "config": "config/forex.yaml",
  "summary": {
    "total": 100,
    "found": 98,
    "not_found": 1,
    "timeout": 1
  },
  "symbols": [
    {
      "symbol": "FOREXCOM:EURUSD",
      "status": "found",
      "info": { /* chart.infos response */ }
    }
  ]
}
```

---

## 8. Troubleshooting

| Symptom | Likely Cause | Solution |
|---------|--------------|----------|
| Crypto daily: 0 candles | Already ran today | Normal behavior |
| Backfill timeout | Too many symbols | Re-run remaining symbols only |
| MT5 login hang | Credential expiry | Update `credentials.enc.yaml` |
| TV timeout | Rate limiting | Increase request delay |
| Cache restore fail | Key mismatch | Use `force_restart: true` |
| HF upload fail | Token expired | Regenerate `HF_TOKEN_*` |
| Cloudflare tunnel fail | cloudflared startup issue | Check `/tmp/cloudflared.log` |
| OTS secret fail | Invalid credentials | Check `OTS_USERNAME`, `OTS_API_KEY` |

### Viewing logs

Workflow logs capture container stdout/stderr (last 100 lines). For forex-poc, artifacts include full logs and screenshots.

### Manual container debugging

```bash
# Crypto
docker run -it --rm \
  -e HF_TOKEN_CRYPTO=... \
  ghcr.io/{owner}/k-line-collector:latest \
  crypto daily --dry-run

# Forex (interactive)
docker run -it --rm \
  -p 6080:6080 \
  -e SOPS_AGE_KEY=... \
  ghcr.io/sheng9571/k-line-collector/forex-mt5:latest
# Then access http://localhost:6080/vnc.html
```

---

## 9. Adding New Markets

1. Create `{market}-daily.yml`, `{market}-backfill.yml`, `{market}-audit.yml`
2. Add Docker image to `k-line-collector` repo
3. Add secrets: `HF_TOKEN_{MARKET}`, `HF_REPO_{MARKET}`
4. Create `reports/{market}/` directory
5. Update root README.md

---

## 10. Budget and Limits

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
5. Free disk space at start of heavy workflows

---

## 11. References

- [.github/README.md](/.github/README.md) — Workflow summary table
- [.github/AGENTS.md](/.github/AGENTS.md) — Detailed workflow documentation
- [reports/REPORTS.md](/reports/REPORTS.md) — Latest audit results
