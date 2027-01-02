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
| Forex cTrader Daily | `forex-ctrader-daily.yml` | Cron Mon–Fri (icmarkets 22:30 UTC, pepperstone 23:30 UTC) + manual | cTrader daily window reconcile |
| Forex cTrader Backfill | `forex-ctrader-backfill.yml` | Manual (self-continues) | cTrader historical backfill to HuggingFace; optional `skip_hf_upload` preview |
| cTrader Audit | `forex-ctrader-audit.yml` | Sunday UTC 08:00 + Manual (self-continues) | Detects gaps, one report per symbol; dispatches repair when there are gaps to repair |
| cTrader Repair | `forex-ctrader-repair.yml` | Manual (audit dispatches it; self-continues) | Repairs gaps; remembers ranges that have no bars |
| cTrader Publish | `forex-ctrader-publish.yml` | Called by other cTrader workflows | Opens and merges their pull requests, one at a time |
| cTrader Coverage | `forex-ctrader-coverage.yml` | Manual (self-continues) | Discovers earliest bars |
| cTrader Symbol Update | `forex-ctrader-symbol-update.yml` | Daily UTC 01:17 + Manual | Checks both brokers for symbol changes, summarizes each check, and opens a PR when a symbol's id, name, enabled flag or symbol_info changes |
| TV FX Collection | `tv-fx-kline-collection.yml` | Manual | TradingView forex collection |
| TV Symbol Check | `tv-symbol-check-forex.yml` | Saturday UTC 07:00 | Validates forex symbols on TradingView |

## cTrader Workflow Inputs

Actions → choose the workflow → **Run workflow** → branch `main`. Leave a field empty unless the table gives a reason to fill it. "Set by the chain" means that a run fills the field for its next run; fill it only to continue a stopped chain. Do not use GitHub **Re-run** for a chain.

- Symbols use the exact cTrader name, for example `EURUSD`. Lists are separated by commas without spaces: `EURUSD,GBPUSD`.
- Timeframes: `M1,M2,M3,M4,M5,M10,M15,M30,H1,H4,H12,D1,W1,MN1`. `M1` is one minute and `MN1` is one month.
- A broker ID is `icmarkets` or `pepperstone`.

What a red run means, for all cTrader workflows:

- **Names in the summary, and the next run was started:** only these symbols have a problem. The chain continues without them. Daily tries them again on the next day, repair after the next audit.
- **The chain stopped:** read the reason in the summary, fix it, and continue as described for the workflow. Do not use GitHub Re-run.
- Short outages of cTrader, Hugging Face, Turso or GitHub do not stop a run: it waits and tries again (log: `does not answer`, `HF read failed`, `waits`, `Retrying`). A run can look idle for up to about 30 minutes.

### Forex cTrader Audit

Finds missing bars on Hugging Face, then starts repair when there is something to repair.

| Input | Meaning | Value |
|-------|---------|-------|
| `broker` | Broker to audit | Broker ID, or `all` (default, one run per broker) |
| `retry_no_bars` | Query ranges again that were already confirmed as having no bars. Passed on to repair | Empty (default): skip them. `EURUSD,GBPUSD`: only these symbols. `all`: every symbol of the broker |
| `resume_after` | Continue after this symbol. Set by the chain | Empty for a new audit. After a stopped run: `next_cursor` from its job summary, for example `EURUSD`. Not with `broker=all` |

### Forex cTrader Repair

Fills the gaps of an audit. The audit starts it, so a manual run is normally needed only to continue a stopped chain.

| Input | Meaning | Value |
|-------|---------|-------|
| `broker` | Broker to repair | One broker ID; `all` is not accepted |
| `report_sha` | Commit that holds the audit reports to work on | Required. Full 40-character SHA of the commit "chore: update cTrader audit results"; to continue a chain, the same SHA as the stopped run |
| `state_run_id` | Run that holds the saved progress. Set by the chain | Empty for a new repair. To continue: the run ID of the stopped run (the number in its URL after `/runs/`). Saved progress is kept for 7 days |
| `state_attempt` | Attempt of that run. Set by the chain | Empty for a new repair. To continue: normally `1`. Always together with `state_run_id` |
| `retry_aged_out_range` | Try gaps again that were given up 90 days after the first attempt | Off (default) or on |
| `retry_no_bars` | Query ranges again that were already confirmed as having no bars | As in the audit. Only for a new repair, not together with `state_run_id` |

### Forex cTrader Backfill

Downloads the full history of a broker. M1 to M30 are stored in one file per year, H1 and longer in one file.

- The problem of one symbol or timeframe does not stop the others. It is tried again later. If it still fails, the last run of the chain is red with `finished, but not loaded: <names and reasons>`; everything else is loaded, and Daily and audit run as usual.
  - Symbols in that list: fix the cause, then run Backfill with the same `continuation_run_id`. Only these symbols are tried again.
  - Timeframes in that list (`EURUSD/M1`): run a new Backfill with only these `symbols` and `timeframes`.
  - `old_shard_layout`: the symbol still has monthly files on Hugging Face. Delete `data/<SYMBOL>/CTRADER_<BROKER>` there first.
- A red run with another reason stopped the chain early, for example an outage or missing access. Fix the cause and run Backfill with `continuation_run_id` = the run ID of the first run. Do this within 7 days: GitHub then deletes the saved progress.
- `HF upload waits ... s (rate limit)` in the log is normal: the run continues by itself.
- Estimated time for all symbols: icmarkets about 1.5 days, pepperstone about 4 to 5 days. The chain continues by itself, and the other cTrader jobs run between its links.

| Input | Meaning | Value |
|-------|---------|-------|
| `broker` | Broker to download | Broker ID (default `icmarkets`), or `all` |
| `symbols` | Limit to these symbols | Empty: the broker whitelist. Or a list |
| `timeframes` | Limit to these timeframes | Empty: all 14. Or a list such as `H1,D1` |
| `force_restart` | Ignore the saved progress of the chain | `false` (default) or `true` |
| `continuation_run_id` | Chain to continue. Set by the chain | Empty for a new backfill. To continue: the run ID of the first run of the chain, with the same symbols and timeframes |
| `deadline_minutes` | Time budget of one run; the chain continues in the next run | `1` to `315` (default `315`). Too short can end in `no progress in this run` |
| `skip_hf_upload` | Preview: collects data but uploads nothing to Hugging Face and does not continue | `false` (default) or `true`. `true` not together with `continuation_run_id` |

### Forex cTrader Daily

Fills missing bars of the last 7 days for series that already exist on Hugging Face. Every run covers all timeframes. It starts by itself from Tuesday to Saturday at 06:30 (icmarkets) and 07:30 (pepperstone) UTC+8. Estimated time when all symbols are on Hugging Face: at most about 2 hours (icmarkets) and 18 hours (pepperstone).

| Input | Meaning | Value |
|-------|---------|-------|
| `broker` | Broker to update | `icmarkets` or `pepperstone`; required |
| `symbols` | Limit to these symbols | Empty: the broker whitelist. Or a list |
| `resume_after` | Continue after this position. Set by the chain | Empty for a new run. After a stopped run: `next_cursor` from its summary, in the form `icmarkets/EURUSD/H1` |

### Forex cTrader Coverage Discovery

Finds the earliest available bar of every symbol and timeframe. Backfill uses the result as its start.

| Input | Meaning | Value |
|-------|---------|-------|
| `broker` | Broker to search | `all` (default), `icmarkets` or `pepperstone` |
| `symbols` | Limit to these symbols | Empty: the broker whitelist. Or a list |
| `timeframes` | Limit to these timeframes | Empty: all 14. Or a list |
| `force_restart` | Ignore the saved progress of the chain | `false` (default) or `true` |
| `continuation_run_id` | Chain to continue. Set by the chain | Empty for a new search. To continue: the run ID of the first run of the chain, with the same broker, symbols and timeframes |
| `probe_only` | Only measure the request limits of the API: uploads an artifact, opens no pull request | `false` (default) or `true`; with `true` at most one symbol (default `EURUSD`) |
| `deadline_minutes` | Time budget of one run; the chain continues in the next run | `1` to `315` (default `315`) |

### Forex cTrader Symbol Update

Compares the symbol list of the broker with the last saved list and opens a pull request when it changed.

| Input | Meaning | Value |
|-------|---------|-------|
| `broker` | Broker to check | `all` (default), `icmarkets` or `pepperstone` |

`Forex cTrader Publish Reports` has no inputs for people: other workflows call it.

## Schedule Overview (UTC)

```
Monday-Friday:
  22:30  cTrader Daily icmarkets (06:30 UTC+8 the next day)
  23:30  cTrader Daily pepperstone (07:30 UTC+8 the next day)
  MT5 cron is disabled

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

Every cTrader audit run covers one broker; the schedule and `all` start one run per broker that has a symbol export. The run audits the symbols on HF in name order, writes one report per symbol (`reports/forex/ctrader/audit/{broker}/{SYMBOL}.json`), publishes them, and dispatches itself with `resume_after` while symbols are left. A symbol that cannot be audited makes the job red but does not stop the others. The last run dispatches repair with the commit SHA of the published reports when a symbol has gaps to repair; ranges confirmed as no bars (`reports/forex/ctrader/no_bars/{broker}/{SYMBOL}.json`) do not count. `retry_no_bars` (`all`, or symbols such as `EURUSD,GBPUSD`; forwarded to repair) queries those ranges again. Repair checks out the audit reports at that SHA on every link, and the repair reports, the no-bar records and the collector at their current tip. After every link it publishes the finished symbols, and a failed publication is repeated by the next link. Recovery: audit with `resume_after` = `next_cursor` of the job summary; repair with the same `report_sha` plus `state_run_id` and `state_attempt` of the stopped run. Do not use GitHub Re-run.

Report SHAs pin report bytes, not HF state. These are candidate behaviors backed by offline fixtures, not evidence of deployed or live behavior. Separate authorization is required for dispatch and writes; follow the pause/drain and rollback steps below.

## Concurrency Groups

| Group | Placement and members |
|-------|-----------------------|
| `hf-write-kline-crypto` | Workflow-level crypto backfill; job-level crypto daily `collect` and crypto repair `repair` |
| `crypto-daily`, `crypto-repair`, `crypto-audit` | Outer workflow groups for their respective workflows |
| `hf-write-kline-forex-ctrader` (group 1, Hugging Face) | Job-level cTrader backfill `backfill` (also previews), daily `daily`, audit `audit` (read only, for the shared rate limit) and repair `repair` |
| `repo-write-forex-ctrader` (group 2, pull request and merge) | The job of `forex-ctrader-publish.yml`, called by cTrader audit, repair, coverage and symbol update. It starts from the branch tip and ends after the merge |
| `forex-ctrader-backfill-{broker}`, `forex-ctrader-daily-{broker}`, `forex-ctrader-audit-{broker}`, `forex-ctrader-repair-{broker}` | Outer workflow groups for their respective cTrader workflows |

All groups above use `cancel-in-progress: false` and `queue: max`. Crypto audit retains its outer group only; its reusable repair caller does not hold the shared group, but the called repair job does. The cTrader audit joins group 1 and dispatches repair as a separate run, so it never waits for it. cTrader coverage and symbol export call only cTrader and join group 2 for their pull request. A waiting job runs after the current job ends, so cTrader Daily can wait up to about 5 hours behind a repair link. Crypto, MT5, MT5 PoC and TV are in neither cTrader group. Crypto backfill's ten batch jobs remain parallel inside one grouped workflow. Outer and shared groups are intentionally distinct, preventing a parent from waiting on its own shared-group child.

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
