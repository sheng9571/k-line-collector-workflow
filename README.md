# k-line-collector-workflow

Public workflow repository for scheduling K-line data collection using private `k-line-collector` Docker images.

## Architecture

This repo is **public** to leverage GitHub Actions free runner minutes (2000 min/month). Collector source lives in a private repository; crypto and cTrader workflows mount checked-out source into their images, while TV source is image-baked. This repo contains workflow YAML files and output reports.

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
| [forex-kline-collection](/.github/workflows/forex-kline-collection.yml) | Manual / continuation (cron disabled) | Daily/backfill collection via MetaTrader 5 |
| [forex-symbol-update](/.github/workflows/forex-symbol-update.yml) | Manual | Updates broker symbol metadata and sessions |
| [forex-poc](/.github/workflows/forex-poc.yml) | Manual | Interactive MT5 debugging via noVNC |
| [forex-ctrader-daily](/.github/workflows/forex-ctrader-daily.yml) | Manual; cron commented out until L4 (icmarkets 21:00 UTC, pepperstone 23:30 UTC, Mon–Fri) | cTrader daily window reconcile |
| [forex-ctrader-backfill](/.github/workflows/forex-ctrader-backfill.yml) | Manual (self-continues) | cTrader historical backfill to HuggingFace; chained runs, optional `skip_hf_upload` preview |
| [forex-ctrader-audit](/.github/workflows/forex-ctrader-audit.yml) | Sunday UTC 08:00 / Manual (self-continues) | Detects gaps, one report per symbol; dispatches repair when there are gaps to repair |
| [forex-ctrader-repair](/.github/workflows/forex-ctrader-repair.yml) | Manual dispatch (the audit dispatches it; self-continues) | Fills gaps found by audit; remembers ranges that have no bars |
| [forex-ctrader-publish](/.github/workflows/forex-ctrader-publish.yml) | Called by other cTrader workflows | Opens and merges their pull requests, one at a time |
| [forex-ctrader-coverage](/.github/workflows/forex-ctrader-coverage.yml) | Manual (self-continues) | Discovers earliest available bars |
| [forex-ctrader-symbol-update](/.github/workflows/forex-ctrader-symbol-update.yml) | Daily UTC 01:17 / Manual | Checks IC Markets and Pepperstone for symbol changes; lists changes in the Actions Summary; opens a PR when id/name/enabled or symbol_info changes |

The inputs of every cTrader workflow (meaning and values) are in [.github/README.md](/.github/README.md#ctrader-workflow-inputs).

### TradingView

| Workflow | Schedule | Description |
|----------|----------|-------------|
| [tv-fx-kline-collection](/.github/workflows/tv-fx-kline-collection.yml) | Manual | TradingView forex K-line collection |
| [tv-symbol-check-forex](/.github/workflows/tv-symbol-check-forex.yml) | Saturday UTC 07:00 | Validates forex symbols on TradingView |

### Audit reports and repair handoff (candidate)

Both audits fail nonzero on incomplete listing/read, invalid timestamps, deadlines or output-publication failure. Fresh outputs are staged until the selected invocation succeeds; never use stale or partial reports after failure. A successfully established empty read/listing is distinct from an error and known gaps remain reportable. Rerun failed audits in a fresh output directory. Audit coverage is limited to observed ranges, not proof of upstream completeness.

Crypto calls reusable repair only after successful audit, report push and verification that committed bytes match fresh output. Automatic audit and reusable repair require a valid, nonempty `HF_REPO_CRYPTO` dataset secret; the audit explicitly forwards it to repair, and both validate it before checkout. A missing or invalid automatic destination fails rather than falling back to the checked-in dataset. The called workflow also requires the full report commit SHA before checkout and cannot fall back. Manual `workflow_dispatch` retains its existing destination behavior and may omit the SHA and use its checked-out report, without current-run freshness assurance. This describes the candidate workflow, not a live GitHub verification.

Every cTrader audit run covers one broker; the schedule and `all` start one run per broker that has a symbol export. The run audits the symbols on HF in name order, writes one report per symbol (`reports/forex/ctrader/audit/{broker}/{SYMBOL}.json`), publishes them, and dispatches itself with `resume_after` while symbols are left. A symbol that cannot be audited makes the job red but does not stop the others. The last run dispatches repair with the commit SHA of the published reports when a symbol has gaps to repair; ranges confirmed as no bars (`reports/forex/ctrader/no_bars/{broker}/{SYMBOL}.json`) do not count. `retry_no_bars` (`all`, or symbols such as `EURUSD,GBPUSD`; forwarded to repair) queries those ranges again. Repair checks out the audit reports at that SHA on every link, and the repair reports, the no-bar records and the collector at their current tip. After every link it publishes the finished symbols, and a failed publication is repeated by the next link. Recovery: audit with `resume_after` = `next_cursor` of the job summary; repair with the same `report_sha` plus `state_run_id` and `state_attempt` of the stopped run. Do not use GitHub Re-run.

Report SHAs pin report bytes, not HF state. These are candidate behaviors backed by offline fixtures, not evidence of deployed or live behavior. Separate authorization is required for dispatch and writes; follow the pause/drain and rollback steps below.

## Queueing and safe operations

| Group | Placement and members |
|-------|-----------------------|
| `hf-write-kline-crypto` | Workflow-level crypto backfill; job-level crypto daily `collect` and crypto repair `repair` |
| `crypto-daily`, `crypto-repair`, `crypto-audit` | Outer workflow groups for their respective workflows |
| `hf-write-kline-forex-ctrader` (group 1, Hugging Face) | Job-level cTrader backfill `backfill` (also previews), daily `daily`, audit `audit` (read only, for the shared rate limit) and repair `repair` |
| `repo-write-forex-ctrader` (group 2, pull request and merge) | The job of `forex-ctrader-publish.yml`, called by cTrader audit, repair, coverage and symbol update. It starts from the branch tip and ends after the merge |
| `forex-ctrader-backfill-{broker}`, `forex-ctrader-daily-{broker}`, `forex-ctrader-audit-{broker}`, `forex-ctrader-repair-{broker}` | Outer workflow groups for their respective cTrader workflows |

All groups above use `cancel-in-progress: false` and `queue: max`. Crypto audit retains its outer group only; its reusable repair caller does not hold the shared group, but the called repair job does. The cTrader audit joins group 1 and dispatches repair as a separate run, so it never waits for it. cTrader coverage and symbol export call only cTrader and join group 2 for their pull request. A waiting job runs after the current job ends, so cTrader Daily can wait up to about 5 hours behind a repair link. Crypto, MT5, MT5 PoC and TV are in neither cTrader group. Crypto backfill's ten batch jobs remain parallel inside one grouped workflow. Outer and shared groups are intentionally distinct, preventing a parent from waiting on its own shared-group child.

`queue: max` permits at most 100 pending entries per group; overflow cancels arrivals. Ordering is based on when entries begin waiting, not dispatch time; there is no eight-hour, eventual-execution, or cross-repository guarantee. Monitor overflow and stalled chains. For a cTrader backfill continuation, retain the original chain ID and dispatch a new run with `continuation_run_id` set to it, `force_restart=false`, and `skip_hf_upload=false`, not GitHub “Re-run”; do not start duplicate active chains. For crypto, use the reported remaining symbols. Queueing limits contention; it is not an atomic HF write guard and does not protect against local or legacy writers.

### Controlled HF writer cutover and rollback

These are operational prerequisites for a separately approved rollout, not evidence that it has been deployed. An operator needs authority to inspect and control Actions, collector and workflow refs, caches/state, and the relevant HF dataset; obtain access through the repository and dataset owners without recording secrets. G1 review and explicit authorization are required before deployment; pausing, canceling, dispatching, HF writes, and re-enabling require their own authorization.

1. Per dataset, pause schedules and manual writers and drain running **and queued** backfill, daily, repair, both audit-to-repair paths, reusable repair jobs, and existing self-dispatched continuations. Disabling schedules alone does not remove queued work. Record run and chain IDs, filters, cache/state and HF HEAD; verify actual running workflow refs, mounted collector source and image. Coordinate local writers. For a forex restoration window also pause MT5, PoC and TV uploads, since all can move the same dataset HEAD. Wait for completion or separately authorize cancellation and verify settlement; a killed legacy request can still land, so a quiet HEAD alone is not proof. Unresolved in-flight writes block that dataset's cutover.
2. While drained, deploy reviewed collector `main` first, then the workflow changes. Verify actual source/image and GitHub acceptance of YAML. The planned companion runbook is collector `AGENTS.md` §7.8; confirm it exists and matches the deployed version, rather than assuming it is already deployed.
3. Offline fake-transport tests and a cTrader `skip_hf_upload=true` disposable no-state preview do not prove HF writes. A preview dispatch requires separate authorization and may still contact cTrader/Turso. With authorization, two previews on different outer broker keys can observe shared job exclusion; crypto mixed-level exclusion needs passive observation of independently approved runs or an approved inert non-production rehearsal. Do not dispatch an audit just to create queue pressure: audit may push reports and trigger repair. Without a valid observation, mark scheduling unverified.
4. A real HF write requires a separately authorized narrow target/action, before/after revisions, and exact timestamp-set containment checks. Record whether it committed, was a verified no-op, or collected nothing. The previous cTrader Daily used only local Parquet for its cursor; a fresh runner could skip even after a successful HF Backfill. The cTrader Daily chain has no baseline and no encrypted state; it re-reads HF presence each run (see collector `forex/ctrader/AGENTS.md`, "Daily bootstrap and recovery"). See the [Daily recovery runbook](.github/AGENTS.md#daily-recovery-and-publishing). Empty collection or queue observation is not write proof.
5. After each dataset's own checks, re-enable gradually with separate authorization: daily, repair, then audit; resume saved chains explicitly. Do not implicitly enable MT5 schedules or TV uploads. For the first week inspect canceled/overflow runs, stalled continuations, conflicts/429 deferrals and waits over eight hours.

For rollback, pause and drain again. If reverting both changes, revert workflow YAML first, then collector code, while legacy writers remain off. Reconcile uncertain writes, verify data at the resulting HF HEAD, preserve cache/chain state, and use a separately reviewed restoration where needed. Never roll back HF data by blind overwrite.

## Usage

### Crypto Daily (Automatic)

Runs automatically every day at UTC 02:04 on a healthy cache lineage. The runner copies a readable atomic cursor output, verifies the exact current run/attempt cache before cleanup, and reports unfinished work. HF 429 still requires cooldown and unknown-write reconciliation. See the [Daily recovery runbook](.github/AGENTS.md#daily-recovery-and-publishing).

### Crypto Backfill (Manual)

1. Go to Actions → Crypto Backfill → Run workflow
2. Select batch (1-10) or "all" for parallel execution
3. For specific symbols: enter comma-separated list (e.g., `BTCUSDT,ETHUSDT`)

### Crypto Audit + Repair

Runs automatically every Sunday. To run manually:

1. Actions → Crypto Audit → Run workflow
2. After completion, check `reports/crypto/audit.json` for gaps
3. Repair is called only after successful audit, push, and committed-byte verification; manual repair may select symbols/timeframes and has no current-run freshness guarantee without a report SHA.

### Forex Collection

**MT5 daily mode:** Manual dispatch or continuation; its weekday cron is disabled. cTrader Daily is a separate window reconcile chain with no cache: it resumes from its `resume_after` cursor and dispatches its own next link; see the [Daily recovery runbook](.github/AGENTS.md#daily-recovery-and-publishing).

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
    ├── ctrader/
    │   ├── coverage_icmarkets.json
    │   ├── coverage_pepperstone.json
    │   ├── audit/{broker}/{SYMBOL}.json      # gaps per symbol
    │   ├── repair/{broker}/{SYMBOL}.json     # last repair per symbol
    │   ├── no_bars/{broker}/{SYMBOL}.json    # ranges confirmed as no bars
    │   ├── icmarkets.json
    │   └── pepperstone.json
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

Use `force_restart: true` only when intentionally starting a fresh chain. To resume an interrupted cTrader backfill, use a new dispatch with its original `continuation_run_id`, `force_restart=false`, and `skip_hf_upload=false`; see [workflow state](.github/README.md#state-management).

## See Also

- [.github/README.md](/.github/README.md) — Workflow summary and schedule
- [.github/AGENTS.md](/.github/AGENTS.md) — Detailed technical reference for AI agents and maintainers
- [reports/REPORTS.md](/reports/REPORTS.md) — Latest audit results
