"""Fail-closed, exact-attempt cache handoff for the serialized Crypto Daily job."""
import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

PREFIX = 'crypto-last-ts-'
COPY_STEP = 'Stage last_ts cache'
VERIFY_STEP = 'Verify last_ts cache'
LEGACY_COPY = 'Copy output to cache dir for next run'
LEGACY_SAVE = 'Save last_ts cache'
MAX_CACHE_BYTES = 1024 * 1024


class HandoffError(ValueError):
    pass


def positive(value):
    if type(value) is not int or value < 1:
        raise HandoffError('invalid run, attempt or cache ID')
    return value


def cache_key(run, attempt):
    return f'{PREFIX}{positive(run)}-{positive(attempt)}'


def stamp(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')


class Actions:
    def __init__(self, repo):
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo, flags=re.ASCII):
            raise HandoffError('invalid repository identity')
        self.base = f'repos/{repo}/actions/'

    def api(self, endpoint, method='GET'):
        result = subprocess.run(['gh', 'api', '-X', method, self.base + endpoint],
                                capture_output=True, timeout=30, check=False)
        if result.returncode:
            raise HandoffError('Actions API request failed')
        return json.loads(result.stdout) if method == 'GET' else None

    def complete(self, endpoint, name, **filters):
        rows = []
        total = None
        seen = set()
        for page in range(1, 11):
            query = urlencode(dict(filters, per_page=100, page=page))
            data = self.api(endpoint + '?' + query)
            batch = data[name]
            if total is None:
                total = data['total_count']
            if (type(total) is not int or not 0 <= total <= 1000 or
                    total != data['total_count'] or not isinstance(batch, list)):
                raise HandoffError('incomplete Actions listing')
            for row in batch:
                row_id = positive(row['id'])
                if row_id in seen:
                    raise HandoffError('duplicate Actions listing entry')
                seen.add(row_id)
            rows.extend(batch)
            if len(rows) == total:
                return rows
            if not batch or len(rows) > total:
                break
        raise HandoffError('incomplete Actions listing')

    def exact_cache(self, ref, key):
        rows = self.complete('caches', 'actions_caches', ref=ref, key=key)
        exact = [r for r in rows if r['ref'] == ref and r['key'] == key]
        if len(exact) > 1:
            raise HandoffError('ambiguous cache identity')
        if exact:
            positive(exact[0]['size_in_bytes'])
        return exact[0] if exact else None


def step_ok(job, name):
    steps = [s for s in job['steps'] if s['name'] == name]
    return len(steps) == 1 and steps[0]['conclusion'] == 'success'


def verified_job_key(job, rid, attempt):
    if step_ok(job, VERIFY_STEP):
        return cache_key(rid, attempt)
    if (attempt == 1 and job['conclusion'] == 'success'
            and step_ok(job, LEGACY_COPY) and step_ok(job, LEGACY_SAVE)
            and not any(s['name'] in (COPY_STEP, VERIFY_STEP) for s in job['steps'])):
        return f'{PREFIX}{rid}'
    return None


def previous_cache(api, ref, run_id, run_attempt, *, recovery='', publication=None):
    """Select the cursor and, independently, the latest publication checkpoint."""
    run = api.api(f'runs/{run_id}')
    branch = ref.removeprefix('refs/heads/')
    if branch == ref or run['head_branch'] != branch or run['id'] != run_id:
        raise HandoffError('unknown workflow ref')
    workflow_id = positive(run['workflow_id'])
    runs = api.complete(f'workflows/{workflow_id}/runs', 'workflow_runs', branch=branch)
    if not any(r['id'] == run_id for r in runs):
        raise HandoffError('current run absent from history')
    candidates = sorted(runs, key=lambda r: stamp(r['updated_at']), reverse=True)
    latest = None
    examined = 0
    for prior in candidates:
        rid = positive(prior['id'])
        if prior['workflow_id'] != workflow_id or prior['head_branch'] != branch:
            raise HandoffError('wrong workflow run in history')
        # A run's updated_at bounds the completed job timestamps for its attempts.
        if latest and stamp(prior['updated_at']) < latest[0]:
            break
        attempts = positive(prior['run_attempt'])
        if rid == run_id and attempts != run_attempt:
            raise HandoffError('current attempt changed during lookup')
        for attempt in range(attempts, 0, -1):
            if (rid, attempt) == (run_id, run_attempt):
                continue
            examined += 1
            if examined > 100:
                raise HandoffError('cannot establish preceding attempt within history budget')
            jobs = api.complete(f'runs/{rid}/attempts/{attempt}/jobs', 'jobs')
            collect_jobs = [job for job in jobs if job['name'] == 'collect']
            queued_attempt = attempt == attempts and prior.get('status') == 'queued'
            if not collect_jobs and queued_attempt:
                continue  # this attempt has not started; older attempts still require evidence
            if len(collect_jobs) != 1:
                raise HandoffError('missing or ambiguous Crypto Daily collect job evidence')
            for job in collect_jobs:
                if job['status'] == 'queued' and queued_attempt:
                    continue
                if job['status'] != 'completed':
                    raise HandoffError('another collector attempt is not settled')
                if job['conclusion'] == 'skipped' or (
                        job['conclusion'] == 'cancelled' and job.get('started_at') is None and job['steps'] == []):
                    continue
                # A recovery/preflight failure may run the job but never call HF.
                collect = [step for step in job['steps'] if step['name'] == 'Run daily collection']
                if len(collect) == 1 and collect[0]['conclusion'] == 'skipped':
                    continue
                ended = stamp(job['completed_at'])
                if ended > stamp(prior['updated_at']):
                    raise HandoffError('inconsistent run and job timestamps')
                if latest and ended == latest[0]:
                    raise HandoffError('ambiguous preceding attempt order')
                if not latest or ended > latest[0]:
                    latest = (ended, rid, attempt, job)
    if latest is not None:
        _, rid, _, _ = latest
        # An internally complete paginated reply can still omit deleted runs.
        # Workflow run numbers are monotonic; require continuity between the
        # chosen predecessor and the current run (including old-run reruns).
        current_number = positive(run['run_number'])
        previous_number = positive(next(r['run_number'] for r in runs if r['id'] == rid))
        numbers = [positive(r['run_number']) for r in runs]
        lower, upper = min(previous_number, current_number), max(numbers)
        seen = [n for n in numbers if lower <= n <= upper]
        if len(seen) != upper - lower + 1 or sorted(seen) != list(range(lower, upper + 1)):
            raise HandoffError('Crypto Daily run history has a gap; operator recovery required')
    if publication is not None and latest is not None:
        _, latest_run, latest_attempt, latest_job = latest
        step_names = {step['name'] for step in latest_job['steps']}
        legacy = (latest_attempt == 1 and LEGACY_COPY in step_names and LEGACY_SAVE in step_names
                  and COPY_STEP not in step_names and VERIFY_STEP not in step_names)
        publication.append(f'{PREFIX}{latest_run}' if legacy else cache_key(latest_run, latest_attempt))
    if recovery:
        if latest is None:
            raise HandoffError('no proven publication predecessor for manual recovery')
        # Manual recovery can deliberately select an older proven cursor; it
        # cannot select an arbitrary prefix, wrong ref, or unverified attempt.
        match = re.fullmatch(r'crypto-last-ts-([1-9][0-9]*)(?:-([1-9][0-9]*))?', recovery)
        if not match:
            raise HandoffError('invalid recovery cache key')
        rid, attempt = int(match[1]), int(match[2] or '1')
        prior = next((r for r in runs if r['id'] == rid), None)
        if (prior is None or prior['workflow_id'] != workflow_id or prior['head_branch'] != branch
                or attempt > positive(prior['run_attempt']) or (rid, attempt) == (run_id, run_attempt)):
            raise HandoffError('recovery key is not a prior attempt of this workflow')
        jobs = api.complete(f'runs/{rid}/attempts/{attempt}/jobs', 'jobs')
        verified = [j for j in jobs if j['name'] == 'collect' and j['status'] == 'completed'
                    and verified_job_key(j, rid, attempt) == recovery]
        if len(verified) != 1:
            raise HandoffError('recovery key has no verified prior attempt')
        key = recovery
    elif latest is None:
        # Deleted/expired run history must not turn a later run into a bootstrap.
        if positive(run['run_number']) != 1:
            raise HandoffError('no proven predecessor; operator recovery required')
        return ''
    else:
        _, rid, attempt, job = latest
        key = verified_job_key(job, rid, attempt)
        if not key:
            raise HandoffError('preceding attempt did not verify its cache; operator recovery required')
    if api.exact_cache(ref, key) is None:
        raise HandoffError('preceding exact cache missing; operator recovery required')
    return key


def cache_bytes(path, *, generated):
    if path.is_symlink():
        raise HandoffError('unsafe cache file')
    with path.open('rb') as stream:
        raw = stream.read(MAX_CACHE_BYTES + 1)
    if len(raw) > MAX_CACHE_BYTES:
        raise HandoffError('cache file too large')

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise HandoffError('duplicate cache field')
        return obj

    payload = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(payload, dict) or set(payload) - {'generated_at', 'last_timestamps'}
            or 'last_timestamps' not in payload or (generated and 'generated_at' not in payload)):
        raise HandoffError('invalid cache schema')
    if 'generated_at' in payload:
        stamp(payload['generated_at'])
    entries = payload['last_timestamps']
    if (not isinstance(entries, dict) or any(
            not re.fullmatch(r'[A-Za-z0-9_-]+', symbol) or not isinstance(tfs, dict)
            or any(not re.fullmatch(r'[A-Za-z0-9]+', tf) or type(ts) is not int or ts < 0
                   for tf, ts in tfs.items()) for symbol, tfs in entries.items())):
        raise HandoffError('invalid timestamp cache entries')
    return raw, entries


def stage(source, destination, *, prior):
    raw, entries = cache_bytes(source, generated=True)
    if prior:
        _, old = cache_bytes(destination, generated=False)
        if any(entries.get(symbol, {}).get(tf, -1) < value
               for symbol, tfs in old.items() for tf, value in tfs.items()):
            raise HandoffError('collector output lost a confirmed cursor')
    elif destination.exists():
        raise HandoffError('unexpected input cache on first execution')
    fd, name = tempfile.mkstemp(dir=destination.parent, prefix='.last-ts-')
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(raw)
            os.fchmod(output.fileno(), 0o644)
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)


def report_remaining(path, collector_ok):
    if not path.is_symlink() and path.is_file():
        try:
            with path.open('rb') as stream:
                content = stream.read(4097)
        except OSError:
            content = b''
        if len(content) <= 4096 and re.fullmatch(rb'[A-Z0-9]+(?:,[A-Z0-9]+)*\n?', content):
            print('Remaining symbols:', content.decode('ascii').strip())
            return
    if not collector_ok or path.exists():
        print('Remaining symbols unknown: consider all configured symbols unfinished; retain and recover the exact cache before retrying.')


def publication_state(path):
    if path.is_symlink() or not path.is_file():
        raise HandoffError('publication checkpoint missing')
    with path.open('rb') as stream:
        raw = stream.read(513)
    value = json.loads(raw) if len(raw) <= 512 else None
    if (not isinstance(value, dict) or set(value) != {'unknown', 'cooldown_until'}
            or type(value['unknown']) is not bool or type(value['cooldown_until']) is not int
            or value['cooldown_until'] < 0):
        raise HandoffError('publication checkpoint invalid')
    return value


def allow_publication(state, checkpoint_key, acknowledgement, now):
    if state['cooldown_until'] > now:
        raise HandoffError('previous HF cooldown has not elapsed')
    if state['unknown'] and acknowledgement != checkpoint_key:
        raise HandoffError('previous HF write requires reviewed reconciliation')


def validate_legacy_publication(previous, prior, acknowledgement, event, recovery, cooldown_until, now):
    """Legacy failures have no receipt or saved cooldown; require reviewed facts."""
    if previous == prior and not recovery:
        return  # Selector accepts this automatic path only for a successful legacy run.
    if event != 'workflow_dispatch' or acknowledgement != previous + '-1':
        raise HandoffError('legacy publication requires reviewed reconciliation')
    if not isinstance(cooldown_until, str) or not re.fullmatch(r'[0-9]{1,12}', cooldown_until):
        raise HandoffError('legacy recovery requires a reviewed cooldown expiry')
    if int(cooldown_until) > now:
        raise HandoffError('previous HF cooldown has not elapsed')


def verify(api, ref, key):
    if api.exact_cache(ref, key) is None:
        raise HandoffError('current attempt cache was not saved')


def cleanup(api, ref, key, previous):
    # Limit deletion to the exact, validated predecessor; never sweep by prefix.
    verify(api, ref, key)
    if not previous:
        return
    if previous == key or not re.fullmatch(r'crypto-last-ts-[1-9]\d*(?:-[1-9]\d*)?', previous, flags=re.ASCII):
        raise HandoffError('invalid predecessor cache for cleanup')
    old = api.exact_cache(ref, previous)
    if old:
        api.api(f'caches/{positive(old["id"])}', method='DELETE')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('select', 'restore-check', 'stage', 'verify', 'cleanup', 'remaining'))
    command = parser.parse_args().command
    try:
        cache = Path('/tmp/cache/last_ts.json')
        prior = os.environ.get('PREVIOUS_KEY', '')
        if command == 'remaining':
            report_remaining(Path('/tmp/output/remaining_symbols.txt'), os.environ.get('COLLECT_OUTCOME') == 'success')
        elif command == 'restore-check':
            if prior:
                if os.environ.get('CACHE_HIT') != 'true':
                    raise HandoffError('exact cache restore was not confirmed')
                cache_bytes(cache, generated=False)
                previous = os.environ.get('PREVIOUS_PUBLICATION_KEY', '')
                acknowledge = os.environ.get('RECONCILED_ATTEMPT_KEY', '')
                legacy_previous = bool(re.fullmatch(r'crypto-last-ts-[1-9][0-9]*', previous))
                if legacy_previous:
                    validate_legacy_publication(previous, prior, acknowledge,
                                                os.environ.get('GITHUB_EVENT_NAME'),
                                                os.environ.get('RECOVERY_CACHE_KEY'),
                                                os.environ.get('LEGACY_COOLDOWN_UNTIL', ''), time.time())
                elif previous == prior:
                    allow_publication(publication_state(cache.parent / 'publication.json'), previous, acknowledge, time.time())
                else:
                    if (not os.environ.get('RECOVERY_CACHE_KEY') or not previous
                            or os.environ.get('PUBLICATION_CACHE_HIT') != 'true'
                            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'):
                        raise HandoffError('restore must include the latest publication checkpoint')
                    allow_publication(publication_state(Path('/tmp/crypto-publication/publication.json')),
                                      previous, acknowledge, time.time())
            elif cache.exists():
                raise HandoffError('unexpected first-run cache')
        elif command == 'stage':
            state = publication_state(Path('/tmp/output/publication.json'))
            stage(Path('/tmp/output/last_ts.json'), cache, prior=bool(prior))
            (cache.parent / 'publication.json').write_text(json.dumps(state), encoding='utf-8')
        else:
            api = Actions(os.environ['GITHUB_REPOSITORY'])
            ref = os.environ['GITHUB_REF']
            run, attempt = (int(os.environ[k]) for k in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT'))
            key = cache_key(run, attempt)
            if command == 'select':
                if api.exact_cache(ref, key) is not None:
                    raise HandoffError('current attempt cache key already exists')
                recovery = os.environ.get('RECOVERY_CACHE_KEY', '')
                if recovery and os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
                    raise HandoffError('cache recovery requires explicit manual dispatch')
                acknowledge = os.environ.get('RECONCILED_ATTEMPT_KEY', '')
                if acknowledge and os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
                    raise HandoffError('publication reconciliation requires explicit manual dispatch')
                publication = []
                old = previous_cache(api, ref, run, attempt, recovery=recovery, publication=publication)
                latest = publication[0] if publication else ''
                # An explicit reviewed recovery key may select an earlier
                # cursor. It cannot waive the latest attempt's cooldown; the
                # checkpoint is restored and checked independently.
                with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
                    legacy = bool(re.fullmatch(r'crypto-last-ts-[1-9][0-9]*', latest))
                    stream.write(f'previous={old}\ncurrent={key}\npublication={latest}\nlegacy_publication={str(legacy).lower()}\n')
            elif command == 'verify':
                verify(api, ref, key)
            else:
                cleanup(api, ref, key, prior)
    except HandoffError as exc:
        print(f'Crypto Daily cache handoff stopped: {exc}')
        return 1
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print('Crypto Daily cache handoff stopped: unavailable or invalid evidence')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
