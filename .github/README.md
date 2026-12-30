# GitHub Workflows

This directory contains all GitHub Actions workflow definitions for K-line data collection across crypto, forex, and TradingView markets.

## Workflow Summary

| Workflow | File | Schedule | Description |
|----------|------|----------|-------------|
| Crypto Daily | `crypto-daily.yml` | Daily UTC 02:04 | Collects yesterday's crypto K-lines |
| Crypto Backfill | `crypto-backfill.yml` | Manual | Historical backfill with 10 parallel batches |
| Crypto Audit | `crypto-audit.yml` | Sunday UTC 06:00 | Scans for gaps, auto-triggers repair |
| Crypto Repair | `crypto-repair.yml` | Manual / Auto | Fills K-line gaps via Binance API |
| Forex Collection | `forex-kline-collection.yml` | Manual / continuation (cron disabled) | Daily/backfill forex via MT5 |
| Forex Symbol Update | `forex-symbol-update.yml` | Manual | Updates broker symbol metadata |
| Forex PoC | `forex-poc.yml` | Manual | Interactive MT5 debugging via noVNC |
| Forex cTrader Daily | `forex-ctrader-daily.yml` | Manual; cron commented out until L4 (icmarkets 21:00 UTC, pepperstone 23:30 UTC, Mon–Fri) | cTrader daily window reconcile |
| Forex cTrader Backfill | `forex-ctrader-backfill.yml` | Manual (self-continues) | cTrader historical backfill to HuggingFace; optional `skip_hf_upload` preview |
| cTrader Audit | `forex-ctrader-audit.yml` | Sunday UTC 08:00 + Manual | Detects gaps and asynchronously dispatches repair |
| cTrader Repair | `forex-ctrader-repair.yml` | Manual (audit dispatches it) | Repairs gaps as a deadline-based chain |
| cTrader Coverage | `forex-ctrader-coverage.yml` | Manual (self-continues) | Discovers earliest bars |
| cTrader Symbol Update | `forex-ctrader-symbol-update.yml` | Daily UTC 01:17 + Manual | Checks both brokers for symbol changes, summarizes each check, and opens a PR when a symbol's id, name, enabled flag or symbol_info changes |
| TV FX Collection | `tv-fx-kline-collection.yml` | Manual | TradingView forex collection |
| TV Symbol Check | `tv-symbol-check-forex.yml` | Saturday UTC 07:00 | Validates forex symbols on TradingView |

## Schedule Overview (UTC)

```
Monday-Friday:
  21:00  cTrader Daily icmarkets (Mon–Fri, when enabled); pepperstone is 23:30 UTC; both cron entries are commented out until L4. MT5 cron is disabled

Daily:
  01:17  cTrader Symbol Update (09:17 UTC+8)
  02:04  Crypto Daily Collection

Saturday:
  07:00  TV Symbol Check - Forex

Sunday:
  06:00  Crypto Audit + Repair
  08:00  cTrader Audit (asynchronously dispatches repair)
```

## Architecture

All workflows pull pre-built Docker images from `ghcr.io`:

| Image | Purpose |
|-------|---------|
| `ghcr.io/{owner}/k-line-collector:latest` | Crypto collector (Python) |
| `ghcr.io/sheng9571/k-line-collector/forex-mt5:latest` | Forex collector (Wine + MT5) |
| `ghcr.io/sheng9571/k-line-collector/tv-collector:latest` | TradingView collector (Node.js) |

Source code lives in the private `k-line-collector` repository. This workflow repo is public to leverage GitHub Actions free tier (2000 min/month).

### Audit reports and repair handoff (candidate)

Both audits fail nonzero on incomplete listing/read, invalid timestamps, deadlines or output-publication failure. Fresh outputs are staged until the selected invocation succeeds; never use stale or partial reports after failure. A successfully established empty read/listing is distinct from an error and known gaps remain reportable. Rerun failed audits in a fresh output directory. Audit coverage is limited to observed ranges, not proof of upstream completeness.

Crypto calls reusable repair only after successful audit, report push and verification that committed bytes match fresh output. Automatic audit and reusable repair require a valid, nonempty `HF_REPO_CRYPTO` dataset secret; the audit explicitly forwards it to repair, and both validate it before checkout. A missing or invalid automatic destination fails rather than falling back to the checked-in dataset. The called workflow also requires the full report commit SHA before checkout and cannot fall back. Manual `workflow_dispatch` retains its existing destination behavior and may omit the SHA and use its checked-out report, without current-run freshness assurance. This describes the candidate workflow, not a live GitHub verification.

Scheduled or default `all` cTrader audit runs `icmarkets` and `pepperstone` separately and sequentially in fresh directories; an explicit broker selects only that broker. All selected audits and broker identities must succeed before any report is copied or committed. Reports are pushed to `reports/forex/ctrader/ctrader_audit_{broker}.json` and committed bytes checked against fresh outputs before dispatch. Each automatic repair receives one matching broker, `report_source=audit`, and the full report commit SHA; it checks out that immutable commit and validates the report's broker before repair. Automatic repair never uses `broker=all`. `report_source` defaults to `audit`: omitted or `audit` requires a valid full SHA before checkout, and unknown values fail. Only explicit `manual` on manual dispatch permits a missing SHA and the checked-out broker report, with identity validation but no audit-run freshness claim; this marker is routing intent, not authentication. A failure before dispatch sends none. Dispatches themselves are not atomic: if a later dispatch fails, inspect already-dispatched brokers and do not blindly retry them.

Report SHAs pin report bytes, not HF state. These are candidate behaviors backed by offline fixtures, not evidence of deployed or live behavior. Separate authorization is required for dispatch and writes; follow the pause/drain and rollback steps below.

## Concurrency Groups

| Group | Placement and members |
|-------|-----------------------|
| `hf-write-kline-crypto` | Workflow-level crypto backfill; job-level crypto daily `collect` and crypto repair `repair` |
| `crypto-daily`, `crypto-repair`, `crypto-audit` | Outer workflow groups for their respective workflows |
| `hf-write-kline-forex-ctrader` | Job-level cTrader backfill `backfill`, daily `daily`, and repair `repair`, including backfill previews |
| `forex-ctrader-backfill-{broker}`, `forex-ctrader-daily-{broker}`, `forex-ctrader-repair-{broker}` | Outer workflow groups for their respective cTrader workflows |

All groups above use `cancel-in-progress: false` and `queue: max`. Crypto audit retains its outer group only; its reusable repair caller does not hold the shared group, but the called repair job does. cTrader audit asynchronously dispatches repair and does not join the shared group; coverage, symbol export, MT5, MT5 PoC, and TV do not join it. Crypto backfill's ten batch jobs remain parallel inside one grouped workflow. Outer and shared groups are intentionally distinct, preventing a parent from waiting on its own shared-group child.

`queue: max` permits at most 100 pending entries per group; overflow cancels arrivals. Ordering is based on when entries begin waiting, not dispatch time; there is no eight-hour, eventual-execution, or cross-repository guarantee. Monitor overflow and stalled chains. For a cTrader backfill continuation, retain the original chain ID and dispatch a new run with `continuation_run_id` set to it, `force_restart=false`, and `skip_hf_upload=false`, not GitHub “Re-run”; do not start duplicate active chains. For crypto, use the reported remaining symbols. Queueing limits contention; it is not an atomic HF write guard and does not protect against local or legacy writers.

Other groups remain independent: MT5 `forex-collection-{broker}-{mode}` cancels daily but preserves backfill; TV retains its own no-cancel groups. See the [controlled cutover and rollback runbook](../README.md#controlled-hf-writer-cutover-and-rollback).

## State Management

Workflows use GitHub Actions cache for state persistence:

| Cache Key Pattern | Purpose |
|-------------------|---------|
| `crypto-last-ts-{run_id}-{run_attempt}` | Crypto Daily cursor; exact attempt restore and verified cleanup |
| `forex-daily-state-{broker}` | Forex daily collection state |
| `forex-backfill-state-{broker}` | Forex backfill progress |
| `forex-backfill-state-manually` | Manual single-symbol forex state |
| `tv-fx-{mode}-state-{run_id}` | TradingView collection state |
| `forex-ctrader-backfill-state-{broker}-{chain_id}-{run_id}` | cTrader backfill chain state; previews do not restore or save |
| (none) | cTrader Daily keeps no cache; it resumes from its dispatched cursor. Repair state is artifact `ctrader-repair-state-{broker}-{run_attempt}` |
| `forex-ctrader-coverage-state-{broker}-{chain_id}-{run_id}` | cTrader coverage chain state |

Cache cleanup varies by workflow; cTrader chain cleanup is scoped and conditional on confirmation of its saved key. Resume an interrupted backfill using a new dispatch, original `continuation_run_id`, `force_restart=false`, and `skip_hf_upload=false`, not GitHub Re-run. The previous cTrader Daily used only local Parquet for its cursor; a fresh runner could skip even after a successful HF Backfill. The cTrader Daily chain has no baseline and no encrypted state; it re-reads HF presence each run (see collector `forex/ctrader/AGENTS.md`, "Daily bootstrap and recovery"). See [Daily recovery and publishing](AGENTS.md#daily-recovery-and-publishing); queueing is not proof of an HF write.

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
