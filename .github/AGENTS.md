# .github/workflows — Agent & Maintainer Guide

## 1. Architecture

### Repository Structure

```
k-line-collector-workflow/          # Public repo (this repo)
├── .github/
│   ├── workflows/                  # 15 GitHub Actions workflow definitions
│   │   ├── crypto-audit.yml
│   │   ├── crypto-backfill.yml
│   │   ├── crypto-daily.yml
│   │   ├── crypto-repair.yml
│   │   ├── forex-ctrader-audit.yml
│   │   ├── forex-ctrader-backfill.yml
│   │   ├── forex-ctrader-coverage.yml
│   │   ├── forex-ctrader-daily.yml
│   │   ├── forex-ctrader-publish.yml
│   │   ├── forex-ctrader-repair.yml
│   │   ├── forex-ctrader-symbol-update.yml
│   │   ├── forex-kline-collection.yml
│   │   ├── forex-poc.yml
│   │   ├── forex-symbol-update.yml
│   │   ├── tv-fx-kline-collection.yml
│   │   └── tv-symbol-check-forex.yml
│   ├── README.md                   # Workflow summary table
│   ├── AGENTS.md                   # This file (detailed reference)
│   └── CLAUDE.md                   # Points to AGENTS.md
├── reports/
│   ├── REPORTS.md                  # Audit summary
│   ├── crypto/
│   │   └── audit.json              # Crypto gap audit results
│   └── forex/
│       ├── ctrader/                # cTrader coverage, audit, and symbol snapshots
│       │   ├── coverage_icmarkets.json
│       │   ├── coverage_pepperstone.json
│       │   ├── audit/{broker}/{SYMBOL}.json      # gaps per symbol
│       │   ├── repair/{broker}/{SYMBOL}.json     # last repair per symbol
│       │   ├── no_bars/{broker}/{SYMBOL}.json    # ranges confirmed as no bars
│       │   ├── icmarkets.json
│       │   └── pepperstone.json
│       └── symbols/                # Broker symbol metadata
│           ├── pepperstone.json
│           ├── capitalcom.json
│           └── tv.json
├── scripts/
│   └── generate_symbol_summary.py  # TV symbol check report generator
├── README.md                       # User-facing overview
├── AGENTS.md                       # Root agent guide
└── CLAUDE.md                       # Points to AGENTS.md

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

| Image | Registry | Technology | Used By |
|-------|----------|------------|---------|
| `k-line-collector:latest` | `ghcr.io/{owner}/` | Python 3.12 | crypto-* |
| `forex-mt5:latest` | `ghcr.io/sheng9571/k-line-collector/` | Wine + MT5 + noVNC | forex-* |
| `tv-collector:latest` | `ghcr.io/sheng9571/k-line-collector/` | Node.js 20 | tv-* |

### Data Storage

| Market | Storage | Format |
|--------|---------|--------|
| Crypto | HuggingFace (`HF_REPO_CRYPTO`) | Parquet shards by symbol/timeframe/year-month |
| Forex | HuggingFace (`HF_REPO_FOREX`) | Parquet shards by broker/symbol/timeframe. cTrader: one file per year for M1 to M30, one file for H1 and longer. MT5: monthly files |

---

## 2. Crypto Workflows

### crypto-daily.yml

**Schedule:** Daily at UTC 02:04 (after Binance daily close)

**Concurrency:** outer `crypto-daily` and shared `hf-write-kline-crypto` on `collect`; both queue without cancellation.

**Inputs** (recovery only; leave all three empty for a normal manual run):

| Input | Description | Default |
|-------|-------------|---------|
| `recovery_cache_key` | Start from this cache instead of the one of the previous attempt. Exact key `crypto-last-ts-{run_id}-{run_attempt}` of an earlier attempt whose cache was verified | empty |
| `reconciled_attempt_key` | Confirms that the unknown Hugging Face writes of the last attempt were reviewed. Exact key of that attempt | empty |
| `legacy_cooldown_until` | Only when the previous run used the old cache format: reviewed end of the cooldown in Unix seconds, `0` if none | empty |

**Flow:** Select an exact prior cache, run the collector with a read-only input cache and separate output mount, then copy, save and verify the current attempt before deleting its predecessor. The runner reports remaining symbols even when publication fails. `LAST_TS_CACHE_PATH` and `LAST_TS_OUTPUT_PATH` retain their JSON schema. Permissions are `contents: read` and `actions: write`. See [Daily recovery and publishing](#daily-recovery-and-publishing).

### crypto-backfill.yml

**Trigger:** Manual only (`workflow_dispatch`)

**Concurrency:** workflow-level `hf-write-kline-crypto`, no cancel, queue max; the ten batch jobs remain parallel.

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `symbols` | Comma-separated symbols (overrides batches) | empty |
| `batch` | Batch number 1-10 or "all" | all |

**Batches (10 parallel jobs):**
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

**Timeout:** 350 minutes per job, `--deadline-minutes 315` enforced in CLI

**Remaining Symbols:** On a graceful deadline stop or an unconfirmed upload, unfinished symbols are written to `/tmp/remaining_symbols.txt` in the container and logged by the runner's `always()` step. All 11 jobs mount `/tmp/collector-output` as the container's `/tmp` and give only that directory mode `1777` (sticky, like `/tmp`) so the non-root collector can write there. For upload failures, inspect the safe `HF publication` log and reconcile any unknown write before retrying unfinished work.

### crypto-audit.yml

**Schedule:** Sunday at UTC 06:00

**Concurrency:** outer `crypto-audit`, no cancel, queue max; the audit and reusable-workflow caller do not hold the shared crypto group.

**Permissions:** `contents: write`

**Flow:**
1. Checkout workflow repo
2. Run `crypto audit` command in Docker container
3. Inspect selected parquet shards on HuggingFace; fail if scope cannot be fully inspected
4. Detect missing candles (gaps)
5. Generate `reports/crypto/audit.json`
6. After successful audit, commit and push reports (`[skip ci]`), then verify committed bytes match fresh output
7. Pass the exact report commit SHA to `crypto-repair.yml` via `workflow_call`; failures block the call

**Output Schema (`reports/crypto/audit.json`):**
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

### crypto-repair.yml

**Trigger:** Manual (`workflow_dispatch`) or auto-triggered by crypto-audit (`workflow_call`)

**Concurrency:** outer `crypto-repair` and shared `hf-write-kline-crypto` on `repair`, both no cancel and queue max.

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `report_sha` | Full report commit SHA; required for `workflow_call` | empty for manual dispatch only |
| `symbols` | Comma-separated symbols to repair | empty (all from audit.json) |
| `timeframes` | Comma-separated timeframes to repair | empty (all from audit.json) |

**Flow:**
1. Validate report SHA and checkout that immutable commit for automatic calls; manual dispatch without SHA uses its checkout
2. Run `crypto repair` command with gap information
3. For each gap, fetch candles from Binance REST API (`/api/v3/klines`)
4. Write repaired data to parquet
5. Upload to HuggingFace
6. Output `repair_report.json` as artifact

**Rate Limits:** Binance allows ~1200 requests/minute. Repair typically uses <500 requests.

---

## 3. Forex Workflows

### forex-kline-collection.yml

**Trigger:** Manual dispatch and continuation; the Mon-Fri UTC 21:00 cron is commented out.

**Concurrency:** `forex-collection-{broker}-{mode}`, cancel daily mode only (preserve backfill)

**Permissions:** `contents: write`, `actions: write`

**Strategy:** `max-parallel: 1`, matrix over brokers

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `broker` | pepperstone / capitalcom / all | pepperstone |
| `mode` | daily / backfill | daily |
| `symbols` | Comma-separated canonical symbols | empty (all) |
| `timeframes` | Comma-separated timeframes | empty (all 15) |
| `force_restart` | Ignore existing state | false |
| `skip_hf_upload` | Debug mode (no upload) | false |
| `continuation_run_id` | Internal: for time-limit continuations | empty |
| `keep_alive_minutes` | noVNC debug access | 0 |

**Timeframes (15 native MT5):**
`1min, 3min, 5min, 10min, 15min, 30min, 1h, 2h, 4h, 6h, 8h, 12h, D1, W1, M1`

**Flow:**
1. Free disk space (remove dotnet, android SDK, etc.)
2. Checkout workflow repo, clone collector repo
3. Pull `forex-mt5:latest` image
4. Determine state cache key based on mode/symbols
5. Restore state from cache
6. Start Docker container with Wine + MT5 + noVNC
7. Start Cloudflare tunnel for remote noVNC access
8. Publish noVNC URL via OneTimeSecret (for debugging)
9. Copy symbol JSON from `reports/forex/symbols/{broker}.json`
10. Run MT5 collection via Wine Python
11. Upload to HuggingFace
12. Save state to cache, clean old caches
13. If `needs_more=true` in output, trigger continuation run

**State Cache Keys:**
| Condition | Cache Key |
|-----------|-----------|
| Symbols specified | `forex-backfill-state-manually` |
| Backfill mode | `forex-backfill-state-{broker}` |
| Daily mode | `forex-daily-state-{broker}` |

**State Files:**
- `run_state.json` — Current progress (symbols todo/done/failed)
- `last_ts_cache.json` — Last timestamp per symbol/timeframe (daily mode only)

**Continuation Mechanism:** When approaching GitHub's 6-hour limit, the collector sets `needs_more=true` in output. The workflow then auto-triggers a new run with the same parameters and `continuation_run_id` set. After 30-second delay, `gh workflow run` triggers the next run.

**Brokers:**
| Broker | MT5 Server |
|--------|------------|
| pepperstone | Pepperstone-Demo |
| capitalcom | Capital.ComBah-Demo |

### forex-symbol-update.yml

**Trigger:** Manual only

**Permissions:** `contents: write`, `pull-requests: write`

**Purpose:** Updates broker symbol metadata and trading session schedules.

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `brokers` | Comma-separated or "all" | all |
| `keep_alive_minutes` | noVNC debug access | 0 |

**Flow:**
1. Free disk space
2. Checkout workflow repo, clone collector repo
3. Pull `forex-mt5:latest` image
4. Start container with noVNC
5. Start Cloudflare tunnel + OneTimeSecret for noVNC URL
6. For each broker (sequential, MT5 cannot run concurrently):
   - Export symbol metadata via `main.py --export-only`
   - Export session schedules via `run_export_sessions.py`
7. Merge session data into symbol JSON via `merge_sessions.py --delete-session-source`
8. Create PR with changes via `gh pr create`
9. Enable auto-merge on PR (`gh pr merge --auto --squash`)

**Output:** `reports/forex/symbols/{broker}.json`

### forex-poc.yml

**Trigger:** Manual only

**Timeout:** 90 minutes

**Purpose:** Interactive MT5 debugging session via noVNC.

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `keep_alive_minutes` | Minutes to keep runner alive | 45 |
| `broker` | Broker to use | empty (all) |

**Features:**
- **Builds Docker image from source** (not pre-built) — useful for testing changes
- Cloudflare tunnel + OneTimeSecret for secure noVNC access
- Captures screenshots on exit via `import -window root`
- Uploads logs and screenshots as artifacts (retention: 3 days)

**Artifacts:**
- `/tmp/final-screenshots/*.png`
- `/tmp/container-stdout.log`
- `/tmp/container-stderr.log`
- `/tmp/cloudflared.log`

---

### Daily recovery and publishing

**Crypto Backfill:** the dedicated runner directory mounted as container `/tmp` originally had mode `0755`, so the non-root collector (UID 30678 in the shared image) could not write `remaining_symbols.txt`. The 11 jobs set only that output mount to sticky `1777`. Do not run the collector as root to work around this.

**Crypto Daily:** the container receives `--deadline-minutes 315` inside a 350-minute job, leaving time for settlement and cache handoff. An incomplete source timeframe without a saved cursor does not stage or publish, so its next fresh runner cannot skip the gap by bootstrapping from its own later upload. The observed `cp: Permission denied` was a different issue: `mkstemp` made `last_ts.json` `0600`, even though the directory was writable. The collector sets only the cursor output to `0644` before atomic replacement. Restore uses the preceding executed attempt's verified exact key. After a validated atomic copy, save `crypto-last-ts-{run_id}-{run_attempt}`, and confirm the new exact cache on this ref before deleting only the explicit predecessor by cache ID. An Actions cache warning may leave the action green; green alone is not save proof. A missing or invalid output/restore or ambiguous listing/history blocks and retains earlier keys. The cache also retains a separate `publication.json`: the last attempt's unknown write deliberately blocks subsequent publication until separately reviewed reconciliation and an exact `reconciled_attempt_key` acknowledgement on manual dispatch. The saved cooldown must elapse even with that acknowledgement. Restoring an older verified cursor does not bypass the latest publication checkpoint. Missing checkpoint or eviction requires reviewed intervention; there is no automatic reset. The history lookup is bounded (1,000 listed rows, at most 100 candidate attempts); do not widen into prefix fallback. A successful first-attempt legacy key can be migrated after validation. Legacy runs used `crypto-last-ts-{run_id}` and did not produce a separate `publication.json` or an attempt-suffixed cache: never invent one. If the last legacy run failed, inspect its HF publication outcome, relevant retry-after/cooldown, and the known-good cursor. After independently reviewing those facts, manual recovery selects the verified old cursor with `recovery_cache_key=crypto-last-ts-<old_run>` and records the reconciled legacy attempt as `reconciled_attempt_key=crypto-last-ts-<failed_run>-1`; the latter is an acknowledgement, not a cache key. Supply `legacy_cooldown_until` as the reviewed Unix-seconds expiry from that attempt's safe rate-limit log, or `0` only when review established no cooldown. The workflow refuses a missing, malformed or unexpired expiry. Do not fill these fields merely because a cache exists. For a new-format attempt, the exact prior publication checkpoint remains mandatory, including any active cooldown. An evicted key cannot be restored by naming it. If the remaining file is missing/unreadable on failure, treat all configured symbols as potentially unfinished; recover the verified cursor before retrying.

**HF batching:** Crypto Daily now coalesces actual changes across symbol/timeframe units; cTrader Daily already hands multiple touched paths per broker to the shared publisher, and the new opt-in path prepares one bounded window. The shared publisher caps each commit at 100 files/32 MiB after remote merge and guards the exact `parent_commit`; Crypto Daily also caps its retained local staged payloads. The controlled 28×15 Crypto fixture measured 399 → 5 actual guarded-commit calls (same timestamp sets and cursor proofs; 420 simulated source units in each, 21 original verified no-ops). This is offline, not production quota or a promise of no 429. A queue controls concurrency, not quota. cTrader backfill, Daily and repair wait for the cooldown by themselves and send only the unconfirmed shards again (log `HF upload waits`); do not cancel such a run. Otherwise, on `phase=commit http_status=429`, respect the provided cooldown; `unknown` is not proof of failure. Reconcile read-only and never blind-retry. LFS verify authenticates an object against the announced HTTPS destination/OID/size; it does not protect timestamp history. Do not forward action headers or HF credentials to an external destination. `parent_commit` guards replacement; the merge retains old timestamps while equal timestamp values may change.

**cTrader Daily:** no manifest, state key, anchor variable or cache. The job is per broker (`icmarkets` or `pepperstone`, never `all`), with an optional `symbols` filter and an optional `resume_after` cursor (`broker/symbol/timeframe`). There is no timeframe input; every run covers all 14 timeframes. The job always passes `--schedule-json /app/schedule/{broker}.json` (the read-only broker snapshot). The collector step is `continue-on-error`, followed by a final gate: the summary and dispatch steps always run, and the job fails on any non-success collector outcome, a fatal summary, a missing summary, a failed next-link dispatch (plan-v19 12.6 h), or symbols that could not be uploaded (`failed_symbols`; the next link is dispatched before). Each run uploads `ctrader-daily-summary-{broker}-{run_attempt}` (7 days). A non-fatal run with remaining work dispatches the next run with `next_cursor`; recovery is a manual dispatch with the last summary's `next_cursor`, not GitHub Re-run. The refetch cap is code in `forex/ctrader/run_limits.py`, not a workflow variable. The cron runs Monday to Friday at 22:30 UTC (icmarkets) and 23:30 UTC (pepperstone), after the New York close; the workflow makes no git commit and opens no PR. First live runs: 2027-01-01 (EURUSD).

cTrader Daily (window reconcile, `daily_window_reconcile.py`) keeps no cache, no prepared or settled generation and no encrypted state. Each run re-reads HF presence for the 7-day window of existing series, fetches the missing bars in batches of up to 50 queries per connection (capped per unit by `run_limits.py`), uploads through the shared publisher whenever a batch is full and writes `next_cursor` to its summary after every upload. The next link receives that cursor as the `resume_after` dispatch input. A unit whose publication is unknown, deferred or unvisited stays pending and stops the cursor; a later run finds it again by re-reading HF. An oversize part (`oversize`) and a refused upload (`upload_rejected`) are recorded in `errors[]` and do not block the cursor. Missing bars older than 7 days are not retried by Daily; the repair chain and the audit are the recovery path. A clean weekly Audit is not upstream completeness.

**Checks and rollout:** from this repo run `PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_*.py'`. Verify both YAMLs and bash step syntax. No mock proves Actions cache storage or live publication. Coordinate pause/drain and settle unknown writes before collector-then-workflow cutover; separately authorize the narrow existing-shard comparison on two fresh cTrader runners. Roll back workflow first, preserve protected state and keep legacy writers off until reconciliation. Do not blindly restore HF files.

### cTrader Workflows

The cTrader workflows (except `forex-ctrader-publish.yml`, which runs no container) use the shared `k-line-collector:latest` image with mounted collector source (no Wine, no SOPS). Deployment status must be verified separately.

| Workflow | Trigger | Concurrency | Purpose |
|----------|---------|-------------|---------|
| `forex-ctrader-symbol-update.yml` | Daily UTC 01:17 / Manual | `forex-ctrader-symbol-update`, no-cancel | Compare both broker symbol lists (id, name, enabled, symbol_info) → Actions Summary; PR on any content change, including symbol_info; job timeout 350 min |
| `forex-ctrader-coverage.yml` | Manual | single group `forex-ctrader-coverage`, no-cancel | Find earliest data per symbol/TF → PR |
| `forex-ctrader-backfill.yml` | Manual (+ self-dispatched continuation) | per-broker outer + shared cTrader job | Historical backfill → HF + self-trigger |
| `forex-ctrader-daily.yml` | Cron Mon–Fri (icmarkets 22:30 UTC, pepperstone 23:30 UTC) + manual | per-broker outer + shared cTrader job | Daily window reconcile; `--schedule-json` always passed; final gate fails on any non-success collector outcome |
| `forex-ctrader-audit.yml` | Cron Sun 08:00 UTC + Manual | workflow group `forex-ctrader-audit-{broker}`; audit job in group 1 | Gap detection per symbol for one broker (`all` starts one run per broker). Inputs `broker`, `retry_no_bars`, `resume_after`. Dispatches its next link, then repair when there are gaps to repair |
| `forex-ctrader-repair.yml` | Manual (`workflow_dispatch`); the audit dispatches it | workflow group `forex-ctrader-repair-{broker}`; repair job in group 1 | Gap-filling chain. Inputs `broker`, `report_sha` (required on every link), `state_run_id`, `state_attempt`, `retry_aged_out_range`, `retry_no_bars` (first link only). State artifact handoff; "Fix output permissions" makes the 0600 files of the container readable; finished symbols are published after every link; red when a link is fatal, leaves no readable `chain_state.json`, or passed over symbols (`failed_symbols`; the chain continues) |
| `forex-ctrader-publish.yml` | Called (`workflow_call`) by cTrader audit, repair, coverage and symbol update | job group `repo-write-forex-ctrader` | Applies an artifact (`files/`, `delete.txt`, `body.md`) to the branch tip with `scripts/apply_ctrader_reports.py`, opens the PR, waits for the merge (up to 10 min) and returns the commit SHA. The only cTrader job with `contents: write` |

**Retries:** `git clone`, `docker pull`, `gh run download` and `gh workflow run` in the cTrader workflows are tried 3 times (after 15 and 60 s). A dispatch that succeeded although `gh` reported an error can start a link twice; the runs queue and the conditional HF commit protects the data. The audit start for `all` tries every broker and is red when one could not be started.

The Daily chain re-reads HF presence each run and uses no baseline or encrypted generation. See [Daily recovery and publishing](#daily-recovery-and-publishing).

**Symbol monitoring:** The scheduled run checks Pepperstone and IC Markets daily at 01:17 UTC (09:17 UTC+8). Manual dispatch can select either broker or `all`. The Actions Summary compares `symbol_id` values for each broker against the last published snapshot, using older snapshots with the same account and environment to distinguish first-seen IDs from returns. It lists first-seen enabled/disabled, disabled, re-enabled, missing, reappeared, and renamed symbols, including zero counts on no-change runs. This is sampled observation, not an event feed or a record of the exact change time. A missing ID is not proof of disablement. Only successful, validated exports with changes update the snapshots via the existing PR flow; a pending snapshot PR blocks a subsequent run on that branch. This workflow does not dispatch coverage, backfill, or repair.

Metadata and timeout (schema v2): the compare uses canonical content excluding `generated_at`. A change in `symbol_id`, name, enabled or `symbol_info` opens a PR; `symbol_info` changes are reported in the "Symbol info changed" category. Identical content writes nothing. The v1 to v2 transition writes one count-only summary line. A v2 baseline replaced by a v1 fresh export is refused (`ValueError`, exit 1, no write). The job `timeout-minutes` is 350 (`forex-ctrader-symbol-update.yml`); this is a workflow-file job setting, not a GitHub limit. Worst-case export bounds: icmarkets 2010.7 s, pepperstone 4335.7 s, `BROKER=all` 6346.4 s (bound and cap in `forex/ctrader/AGENTS.md` §10.1 of the collector repo). `BROKER=all` runs both brokers in one export step: one broker's failure fails the step, compare is skipped for both, and no PR is opened. Deployment order: merge this workflow-repo change before the collector change (collector `forex/ctrader/AGENTS.md` §10.1).

**Key differences from MT5 workflows:**
- Uses shared `k-line-collector:latest` image (no Wine, no dedicated image)
- No `SOPS_AGE_KEY` required — OAuth2 credentials stored in Turso
- No `keep_alive_minutes` / noVNC

**Secrets required:** `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `HF_TOKEN_FOREX`, `HF_REPO_FOREX` (coverage and backfill previews with `skip_hf_upload=true` do not pass the HF secrets)

**State cache keys:**
- `forex-ctrader-backfill-state-{broker}-{chain_id}-{run_id}` (`chain_id` = `continuation_run_id` or the first run's `run_id`; restored only on continuation without `force_restart` and not in skip mode, fallback prefix `forex-ctrader-backfill-state-{broker}-{chain_id}-`)
  Backfill saves the state cache only when a non-empty `ctrader_run_state*.json` exists and the run is not a preview, and deletes old caches only after `gh cache list` confirms this run's exact key; it deletes only keys of the same chain prefix (exact JSON key compare), never other chains or legacy keys (left to GitHub's 7-day eviction).
- cTrader Daily and audit: no cache (the cursor is a dispatch input). Repair: artifact `ctrader-repair-state-{broker}-{run_attempt}` (7 days), not a cache key.
- `forex-ctrader-coverage-state-{broker}-{chain_id}-{run_id}` (`chain_id` = `continuation_run_id` or the first run's `run_id`; restored only on continuation without `force_restart`, fallback prefix `forex-ctrader-coverage-state-{broker}-{chain_id}-`)
  Coverage saves the state cache only when a non-empty `coverage_state*.json` exists (step "Check state exists"), and deletes old state caches only after that and only when `gh cache list` confirms this run's exact key. A run that fails before Restore, or whose save fails, keeps the chain's previous cache. Resume an interrupted chain with a new dispatch using `continuation_run_id`, not GitHub "Re-run" (same `run_id`, so the save key already exists and that attempt's progress is not saved).

**Inputs of every cTrader workflow (meaning and values):** [.github/README.md](README.md#ctrader-workflow-inputs).

**Coverage inputs:** `broker` (choice `all`/`icmarkets`/`pepperstone`), `symbols`, `timeframes`, `force_restart`, `continuation_run_id`, `probe_only`, `deadline_minutes`. `deadline_minutes` is a permanent input: default 315, integer 1–315 (checked in Validate inputs), passed via env to `--deadline-minutes`, and forwarded on continuation.

**Backfill inputs:** `broker` (string, `^(all|[a-z0-9][a-z0-9_-]{0,31})$`; must exist in collector `brokers.yaml`, else the collector exits 1), `symbols`, `timeframes`, `force_restart` (`true` = new chain, no restore), `continuation_run_id` (digits; set by the continuation), `deadline_minutes` (integer 1–315, default 315, forwarded on continuation), `skip_hf_upload` (default `false`). All inputs go through job env and are validated in "Validate inputs". `deadline_minutes` that is too short makes a run fatal with `no progress in this run`; a run that only resolves start points is not fatal. To choose a value see collector `forex/ctrader/AGENTS.md` §12 (no-progress row) and §9.8.

**Backfill continuation and fatal:** "Check result" reads `ctrader_output.json` (missing or unparsable = fatal; `fatal` must be exactly `false`). The workflow dispatches itself (`--ref` = current ref, same inputs, `force_restart=false`, `skip_hf_upload=false`, `continuation_run_id` = chain ID) only when `needs_more` is `true`, the run is not fatal and not a preview. A fatal run exits 1 and ends the chain; failed timeframes and upload failures appear in the step summary with `::warning::`. A refused symbol or a failed timeframe is not fatal while the chain has other work; a finished chain that gave up something is fatal with `finished, but not loaded: ...`, so the job is red (collector `forex/ctrader/AGENTS.md` §9.6 and §9.8). A separate "Stop collector container" step (always) removes the `ctrader-backfill` container after a step timeout so it cannot write state later.

**Backfill preview (`skip_hf_upload=true`):** no HF secrets, no state restore/save/delete, no continuation; combining it with `continuation_run_id` is rejected. Artifact `ctrader-backfill-preview-{broker}-{run_id}` (3 days): `**/*.parquet`, `ctrader_output.json`, `symbol_exports/` from the output dir, no state. A preview state cannot rejoin a formal chain; real uploads need a new dispatch.

**Backfill chain rules:** resume an interrupted chain with a new dispatch using `continuation_run_id` = chain ID, `force_restart=false`, and `skip_hf_upload=false`, not GitHub "Re-run" (same `run_id`: the save key already exists and that attempt's progress is not saved). Do not start a duplicate active chain for the same broker; queued entries can overflow or stall and need monitoring. Deploy the collector to `main` before this workflow, only after review and separate authorization. Details, rollback and live prerequisites: collector `forex/ctrader/AGENTS.md` §9 and §13.1.

**Coverage results:** the final run of a chain opens one PR `auto/ctrader-coverage-{run_id}` with `reports/forex/ctrader/coverage_{broker}.json` (cumulative per broker; new results are merged into the existing table) through `forex-ctrader-publish.yml`. A new chain fails while an `auto/ctrader-coverage-*` PR is open. Details: collector `forex/ctrader/AGENTS.md` §7.

---

## 4. TradingView Workflows

### tv-fx-kline-collection.yml

**Trigger:** Manual only

**Concurrency:** `tv-fx-collection-{mode}`, no cancel

**Permissions:** `contents: read`, `actions: write`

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
1. Free disk space
2. Checkout workflow repo, clone collector repo
3. Pull `tv-collector:latest` image
4. Restore state from cache
5. Start container, copy config file
6. Restore state into container
7. Run Node.js collector with TV WebSocket
8. Copy results and state back to host
9. Save state to cache, clean old caches

**State Cache Key:** `tv-fx-{mode}-state-{run_id}`

### tv-symbol-check-forex.yml

**Schedule:** Saturday at UTC 07:00 (15:00 UTC+8)

**Concurrency:** `tv-symbol-check-forex`, no cancel

**Permissions:** `contents: write`, `pull-requests: write`

**Purpose:** Validates all forex symbols in config against TradingView.

**Flow:**
1. Free disk space
2. Checkout workflow repo, clone collector repo
3. Pull `tv-collector:latest` image
4. Start container, copy `config/forex.yaml`
5. Run `symbol-check` mode
6. Query TradingView for each symbol's `chart.infos`
7. Generate `reports/forex/symbols/tv.json` via `scripts/generate_symbol_summary.py`
8. Create PR with changes via `gh pr create`
9. Merge PR with admin privileges (`gh pr merge --squash --admin`)
10. Final validation step: exit 1 if any symbol `not_found` or `timeout`

**Exit Status:**
- Green: All symbols found
- Red: One or more symbols `not_found` or `timeout`

**Output Schema (`reports/forex/symbols/tv.json`):**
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

## 5. Secrets Reference

| Secret | Used By | Purpose |
|--------|---------|---------|
| `GHCR_PAT` | All | GitHub Container Registry access |
| `K_LINE_COLLECTOR_PAT` | All | Private k-line-collector repo clone |
| `HF_TOKEN_CRYPTO` | crypto-* | HuggingFace write token (crypto) |
| `HF_REPO_CRYPTO` | crypto-* | HuggingFace repo ID (crypto) |
| `HF_TOKEN_FOREX` | forex-kline-collection | HuggingFace write token (forex) |
| `HF_REPO_FOREX` | forex-kline-collection, tv-fx-kline-collection | HuggingFace repo ID (forex) |
| `SOPS_AGE_KEY` | forex-* | Age key for SOPS credential decryption |
| `TV_SESSION` | tv-* | TradingView session cookie |
| `TV_SIGNATURE` | tv-* | TradingView signature cookie |
| `TURSO_DATABASE_URL` | tv-* | Turso database URL |
| `TURSO_AUTH_TOKEN` | tv-* | Turso auth token |
| `OTS_USERNAME` | forex-*, tv-symbol-check-forex | OneTimeSecret API username |
| `OTS_API_KEY` | forex-*, tv-symbol-check-forex | OneTimeSecret API key |
| `OTS_PASSPHRASE` | forex-*, tv-symbol-check-forex | Passphrase for OTS secrets |

---

### Audit reports and repair handoff (candidate)

Both audits fail nonzero on incomplete listing/read, invalid timestamps, deadlines or output-publication failure. Fresh outputs are staged until the selected invocation succeeds; never use stale or partial reports after failure. A successfully established empty read/listing is distinct from an error and known gaps remain reportable. Rerun failed audits in a fresh output directory. Audit coverage is limited to observed ranges, not proof of upstream completeness.

The cTrader audit container gets `reports/forex/ctrader` read-only at `/app/reports`: the symbol export `{broker}.json` (schema v2, `--schedule-json`) for the trading hours, and `no_bars/` for the confirmed ranges. A missing or invalid export makes the audit fail.

File formats, chain rules, stop reasons and recovery of cTrader audit and repair: collector `forex/ctrader/AGENTS.md` §8, §12 and §13.

Crypto calls reusable repair only after successful audit, report push and verification that committed bytes match fresh output. Automatic audit and reusable repair require a valid, nonempty `HF_REPO_CRYPTO` dataset secret; the audit explicitly forwards it to repair, and both validate it before checkout. A missing or invalid automatic destination fails rather than falling back to the checked-in dataset. The called workflow also requires the full report commit SHA before checkout and cannot fall back. Manual `workflow_dispatch` retains its existing destination behavior and may omit the SHA and use its checked-out report, without current-run freshness assurance. This describes the candidate workflow, not a live GitHub verification.

Every cTrader audit run covers one broker; the schedule and `all` start one run per broker that has a symbol export. The run audits the symbols on HF in name order, writes one report per symbol (`reports/forex/ctrader/audit/{broker}/{SYMBOL}.json`), publishes them, and dispatches itself with `resume_after` while symbols are left. A symbol that cannot be audited makes the job red but does not stop the others. The last run dispatches repair with the commit SHA of the published reports when a symbol has gaps to repair; ranges confirmed as no bars (`reports/forex/ctrader/no_bars/{broker}/{SYMBOL}.json`) do not count. `retry_no_bars` (`all`, or symbols such as `EURUSD,GBPUSD`; forwarded to repair) queries those ranges again. Repair checks out the audit reports at that SHA on every link, and the repair reports, the no-bar records and the collector at their current tip. After every link it publishes the finished symbols, and a failed publication is repeated by the next link. Recovery: audit with `resume_after` = `next_cursor` of the job summary; repair with the same `report_sha` plus `state_run_id` and `state_attempt` of the stopped run. Do not use GitHub Re-run.

Report SHAs pin report bytes, not HF state. These are candidate behaviors backed by offline fixtures, not evidence of deployed or live behavior. Separate authorization is required for dispatch and writes; follow the pause/drain and rollback steps below.

## 6. Concurrency Groups

| Group | Placement and members |
|-------|-----------------------|
| `hf-write-kline-crypto` | Workflow-level crypto backfill; job-level crypto daily `collect` and crypto repair `repair` |
| `crypto-daily`, `crypto-repair`, `crypto-audit` | Outer workflow groups for their respective workflows |
| `hf-write-kline-forex-ctrader` (group 1, Hugging Face) | Job-level cTrader backfill `backfill` (also previews), daily `daily`, audit `audit` (read only, for the shared rate limit) and repair `repair` |
| `repo-write-forex-ctrader` (group 2, pull request and merge) | The job of `forex-ctrader-publish.yml`, called by cTrader audit, repair, coverage and symbol update. It starts from the branch tip and ends after the merge |
| `forex-ctrader-backfill-{broker}`, `forex-ctrader-daily-{broker}`, `forex-ctrader-audit-{broker}`, `forex-ctrader-repair-{broker}` (one repair chain per broker, operator rule) | Outer workflow groups for their respective cTrader workflows |

All groups above use `cancel-in-progress: false` and `queue: max`. Crypto audit retains its outer group only; its reusable repair caller does not hold the shared group, but the called repair job does. The cTrader audit joins group 1 and dispatches repair as a separate run, so it never waits for it. cTrader coverage and symbol export call only cTrader and join group 2 for their pull request. A waiting job runs after the current job ends, so cTrader Daily can wait up to about 5 hours behind a repair link. Crypto, MT5, MT5 PoC and TV are in neither cTrader group. Crypto backfill's ten batch jobs remain parallel inside one grouped workflow. Outer and shared groups are intentionally distinct, preventing a parent from waiting on its own shared-group child.

`queue: max` permits at most 100 pending entries per group; overflow cancels arrivals. Ordering is based on when entries begin waiting, not dispatch time; there is no eight-hour, eventual-execution, or cross-repository guarantee. Monitor overflow and stalled chains. For a cTrader backfill continuation, retain the original chain ID and dispatch a new run with `continuation_run_id` set to it, `force_restart=false`, and `skip_hf_upload=false`, not GitHub “Re-run”; do not start duplicate active chains. For crypto, use the reported remaining symbols. Queueing limits contention; it is not an atomic HF write guard and does not protect against local or legacy writers.

MT5 and TV retain their separate groups. See the [controlled cutover and rollback runbook](../README.md#controlled-hf-writer-cutover-and-rollback).

---

## 7. Troubleshooting

### Common Issues

| Symptom | Cause | Solution |
|---------|-------|----------|
| Crypto daily completes with 0 candles | No new data since last run | Normal if run twice same day |
| Backfill batch times out | Too many symbols | Re-run with remaining symbols from warning |
| MT5 login hangs | Broker credentials expired | Update `credentials.enc.yaml` in private repo |
| TV symbol check fails with timeout | TradingView rate limit | Increase delay in collector config |
| Cache restore fails | Cache key mismatch or missing state | Inspect the exact key and workflow. `force_restart` is for intentionally new Backfill/Coverage chains only, not Daily recovery. |
| HF upload fails | Auth, rate limit, conflict or uncertain outcome | Inspect safe status and unfinished work; never assume success or blindly overwrite |
| Cloudflare tunnel not detected | cloudflared startup failure | Check `/tmp/cloudflared.log` |
| OTS secret creation fails | OTS credentials invalid | Check `OTS_USERNAME` and `OTS_API_KEY` |

### Logs

**Container logs** are captured at the end of each workflow:
```yaml
- name: Container logs
  if: always()
  run: docker logs <container> 2>&1 | tail -100
```

**Artifacts** (forex-poc only):
- Screenshots: `/tmp/final-screenshots/`
- Logs: `container-stdout.log`, `container-stderr.log`, `cloudflared.log`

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

**Forex interactive debugging:**
```
workflow_dispatch (forex-poc):
  keep_alive_minutes: 45
  broker: pepperstone
```
Then access noVNC via OneTimeSecret link in workflow logs.

---

## 8. Adding New Workflows

### New Market Checklist

Before adding a writer, inventory its HF dataset, all token aliases, source mounts and existing writer/queue groups; coordinate the protected publication contract. A group alone does not make writes atomic.

1. Create `{market}-daily.yml` for daily collection
2. Create `{market}-backfill.yml` for historical backfill
3. Create `{market}-audit.yml` for integrity checks
4. Add output directory to `reports/{market}/`
5. Update root README.md with new workflows
6. Add secrets to repository settings (`HF_TOKEN_{MARKET}`, `HF_REPO_{MARKET}`)

### Workflow Template

```yaml
name: {Market} Daily Collection

on:
  schedule:
    - cron: '0 2 * * *'  # Daily at UTC 02:00
  workflow_dispatch:

concurrency:
  group: {market}-daily
  cancel-in-progress: false
  queue: max

# Template only: choose groups/placement from the approved writer inventory.
jobs:
  collect:
    runs-on: ubuntu-latest
    permissions:
      actions: write  # Required for cache deletion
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

## 9. Budget and Limits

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
2. Do not sweep recovery caches. cTrader Daily keeps no cache generations; Crypto Daily removes only its exact verified predecessor after a confirmed save. See [Daily recovery and publishing](#daily-recovery-and-publishing).
3. Use continuation runs for long backfills
4. Crypto backfill batches run in parallel; retry remaining symbols carefully on contention or deferral
5. Free disk space at start of heavy workflows
