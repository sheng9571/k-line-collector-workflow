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
│   ├── workflows/              # 15 workflow YAML files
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
│   ├── README.md               # Workflow summary and schedule
│   ├── AGENTS.md               # Detailed workflow documentation
│   └── CLAUDE.md               # Points to AGENTS.md
├── reports/
│   ├── REPORTS.md              # Root audit summary
│   ├── crypto/
│   │   └── audit.json          # Crypto gap audit results
│   └── forex/
│       ├── ctrader/            # cTrader coverage, audit, and symbol snapshots
│       │   ├── coverage_icmarkets.json
│       │   ├── coverage_pepperstone.json
│       │   ├── audit/{broker}/{SYMBOL}.json      # gaps per symbol
│       │   ├── repair/{broker}/{SYMBOL}.json     # last repair per symbol
│       │   ├── no_bars/{broker}/{SYMBOL}.json    # ranges confirmed as no bars
│       │   ├── icmarkets.json
│       │   └── pepperstone.json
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
| `crypto-daily.yml` | Cron UTC 02:04 | outer `crypto-daily` + shared crypto job | Daily incremental collection |
| `crypto-backfill.yml` | Manual | shared crypto workflow group | Historical backfill (10 parallel batches) |
| `crypto-audit.yml` | Cron Sun UTC 06:00 | outer `crypto-audit` only | Gap detection + auto-repair trigger |
| `crypto-repair.yml` | Manual / workflow_call | outer `crypto-repair` + shared crypto job | Fill gaps via Binance REST API |

**Data flow:**
```
Binance API → Docker container → Parquet files → HuggingFace upload
```

**State management:**
- `crypto-last-ts-{run_id}-{run_attempt}` stores confirmed timestamps per symbol/timeframe. Restore an exact verified key, not a prefix.
- After verifying the current attempt's save, remove only its exact predecessor. Preserve prior keys on failure or ambiguity; see [Daily recovery](.github/AGENTS.md#daily-recovery-and-publishing).

### 3.2 Forex Workflows

| Workflow | Trigger | Concurrency | Purpose |
|----------|---------|-------------|---------|
| `forex-kline-collection.yml` | Manual / continuation (cron disabled) | per broker/mode | MT5 K-line collection |
| `forex-symbol-update.yml` | Manual | none | Update symbol metadata, create PR |
| `forex-poc.yml` | Manual | none | Interactive MT5 debugging via noVNC |
| `forex-ctrader-symbol-update.yml` | Daily UTC 01:17 / Manual | `forex-ctrader-symbol-update`, no-cancel | Compare broker symbol snapshots (id, name, enabled, symbol_info), summarize each run, PR on any content change, including symbol_info; job timeout 350 min |
| `forex-ctrader-coverage.yml` | Manual | single group `forex-ctrader-coverage`, no-cancel | Find earliest data per symbol/TF → auto-merged PR |
| `forex-ctrader-backfill.yml` | Manual (+ self-dispatched continuation) | per-broker outer + shared cTrader job | Historical backfill → HF |
| `forex-ctrader-daily.yml` | Cron (icmarkets `30 22 * * 1-5`, pepperstone `30 23 * * 1-5` UTC, both after the 17:00 New York close) + manual | per-broker outer + shared cTrader job | Daily window reconcile; no timeframe input; `--schedule-json` always passed; collector step `continue-on-error` with a final gate that fails on any non-success collector outcome, a fatal summary or a failed dispatch; auto-dispatches the next link with `resume_after`; summary artifact; no git commit or PR |
| `forex-ctrader-audit.yml` | Cron Sun 08:00 UTC + Manual | workflow group `forex-ctrader-audit-{broker}`; audit job in group 1 | Gap detection per symbol for one broker (`all` starts one run per broker). Inputs `broker`, `retry_no_bars`, `resume_after`. Dispatches its next link, then repair when there are gaps to repair |
| `forex-ctrader-repair.yml` | Manual (`workflow_dispatch`); the audit dispatches it | workflow group `forex-ctrader-repair-{broker}`; repair job in group 1 | Gap-filling chain. Inputs `broker`, `report_sha` (required on every link), `state_run_id`, `state_attempt`, `retry_aged_out_range`, `retry_no_bars` (first link only). State artifact handoff; "Fix output permissions" makes the 0600 files of the container readable; finished symbols are published after every link; red when a link is fatal or leaves no readable `chain_state.json` |
| `forex-ctrader-publish.yml` | Called (`workflow_call`) by cTrader audit, repair, coverage and symbol update | job group `repo-write-forex-ctrader` | Applies an artifact (`files/`, `delete.txt`, `body.md`) to the branch tip with `scripts/apply_ctrader_reports.py`, opens the PR, waits for the merge (up to 10 min) and returns the commit SHA. The only cTrader job with `contents: write` |

**Data flow:**
```
MT5 Terminal (Wine) → Python script → Parquet files → HuggingFace upload
```

**State management (MT5):**
- `forex-daily-state-{broker}` — Daily mode state
- `forex-backfill-state-{broker}` — Backfill mode state
- `forex-backfill-state-manually` — Manual single-symbol state

**cTrader inputs:** meaning and values of every input are in [.github/README.md](.github/README.md#ctrader-workflow-inputs). Update that section when an input changes; a test compares it with the YAML.

**cTrader state management:**
- `forex-ctrader-backfill-state-{broker}-{chain_id}-{run_id}` — Backfill chain state (`chain_id` = first run ID; restored only on continuation, never in `skip_hf_upload` previews)
- cTrader Daily and audit: no cache (the cursor is a dispatch input). Repair: artifact `ctrader-repair-state-{broker}-{run_attempt}` (7 days), not a cache key.
- `forex-ctrader-coverage-state-{broker}-{chain_id}-{run_id}` — Coverage chain state (`chain_id` = first run ID; restored only on continuation)

**cTrader secrets:**
- `TURSO_DATABASE_URL` — Turso database URL (cTrader token storage)
- `TURSO_AUTH_TOKEN` — Turso auth token
- `HF_TOKEN_FOREX` — HuggingFace write token (shared with MT5)
- `HF_REPO_FOREX` — HuggingFace repo ID (shared with MT5)

**Continuation mechanism:**
Eligible cTrader backfill continuations dispatch asynchronously with the saved chain ID when `needs_more=true` and the result is not fatal; previews do not continue. Queue overflow or dispatch failure requires operator recovery with the original chain ID. cTrader Daily dispatches itself with its own `resume_after` cursor (not a Backfill continuation ID); see the [Daily recovery runbook](.github/AGENTS.md#daily-recovery-and-publishing).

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

### Audit reports and repair handoff (candidate)

Both audits fail nonzero on incomplete listing/read, invalid timestamps, deadlines or output-publication failure. Fresh outputs are staged until the selected invocation succeeds; never use stale or partial reports after failure. A successfully established empty read/listing is distinct from an error and known gaps remain reportable. Rerun failed audits in a fresh output directory. Audit coverage is limited to observed ranges, not proof of upstream completeness.

The audit container gets `reports/forex/ctrader` read-only at `/app/reports`: the symbol export `{broker}.json` (schema v2, `--schedule-json`) for the trading hours, and `no_bars/` for the confirmed ranges. A missing or invalid export makes the audit fail.

Crypto calls reusable repair only after successful audit, report push and verification that committed bytes match fresh output. Automatic audit and reusable repair require a valid, nonempty `HF_REPO_CRYPTO` dataset secret; the audit explicitly forwards it to repair, and both validate it before checkout. A missing or invalid automatic destination fails rather than falling back to the checked-in dataset. The called workflow also requires the full report commit SHA before checkout and cannot fall back. Manual `workflow_dispatch` retains its existing destination behavior and may omit the SHA and use its checked-out report, without current-run freshness assurance. This describes the candidate workflow, not a live GitHub verification.

Every cTrader audit run covers one broker; the schedule and `all` start one run per broker that has a symbol export. The run audits the symbols on HF in name order, writes one report per symbol (`reports/forex/ctrader/audit/{broker}/{SYMBOL}.json`), publishes them, and dispatches itself with `resume_after` while symbols are left. A symbol that cannot be audited makes the job red but does not stop the others. The last run dispatches repair with the commit SHA of the published reports when a symbol has gaps to repair; ranges confirmed as no bars (`reports/forex/ctrader/no_bars/{broker}/{SYMBOL}.json`) do not count. `retry_no_bars` (`all`, or symbols such as `EURUSD,GBPUSD`; forwarded to repair) queries those ranges again. Repair checks out the audit reports at that SHA on every link, and the repair reports, the no-bar records and the collector at their current tip. After every link it publishes the finished symbols, and a failed publication is repeated by the next link. Recovery: audit with `resume_after` = `next_cursor` of the job summary; repair with the same `report_sha` plus `state_run_id` and `state_attempt` of the stopped run. Do not use GitHub Re-run.

Report SHAs pin report bytes, not HF state. These are candidate behaviors backed by offline fixtures, not evidence of deployed or live behavior. Separate authorization is required for dispatch and writes; follow the pause/drain and rollback steps below.

## 6. Common Operations

| Group | Placement and members |
|-------|-----------------------|
| `hf-write-kline-crypto` | Workflow-level crypto backfill; job-level crypto daily `collect` and crypto repair `repair` |
| `crypto-daily`, `crypto-repair`, `crypto-audit` | Outer workflow groups for their respective workflows |
| `hf-write-kline-forex-ctrader` (group 1, Hugging Face) | Job-level cTrader backfill `backfill` (also previews), daily `daily`, audit `audit` (read only, for the shared rate limit) and repair `repair` |
| `repo-write-forex-ctrader` (group 2, pull request and merge) | The job of `forex-ctrader-publish.yml`, called by cTrader audit, repair, coverage and symbol update. It starts from the branch tip and ends after the merge |
| `forex-ctrader-backfill-{broker}`, `forex-ctrader-daily-{broker}`, `forex-ctrader-audit-{broker}`, `forex-ctrader-repair-{broker}` (one repair chain per broker, operator rule) | Outer workflow groups for their respective cTrader workflows |

All groups above use `cancel-in-progress: false` and `queue: max`. Crypto audit retains its outer group only; its reusable repair caller does not hold the shared group, but the called repair job does. The cTrader audit joins group 1 and dispatches repair as a separate run, so it never waits for it. cTrader coverage and symbol export call only cTrader and join group 2 for their pull request. A waiting job runs after the current job ends, so cTrader Daily can wait up to about 5 hours behind a repair link. Crypto, MT5, MT5 PoC and TV are in neither cTrader group. Crypto backfill's ten batch jobs remain parallel inside one grouped workflow. Outer and shared groups are intentionally distinct, preventing a parent from waiting on its own shared-group child.

`queue: max` permits at most 100 pending entries per group; overflow cancels arrivals. Ordering is based on when entries begin waiting, not dispatch time; there is no eight-hour, eventual-execution, or cross-repository guarantee. Monitor overflow and stalled chains. For a cTrader backfill continuation, retain the original chain ID and dispatch a new run with `continuation_run_id` set to it, `force_restart=false`, and `skip_hf_upload=false`, not GitHub “Re-run”; do not start duplicate active chains. For crypto, use the reported remaining symbols. Queueing limits contention; it is not an atomic HF write guard and does not protect against local or legacy writers.

### Controlled HF writer cutover and rollback

These are operational prerequisites for a separately approved rollout, not evidence that it has been deployed. An operator needs authority to inspect and control Actions, collector and workflow refs, caches/state, and the relevant HF dataset; obtain access through the repository and dataset owners without recording secrets. G1 review and explicit authorization are required before deployment; pausing, canceling, dispatching, HF writes, and re-enabling require their own authorization.

1. Per dataset, pause schedules and manual writers and drain running **and queued** backfill, daily, repair, both audit-to-repair paths, reusable repair jobs, and existing self-dispatched continuations. Disabling schedules alone does not remove queued work. Record run and chain IDs, filters, cache/state and HF HEAD; verify actual running workflow refs, mounted collector source and image. Coordinate local writers. For a forex restoration window also pause MT5, PoC and TV uploads, since all can move the same dataset HEAD. Wait for completion or separately authorize cancellation and verify settlement; a killed legacy request can still land, so a quiet HEAD alone is not proof. Unresolved in-flight writes block that dataset's cutover.
2. While drained, deploy reviewed collector `main` first, then the workflow changes. Verify actual source/image and GitHub acceptance of YAML. The planned companion runbook is collector `AGENTS.md` §7.8; confirm it exists and matches the deployed version, rather than assuming it is already deployed.
3. Offline fake-transport tests and a cTrader `skip_hf_upload=true` disposable no-state preview do not prove HF writes. A preview dispatch requires separate authorization and may still contact cTrader/Turso. With authorization, two previews on different outer broker keys can observe shared job exclusion; crypto mixed-level exclusion needs passive observation of independently approved runs or an approved inert non-production rehearsal. Do not dispatch an audit just to create queue pressure: audit may push reports and trigger repair. Without a valid observation, mark scheduling unverified.
4. A real HF write requires a separately authorized narrow target/action, before/after revisions, and exact timestamp-set containment checks. Record whether it committed, was a verified no-op, or collected nothing. The previous cTrader Daily used only local Parquet for its cursor; a fresh runner could skip even after a successful HF Backfill. The cTrader Daily chain has no baseline and no encrypted state; it re-reads HF presence each run (see collector `forex/ctrader/AGENTS.md`, "Daily bootstrap and recovery"). An authorized live update to an existing shard is still required. Empty collection or queue observation is not write proof.
5. After each dataset's own checks, re-enable gradually with separate authorization: daily, repair, then audit; resume saved chains explicitly. Do not implicitly enable MT5 schedules or TV uploads. For the first week inspect canceled/overflow runs, stalled continuations, conflicts/429 deferrals and waits over eight hours.

For rollback, pause and drain again. If reverting both changes, revert workflow YAML first, then collector code, while legacy writers remain off. Reconcile uncertain writes, verify data at the resulting HF HEAD, preserve cache/chain state, and use a separately reviewed restoration where needed. Never roll back HF data by blind overwrite.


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

### Symbol metadata (forex, MT5 sample)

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

This sample is the MT5 format. The cTrader snapshot is described below.

### cTrader symbol snapshot (schema v1 and v2)

Files: `reports/forex/ctrader/icmarkets.json` and `reports/forex/ctrader/pepperstone.json`, written by `forex-ctrader-symbol-update.yml` through `scripts/compare_ctrader_symbols.py`.

- Top-level key order: `generated_at`, `broker`, `account_id`, `environment`, `schema_version` (v2 only), `symbols`.
- Record key order: `symbol_id`, `symbol_name`, `enabled`, and `symbol_info` (v2 only).
- v1: no `schema_version` and no `symbol_info`. v2: `schema_version` is `2`, and every record carries `symbol_info`.
- v2 `symbol_info` is the `ProtoOASymbol` dict from the collector (camelCase, int64 as strings, unset fields omitted). Its `symbolId` must equal the record's `symbol_id` as a string, or compare raises `ValueError`.
- `symbol_info` holds the 39 fields of the pinned `ctrader-open-api==0.9.2` descriptor. It contains no `ctidTraderAccountId`; account identity is the top-level `account_id` only.
- Compare ignores `generated_at`. It writes only on a change in id, name, enabled or symbol_info, or on the v1 to v2 transition (count-only line).
- Downgrade: a v2 baseline replaced by a v1 fresh export is refused (`ValueError`, exit 1, no write). A v2 row without valid `symbol_info` is refused the same way.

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
| Cache restore fail | Key mismatch or missing state | Use the workflow-specific recovery instructions. `force_restart` applies only to a deliberate new Backfill/Coverage chain, never Daily. |
| HF upload fail | Token, rate limit, conflict or uncertain outcome | Inspect safe status and affected work; do not blindly overwrite or assume success |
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
2. Never sweep caches by prefix or age. cTrader Daily and repair keep no cache generations; Crypto Daily deletes only the verified exact predecessor after a confirmed save. For other workflows, use their own scoped cleanup rules.
3. Use continuation runs for long backfills
4. Crypto backfill batches run in parallel; conflicts or 429 deferrals may require rerunning remaining symbols one at a time
5. Free disk space at start of heavy workflows

---

## 11. References

- [.github/README.md](/.github/README.md) — Workflow summary table
- [.github/AGENTS.md](/.github/AGENTS.md) — Detailed workflow documentation
- [reports/REPORTS.md](/reports/REPORTS.md) — Latest audit results
