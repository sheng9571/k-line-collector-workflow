"""Workflow-side selection and save proof for encrypted cTrader Daily state."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path

from .crypto_daily_cache import Actions, HandoffError, positive, stamp, step_ok


class DailyActions(Actions):
    def lineage_runs(self, workflow_id, branch, anchor_created):
        # GitHub caps filtered run searches at 1,000. Search from the anchor,
        # never pretend a capped or incomplete history proves first use.
        return self.complete(f'workflows/{workflow_id}/runs', 'workflow_runs',
                             branch=branch, created='>=' + anchor_created)

PREPARED = 'Verify prepared generation'
SETTLED = 'Verify settled generation'


def namespace(repo, ref, lineage):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', lineage):
        raise HandoffError('invalid cTrader Daily lineage')
    return 'ctrader-daily-v1-' + hashlib.sha256(f'{repo}\n{ref}\n{lineage}'.encode()).hexdigest()[:32]


def generation(scope, rid, attempt, phase):
    if phase not in ('prepared', 'settled'):
        raise HandoffError('invalid cTrader Daily phase')
    return f'{scope}-{positive(rid)}-{positive(attempt)}-{phase}'


def choose(api, ref, run_id, attempt, anchor, scope):
    current = api.api(f'runs/{run_id}')
    initial = api.api(f'runs/{anchor}') if anchor != run_id else current
    branch = ref.removeprefix('refs/heads/')
    wid = positive(current['workflow_id'])
    if (branch == ref or current['id'] != run_id or current['run_attempt'] != attempt
            or initial['id'] != anchor or any(r['head_branch'] != branch or r['workflow_id'] != wid for r in (current, initial))):
        raise HandoffError('invalid workflow or initialization anchor')
    lower = positive(initial['run_number'])
    if positive(current['run_number']) <= lower:
        raise HandoffError('current run does not follow the configured pre-onboarding anchor')
    created = initial['created_at']
    stamp(created)
    runs = api.lineage_runs(wid, branch, created)
    if not {run_id, anchor}.issubset(r['id'] for r in runs):
        raise HandoffError('lineage history incomplete')
    if any(r['workflow_id'] != wid or r['head_branch'] != branch for r in runs):
        raise HandoffError('unexpected workflow history')
    # Detect removed history instead of silently falling back to an older
    # generation; cTrader Daily is deliberately default-branch only.
    current_number = positive(current['run_number'])
    numbers = [positive(r['run_number']) for r in runs if positive(r['run_number']) > lower]
    latest_number = max(numbers, default=current_number)
    if len(numbers) != latest_number - lower or sorted(numbers) != list(range(lower + 1, latest_number + 1)):
        raise HandoffError('cTrader Daily lineage history has a gap')
    candidates = sorted(runs, key=lambda r: stamp(r['updated_at']), reverse=True)
    latest = None
    examined = 0
    for candidate in candidates:
        if positive(candidate['run_number']) <= lower:
            continue
        if latest and stamp(candidate['updated_at']) < latest[0]:
            break
        rid = positive(candidate['id'])
        attempts = positive(candidate['run_attempt'])
        if rid == run_id and attempts != attempt:
            raise HandoffError('current attempt changed during lookup')
        for number in range(attempts, 0, -1):
            if (rid, number) == (run_id, attempt):
                continue
            examined += 1
            if examined > 100:
                raise HandoffError('preceding attempt search exceeded budget')
            jobs = api.complete(f'runs/{rid}/attempts/{number}/jobs', 'jobs')
            matching = [j for j in jobs if j['name'] == 'daily']
            if len(matching) > 1 or (not matching and (number < attempts or candidate.get('status') != 'queued')):
                raise HandoffError('ambiguous workflow job')
            for job in matching:
                if job['status'] == 'queued' or job['conclusion'] == 'skipped':
                    continue
                if job['status'] != 'completed':
                    raise HandoffError('another Daily job is not settled')
                if job['conclusion'] == 'cancelled' and job.get('started_at') is None and job['steps'] == []:
                    continue
                end = stamp(job['completed_at'])
                if end > stamp(candidate['updated_at']) or latest and latest[0] == end:
                    raise HandoffError('ambiguous prior Daily attempt order')
                if latest is None or end > latest[0]:
                    latest = end, rid, number, job
    if latest is None:
        if (positive(current['run_number']), attempt) != (lower + 1, 1):
            raise HandoffError('exact prior generation not established')
        return None
    _, rid, number, job = latest
    phase = 'settled' if step_ok(job, SETTLED) else 'prepared'
    key = generation(scope, rid, number, phase)
    if api.exact_cache(ref, key) is None:
        raise HandoffError('prior exact encrypted cache missing; reviewed recovery required')
    return rid, number, phase, key


def selector(api, args):
    env = os.environ
    repo, ref = env['GITHUB_REPOSITORY'], env['GITHUB_REF']
    rid, attempt = int(env['GITHUB_RUN_ID']), int(env['GITHUB_RUN_ATTEMPT'])
    if ref != 'refs/heads/' + env['DEFAULT_BRANCH']:
        raise HandoffError('cTrader Daily only runs on the default branch')
    raw = env['CTRADER_DAILY_MANIFEST']
    if len(raw.encode()) > 16 * 1024:
        raise HandoffError('invalid protected manifest size')
    manifest = json.loads(raw)
    broker, symbol, timeframe = (manifest[k] for k in ('broker', 'symbol', 'timeframe'))
    if (broker not in ('icmarkets', 'pepperstone') or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', symbol)
            or not re.fullmatch(r'(M[1-9][0-9]*|H[1-9][0-9]*|D1|W1|MN1)', timeframe)):
        raise HandoffError('invalid protected selection')
    if env['GITHUB_EVENT_NAME'] == 'workflow_dispatch' and (broker, symbol, timeframe) != (
            env.get('INPUT_BROKER'), env.get('INPUT_SYMBOL'), env.get('INPUT_TIMEFRAME')):
        raise HandoffError('manual selection does not match the opted-in identity')
    scope = namespace(repo, ref, manifest['lineage'])
    keys = {phase: generation(scope, rid, attempt, phase) for phase in ('prepared', 'settled')}
    if any(api.exact_cache(ref, key) is not None for key in keys.values()):
        raise HandoffError('current attempt cache key already exists')
    prior = choose(api, ref, rid, attempt, int(env['CTRADER_DAILY_ANCHOR_RUN_ID']), scope)
    if prior is None and manifest.get('initialize') is not True:
        raise HandoffError('protected initialization was not approved')
    if prior is None and api.complete('caches', 'actions_caches', ref=ref, key=scope + '-'):
        raise HandoffError('generation already exists for this lineage')
    args.manifest.write_text(raw, encoding='utf-8')
    result = dict(scope=scope, broker=broker, symbol=symbol, timeframe=timeframe, **keys)
    if prior:
        result.update(zip(('prior_run', 'prior_attempt', 'prior_phase', 'prior_key'), prior))
    else:
        result.update(prior_run='', prior_attempt='', prior_phase='', prior_key='')
    with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
        for name, value in result.items():
            stream.write(f'{name}={value}\n')


def verify_bytes(path, expected=None):
    def read(file):
        if not file.is_file() or file.is_symlink():
            raise HandoffError('attempt generation is not a regular file')
        with file.open('rb') as stream:
            data = stream.read(64 * 1024 * 1024 + 65537)
        if not 0 < len(data) <= 64 * 1024 * 1024 + 65536:
            raise HandoffError('invalid generation size')
        return data
    data = read(path)
    if expected is not None and data != read(expected):
        raise HandoffError('restored prepared ciphertext differs from frozen intent')
    return hashlib.sha256(data).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=('select', 'verify'))
    p.add_argument('--manifest', type=Path)
    p.add_argument('--file', type=Path)
    p.add_argument('--expected', type=Path)
    p.add_argument('--key')
    args = p.parse_args()
    try:
        api = DailyActions(os.environ['GITHUB_REPOSITORY'])
        if args.command == 'select':
            selector(api, args)
        else:
            ref = os.environ['GITHUB_REF']
            if api.exact_cache(ref, args.key) is None or (args.key.endswith('-prepared') and args.expected is None):
                raise HandoffError('attempt generation not verified')
            verf = verify_bytes(args.file, args.expected)
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
                stream.write('digest=' + verf + '\n')
    except HandoffError as exc:
        print(f'cTrader Daily cache blocked: {exc}')
        return 1
    except Exception:
        print('cTrader Daily cache blocked: unavailable or invalid evidence')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
