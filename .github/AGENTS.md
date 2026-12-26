# .github/workflows — Agent & Maintainer Guide

## 1. Architecture

### Repository Structure

```
k-line-collector-workflow/          # Public repo (this repo)
├── .github/
│   ├── workflows/                  # 9 GitHub Actions workflow definitions
│   │   ├── crypto-audit.yml
│   │   ├── crypto-backfill.yml
│   │   ├── crypto-daily.yml
│   │   ├── crypto-repair.yml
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
| Forex | HuggingFace (`HF_REPO_FOREX`) | Parquet shards by broker/symbol/timeframe |

---

## 2. Crypto Workflows

### crypto-daily.yml

**Schedule:** Daily at UTC 02:04 (after Binance daily close)

**Concurrency:** `crypto-daily`, cancel-in-progress

**Flow:**
1. Login to ghcr.io, clone collector repo
2. Restore `last_ts` cache (last processed timestamp per symbol/timeframe)
3. Run `crypto daily` command in Docker container
4. Fetch new candles since last timestamp via Binance WebSocket/REST
5. Upload to HuggingFace
6. Save updated `last_ts` cache
7. Delete old caches (keeps only current run's cache)

**Key Environment Variables:**
- `HF_TOKEN_CRYPTO` — HuggingFace write token
- `HF_REPO_CRYPTO` — Target dataset repository
- `LAST_TS_CACHE_PATH` — Input cache file path (`/app/cache/last_ts.json`)
- `LAST_TS_OUTPUT_PATH` — Output cache file path (`/app/output/last_ts.json`)

**Cache Key:** `crypto-last-ts-{run_id}`

**Permissions:** `actions: write` (required for cache deletion)

### crypto-backfill.yml

**Trigger:** Manual only (`workflow_dispatch`)

**Concurrency:** `crypto-backfill`, no cancel (long-running)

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

**Remaining Symbols:** If timeout occurs, remaining symbols are written to `/tmp/remaining_symbols.txt` and logged as `::warning::`. Re-run with those symbols.

### crypto-audit.yml

**Schedule:** Sunday at UTC 06:00

**Concurrency:** `crypto-audit`, cancel-in-progress

**Permissions:** `contents: write`

**Flow:**
1. Checkout workflow repo
2. Run `crypto audit` command in Docker container
3. Scan all parquet shards on HuggingFace
4. Detect missing candles (gaps)
5. Generate `reports/crypto/audit.json`
6. Commit and push reports (`[skip ci]` in commit message)
7. Auto-trigger `crypto-repair.yml` via `workflow_call`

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

**Concurrency:** `crypto-repair`, cancel-in-progress

**Inputs:**
| Input | Description | Default |
|-------|-------------|---------|
| `symbols` | Comma-separated symbols to repair | empty (all from audit.json) |
| `timeframes` | Comma-separated timeframes to repair | empty (all from audit.json) |

**Flow:**
1. Checkout workflow repo (to access `reports/crypto/audit.json`)
2. Run `crypto repair` command with gap information
3. For each gap, fetch candles from Binance REST API (`/api/v3/klines`)
4. Write repaired data to parquet
5. Upload to HuggingFace
6. Output `repair_report.json` as artifact

**Rate Limits:** Binance allows ~1200 requests/minute. Repair typically uses <500 requests.

---

## 3. Forex Workflows

### forex-kline-collection.yml

**Schedule:** Mon-Fri at UTC 21:00 (Tue-Sat 05:00 UTC+8)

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

### cTrader Workflows

All 6 cTrader workflows are live. They use the shared `k-line-collector:latest` image (no Wine, no SOPS).

| Workflow | Trigger | Concurrency | Purpose |
|----------|---------|-------------|---------|
| `forex-ctrader-symbol-update.yml` | Manual | none | Export symbol list → PR |
| `forex-ctrader-coverage.yml` | Manual | single group `forex-ctrader-coverage`, no-cancel | Find earliest data per symbol/TF → PR |
| `forex-ctrader-backfill.yml` | Manual (+ self-dispatched continuation) | per broker `forex-ctrader-backfill-{broker}`, no-cancel | Historical backfill → HF + self-trigger |
| `forex-ctrader-daily.yml` | Cron Mon-Fri 21:00 UTC + Manual | cancel-in-progress per broker | Daily incremental |
| `forex-ctrader-audit.yml` | Cron Sun 08:00 UTC + Manual | none | Gap detection → triggers repair |
| `forex-ctrader-repair.yml` | Manual + workflow_call from audit | none | Gap filling |

**Key differences from MT5 workflows:**
- Uses shared `k-line-collector:latest` image (no Wine, no dedicated image)
- No `SOPS_AGE_KEY` required — OAuth2 credentials stored in Turso
- No `keep_alive_minutes` / noVNC

**Secrets required:** `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `HF_TOKEN_FOREX`, `HF_REPO_FOREX` (coverage and backfill previews with `skip_hf_upload=true` do not pass the HF secrets)

**State cache keys:**
- `forex-ctrader-backfill-state-{broker}-{chain_id}-{run_id}` (`chain_id` = `continuation_run_id` or the first run's `run_id`; restored only on continuation without `force_restart` and not in skip mode, fallback prefix `forex-ctrader-backfill-state-{broker}-{chain_id}-`)
  Backfill saves the state cache only when a non-empty `ctrader_run_state*.json` exists and the run is not a preview, and deletes old caches only after `gh cache list` confirms this run's exact key; it deletes only keys of the same chain prefix (exact JSON key compare), never other chains or legacy keys (left to GitHub's 7-day eviction).
- `forex-ctrader-last-ts-{broker}-{run_id}`
- `forex-ctrader-coverage-state-{broker}-{chain_id}-{run_id}` (`chain_id` = `continuation_run_id` or the first run's `run_id`; restored only on continuation without `force_restart`, fallback prefix `forex-ctrader-coverage-state-{broker}-{chain_id}-`)
  Coverage saves the state cache only when a non-empty `coverage_state*.json` exists (step "Check state exists"), and deletes old state caches only after that and only when `gh cache list` confirms this run's exact key. A run that fails before Restore, or whose save fails, keeps the chain's previous cache. Resume an interrupted chain with a new dispatch using `continuation_run_id`, not GitHub "Re-run" (same `run_id`, so the save key already exists and that attempt's progress is not saved).

**Coverage inputs:** `broker` (choice `all`/`icmarkets`/`pepperstone`), `symbols`, `timeframes`, `force_restart`, `continuation_run_id`, `probe_only`, `deadline_minutes`. `deadline_minutes` is a permanent input: default 315, integer 1–315 (checked in Validate inputs), passed via env to `--deadline-minutes`, and forwarded on continuation.

**Backfill inputs:** `broker` (string, `^(all|[a-z0-9][a-z0-9_-]{0,31})$`; must exist in collector `brokers.yaml`, else the collector exits 1), `symbols`, `timeframes`, `force_restart` (`true` = new chain, no restore), `continuation_run_id` (digits; set by the continuation), `deadline_minutes` (integer 1–315, default 315, forwarded on continuation), `skip_hf_upload` (default `false`). All inputs go through job env and are validated in "Validate inputs". `deadline_minutes` that is too short makes a run fatal with `no progress in this run`; a run that only resolves start points is not fatal. To choose a value see collector `forex/ctrader/AGENTS.md` §12 (no-progress row) and §9.8.

**Backfill continuation and fatal:** "Check result" reads `ctrader_output.json` (missing or unparsable = fatal; `fatal` must be exactly `false`). The workflow dispatches itself (`--ref` = current ref, same inputs, `force_restart=false`, `skip_hf_upload=false`, `continuation_run_id` = chain ID) only when `needs_more` is `true`, the run is not fatal and not a preview. A fatal run exits 1 and ends the chain; failed timeframes and upload failures appear in the step summary with `::warning::`. A separate "Stop collector container" step (always) removes the `ctrader-backfill` container after a step timeout so it cannot write state later.

**Backfill preview (`skip_hf_upload=true`):** no HF secrets, no state restore/save/delete, no continuation; combining it with `continuation_run_id` is rejected. Artifact `ctrader-backfill-preview-{broker}-{run_id}` (3 days): `**/*.parquet`, `ctrader_output.json`, `symbol_exports/` from the output dir, no state. A preview state cannot rejoin a formal chain; real uploads need a new dispatch.

**Backfill chain rules:** resume an interrupted chain with a new dispatch using `continuation_run_id` = chain ID, not GitHub "Re-run" (same `run_id`: the save key already exists and that attempt's progress is not saved). Do not start a second chain for the same broker while one runs (the newly queued run replaces the pending continuation). Deploy the collector to `main` before this workflow. Details, rollback and live prerequisites: collector `forex/ctrader/AGENTS.md` §9 and §13.1.

**Coverage results:** the final run of a chain opens one PR `auto/ctrader-coverage-{run_id}` with `reports/forex/ctrader/coverage_{broker}.json` (cumulative per broker; new results are merged into the existing table) and enables auto-merge (squash) with `GITHUB_TOKEN`. A new chain fails while an `auto/ctrader-coverage-*` PR is open. Details: collector `forex/ctrader/AGENTS.md` §7.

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

## 6. Concurrency Groups

| Group | Workflows | Behavior |
|-------|-----------|----------|
| `crypto-daily` | crypto-daily | cancel-in-progress |
| `crypto-backfill` | crypto-backfill | no cancel (long-running) |
| `crypto-audit` | crypto-audit | cancel-in-progress |
| `crypto-repair` | crypto-repair | cancel-in-progress |
| `forex-collection-{broker}-{mode}` | forex-kline-collection | cancel daily, preserve backfill |
| `tv-fx-collection-{mode}` | tv-fx-kline-collection | no cancel |
| `tv-symbol-check-forex` | tv-symbol-check-forex | no cancel |

---

## 7. Troubleshooting

### Common Issues

| Symptom | Cause | Solution |
|---------|-------|----------|
| Crypto daily completes with 0 candles | No new data since last run | Normal if run twice same day |
| Backfill batch times out | Too many symbols | Re-run with remaining symbols from warning |
| MT5 login hangs | Broker credentials expired | Update `credentials.enc.yaml` in private repo |
| TV symbol check fails with timeout | TradingView rate limit | Increase delay in collector config |
| Cache restore fails | Cache key mismatch | Use `force_restart: true` |
| HF upload fails | Token expired | Regenerate `HF_TOKEN_*` secrets |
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
  cancel-in-progress: true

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
2. Clean old caches aggressively (each run deletes old caches)
3. Use continuation runs for long backfills
4. Run backfills in parallel batches
5. Free disk space at start of heavy workflows
