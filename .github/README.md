# GitHub Workflows

This directory contains all GitHub Actions workflow definitions for K-line data collection across crypto, forex, and TradingView markets.

## Workflow Summary

| Workflow | File | Schedule | Description |
|----------|------|----------|-------------|
| Crypto Daily | `crypto-daily.yml` | Daily UTC 02:04 | Collects yesterday's crypto K-lines |
| Crypto Backfill | `crypto-backfill.yml` | Manual | Historical backfill with 10 parallel batches |
| Crypto Audit | `crypto-audit.yml` | Sunday UTC 06:00 | Scans for gaps, auto-triggers repair |
| Crypto Repair | `crypto-repair.yml` | Manual / Auto | Fills K-line gaps via Binance API |
| Forex Collection | `forex-kline-collection.yml` | Mon-Fri UTC 21:00 | Daily/backfill forex via MT5 |
| Forex Symbol Update | `forex-symbol-update.yml` | Manual | Updates broker symbol metadata |
| Forex PoC | `forex-poc.yml` | Manual | Interactive MT5 debugging via noVNC |
| Forex cTrader Daily | `forex-ctrader-daily.yml` | Mon-Fri UTC 21:00 + Manual | cTrader daily collection |
| Forex cTrader Backfill | `forex-ctrader-backfill.yml` | Manual (self-continues) | cTrader historical backfill to HuggingFace; optional `skip_hf_upload` preview |
| TV FX Collection | `tv-fx-kline-collection.yml` | Manual | TradingView forex collection |
| TV Symbol Check | `tv-symbol-check-forex.yml` | Saturday UTC 07:00 | Validates forex symbols on TradingView |

## Schedule Overview (UTC)

```
Monday-Friday:
  21:00  Forex K-line Collection (Tue-Sat 05:00 UTC+8)

Daily:
  02:04  Crypto Daily Collection

Saturday:
  07:00  TV Symbol Check - Forex

Sunday:
  06:00  Crypto Audit + Repair
```

## Architecture

All workflows pull pre-built Docker images from `ghcr.io`:

| Image | Purpose |
|-------|---------|
| `ghcr.io/{owner}/k-line-collector:latest` | Crypto collector (Python) |
| `ghcr.io/sheng9571/k-line-collector/forex-mt5:latest` | Forex collector (Wine + MT5) |
| `ghcr.io/sheng9571/k-line-collector/tv-collector:latest` | TradingView collector (Node.js) |

Source code lives in the private `k-line-collector` repository. This workflow repo is public to leverage GitHub Actions free tier (2000 min/month).

## Concurrency Groups

| Group | Workflows | Behavior |
|-------|-----------|----------|
| `crypto-daily` | crypto-daily | cancel-in-progress |
| `crypto-backfill` | crypto-backfill | no cancel (long-running) |
| `crypto-audit` | crypto-audit | cancel-in-progress |
| `crypto-repair` | crypto-repair | cancel-in-progress |
| `forex-collection-{broker}-{mode}` | forex-kline-collection | cancel daily, preserve backfill |
| `tv-fx-collection-{mode}` | tv-fx-kline-collection | no cancel |
| `tv-symbol-check-forex` | tv-symbol-check-forex | no cancel |

## State Management

Workflows use GitHub Actions cache for state persistence:

| Cache Key Pattern | Purpose |
|-------------------|---------|
| `crypto-last-ts-{run_id}` | Crypto daily last timestamp cache |
| `forex-daily-state-{broker}` | Forex daily collection state |
| `forex-backfill-state-{broker}` | Forex backfill progress |
| `forex-backfill-state-manually` | Manual single-symbol forex state |
| `tv-fx-{mode}-state-{run_id}` | TradingView collection state |

Old caches are automatically cleaned after each run.

## Secrets Required

| Secret | Used By | Purpose |
|--------|---------|---------|
| `GHCR_PAT` | All | Container registry access |
| `K_LINE_COLLECTOR_PAT` | All | Private repo clone |
| `HF_TOKEN_CRYPTO` | Crypto | HuggingFace write (crypto) |
| `HF_REPO_CRYPTO` | Crypto | HuggingFace repo ID |
| `HF_TOKEN_FOREX` | Forex | HuggingFace write (forex) |
| `HF_REPO_FOREX` | Forex, TV | HuggingFace repo ID |
| `SOPS_AGE_KEY` | Forex | Decrypt MT5 credentials |
| `TV_SESSION` | TV | TradingView session cookie |
| `TV_SIGNATURE` | TV | TradingView signature |
| `TURSO_DATABASE_URL` | TV | Turso database URL |
| `TURSO_AUTH_TOKEN` | TV | Turso auth token |
| `OTS_USERNAME` | Forex, TV | OneTimeSecret API |
| `OTS_API_KEY` | Forex, TV | OneTimeSecret API |
| `OTS_PASSPHRASE` | Forex, TV | OTS passphrase |

## See Also

- [Root README](../README.md) — Project overview and usage guide
- [AGENTS.md](AGENTS.md) — Detailed technical reference for AI agents and maintainers
