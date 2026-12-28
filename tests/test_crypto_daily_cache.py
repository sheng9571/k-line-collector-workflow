import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import crypto_daily_cache as cache

REF = 'refs/heads/main'
TIME = '2026-12-28T10:00:00Z'
LATEST = '2026-12-28T10:01:00Z'


def run(rid, attempt, updated=LATEST):
    return dict(id=rid, run_attempt=attempt, run_number=rid, head_branch='main', workflow_id=91, updated_at=updated)


def job(*steps, conclusion='failure', ended=TIME):
    return dict(name='collect', status='completed', conclusion=conclusion, completed_at=ended,
                steps=[dict(name=s, conclusion='success') for s in steps])


class FakeActions(cache.Actions):
    def __init__(self):
        self.runs = [run(7, 2)]
        self.jobs = {(7, 1): [job(cache.VERIFY_STEP)]}
        self.caches = [dict(id=21, ref=REF, key=cache.cache_key(7, 1), size_in_bytes=123)]
        self.deleted = []
        self.extra_total = 0

    def api(self, endpoint, method='GET'):
        from urllib.parse import parse_qs, urlsplit
        path = urlsplit(endpoint).path
        if method == 'DELETE':
            self.deleted.append(path)
            return None
        if path == 'runs/7':
            return self.runs[0]
        if path == 'workflows/91/runs':
            return dict(total_count=len(self.runs), workflow_runs=self.runs)
        if path == 'caches':
            key = parse_qs(urlsplit(endpoint).query)['key'][0]
            rows = [row for row in self.caches if row['key'].startswith(key)]
            if parse_qs(urlsplit(endpoint).query)['page'] != ['1']:
                rows = []
            return dict(total_count=len(rows) + self.extra_total, actions_caches=rows)
        _, rid, _, attempt, _ = path.split('/')
        rows = [dict(row, id=index) for index, row in enumerate(self.jobs[(int(rid), int(attempt))], 1)]
        return dict(total_count=len(rows), jobs=rows)


class CacheTest(unittest.TestCase):
    def test_workflow_passes_deadline_and_reserves_cache_handoff_time(self):
        workflow = (Path(__file__).parents[1] / '.github/workflows/crypto-daily.yml').read_text()
        collect = workflow.split('- name: Run daily collection\n', 1)[1].split('- name:', 1)[0]
        self.assertRegex(collect, r'(?m)^\s+crypto daily --deadline-minutes 315$')
        self.assertRegex(workflow, r'(?m)^    timeout-minutes: 350$')
        after = workflow.split('- name: Stage last_ts cache\n', 1)[1].split('- name:', 1)[0]
        self.assertIn("steps.collect.outcome == 'failure'", after)

    def test_same_run_older_attempt_not_current_save(self):
        api = FakeActions()
        self.assertEqual(cache.previous_cache(api, REF, 7, 2), 'crypto-last-ts-7-1')
        with self.assertRaisesRegex(cache.HandoffError, 'not saved'):
            cache.cleanup(api, REF, 'crypto-last-ts-7-2', 'crypto-last-ts-7-1')
        self.assertEqual(api.deleted, [])
        api.caches.extend([dict(id=22, ref=REF, key='crypto-last-ts-7-2', size_in_bytes=40),
                           dict(id=23, ref=REF, key='crypto-last-ts-other', size_in_bytes=40)])
        cache.cleanup(api, REF, 'crypto-last-ts-7-2', 'crypto-last-ts-7-1')
        self.assertEqual(api.deleted, ['caches/21'])

    def test_oldest_or_prefix_cache_cannot_mask_failed_newer_attempt(self):
        api = FakeActions()
        api.runs.append(run(6, 1, updated=LATEST))
        api.jobs[(7, 1)] = [job(cache.COPY_STEP, ended=LATEST)]
        api.jobs[(6, 1)] = [job(cache.VERIFY_STEP)]
        with self.assertRaisesRegex(cache.HandoffError, 'did not verify'):
            cache.previous_cache(api, REF, 7, 2)
        self.assertEqual(api.deleted, [])

    def test_manual_recovery_requires_exact_verified_attempt(self):
        api = FakeActions()
        api.runs.append(run(6, 1))
        api.jobs[(7, 1)] = [job(cache.COPY_STEP, ended=LATEST)]
        api.jobs[(6, 1)] = [job(cache.VERIFY_STEP)]
        api.caches.append(dict(id=20, ref=REF, key='crypto-last-ts-6-1', size_in_bytes=20))
        self.assertEqual(cache.previous_cache(api, REF, 7, 2, recovery='crypto-last-ts-6-1'), 'crypto-last-ts-6-1')
        for invalid in ('crypto-last-ts-7-1', 'crypto-last-ts-6', 'crypto-last-ts-6-2'):
            with self.subTest(key=invalid), self.assertRaises(cache.HandoffError):
                cache.previous_cache(api, REF, 7, 2, recovery=invalid)

    def test_missing_intervening_run_never_falls_back_to_verified_older_cursor(self):
        api = FakeActions()
        api.runs = [run(7, 1), run(5, 1)]
        api.jobs = {(5, 1): [job(cache.VERIFY_STEP)]}
        api.caches = [dict(id=20, ref=REF, key='crypto-last-ts-5-1', size_in_bytes=21)]
        for recovery in ('', 'crypto-last-ts-5-1'):
            publication = []
            with self.subTest(recovery=recovery), self.assertRaisesRegex(cache.HandoffError, 'run history has a gap'):
                cache.previous_cache(api, REF, 7, 1, recovery=recovery, publication=publication)
            self.assertEqual(publication, [])
        self.assertEqual(api.deleted, [])

    def test_missing_collect_job_in_completed_attempt_blocks_both_restore_paths(self):
        for jobs in ([], [dict(job(), name='other')], [job(), job()], [dict(job(), status='queued')]):
            api = FakeActions()
            api.runs = [run(7, 1), dict(run(6, 1), status='completed'), run(5, 1)]
            api.jobs = {(6, 1): jobs, (5, 1): [job(cache.VERIFY_STEP)]}
            api.caches = [dict(id=20, ref=REF, key='crypto-last-ts-5-1', size_in_bytes=21)]
            for recovery in ('', 'crypto-last-ts-5-1'):
                publication = []
                with self.subTest(jobs=jobs, recovery=recovery), self.assertRaises(cache.HandoffError):
                    cache.previous_cache(api, REF, 7, 1, recovery=recovery, publication=publication)
                self.assertEqual(publication, [])
            self.assertEqual(api.deleted, [])

    def test_positive_non_execution_evidence_keeps_older_proven_checkpoint(self):
        queued = (dict(run(6, 1), status='queued'), [])
        skipped = (dict(run(6, 1), status='completed'), [job(conclusion='skipped')])
        for prior, jobs in (queued, skipped):
            api = FakeActions()
            api.runs = [run(7, 1), prior, run(5, 1)]
            api.jobs = {(6, 1): jobs, (5, 1): [job(cache.VERIFY_STEP)]}
            api.caches = [dict(id=20, ref=REF, key='crypto-last-ts-5-1', size_in_bytes=21)]
            self.assertEqual(cache.previous_cache(api, REF, 7, 1), 'crypto-last-ts-5-1')

    def test_failed_legacy_attempt_uses_actual_legacy_publication_key(self):
        api = FakeActions()
        api.runs = [run(7, 1), run(6, 1), run(5, 1)]
        failed_legacy = job(cache.LEGACY_COPY, cache.LEGACY_SAVE, ended='2026-12-28T10:00:30Z')
        failed_legacy['steps'][0]['conclusion'] = 'failure'
        api.jobs = {(6, 1): [failed_legacy],
                    (5, 1): [job(cache.LEGACY_COPY, cache.LEGACY_SAVE,
                                 conclusion='success', ended='2026-12-28T09:59:00Z')]}
        api.caches = [dict(id=20, ref=REF, key='crypto-last-ts-5', size_in_bytes=21)]
        publication = []
        self.assertEqual(cache.previous_cache(api, REF, 7, 1, recovery='crypto-last-ts-5',
                                              publication=publication), 'crypto-last-ts-5')
        self.assertEqual(publication, ['crypto-last-ts-6'])
        self.assertNotEqual(publication, ['crypto-last-ts-6-1'])
        for event, ack, cooldown, now in (('workflow_dispatch', '', '0', 100),
                ('schedule', 'crypto-last-ts-6-1', '0', 100),
                ('workflow_dispatch', 'crypto-last-ts-5-1', '0', 100),
                ('workflow_dispatch', 'crypto-last-ts-6-1', '', 100),
                ('workflow_dispatch', 'crypto-last-ts-6-1', 'not-a-number', 100),
                ('workflow_dispatch', 'crypto-last-ts-6-1', '200', 100)):
            with self.subTest(event=event, ack=ack, cooldown=cooldown), self.assertRaises(cache.HandoffError):
                cache.validate_legacy_publication(publication[0], 'crypto-last-ts-5', ack, event,
                                                  'crypto-last-ts-5', cooldown, now)
        cache.validate_legacy_publication(publication[0], 'crypto-last-ts-5',
            'crypto-last-ts-6-1', 'workflow_dispatch', 'crypto-last-ts-5', '200', 200)
        cache.validate_legacy_publication('crypto-last-ts-5', 'crypto-last-ts-5', '', 'schedule', '', '', 0)
        self.assertEqual(api.deleted, [])

    def test_prior_collector_failure_without_cursor_cache_blocks_restore(self):
        api = FakeActions()
        previous = run(6, 1)
        previous['run_number'] = 6
        api.runs = [run(7, 1), previous, run(5, 1)]
        api.jobs = {(6, 1): [job('Run daily collection')],
                    (5, 1): [job(cache.VERIFY_STEP, ended='2026-12-28T09:59:00Z')]}
        api.caches = [dict(id=20, ref=REF, key='crypto-last-ts-5-1', size_in_bytes=21)]
        with self.assertRaises(cache.HandoffError):
            cache.previous_cache(api, REF, 7, 1)
        self.assertEqual(api.deleted, [])

    def test_two_attempts_after_unknown_with_cooldown_cannot_send_early(self):
        # Hard stop on inherited unresolved publication: only the explicit
        # reconciled_attempt_key can permit a later writer process to proceed.
        workflow = Path(__file__).parents[1] / '.github/workflows/crypto-daily.yml'
        text = workflow.read_text()
        self.assertIn('reconciled_attempt_key', text)
        collect = text.split('- name: Run daily collection\n', 1)[1].split('- name:', 1)[0]
        self.assertIn('--deadline-minutes 315', collect)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'publication.json'
            path.write_text('{"unknown":true,"cooldown_until":3700}')
            state = cache.publication_state(path)
            key = cache.cache_key(7, 1)
            for now, ack, reason in ((100, '', 'cooldown'), (3699, key, 'cooldown'),
                                     (3701, '', 'reconciliation'), (3701, 'other', 'reconciliation')):
                with self.subTest(now=now, ack=ack), self.assertRaisesRegex(cache.HandoffError, reason):
                    cache.allow_publication(state, key, ack, now)
            cache.allow_publication(state, key, key, 3701)

    def test_incomplete_listing_or_evicted_cache_blocks(self):
        api = FakeActions()
        api.extra_total = 1
        with self.assertRaises(cache.HandoffError):
            cache.previous_cache(api, REF, 7, 2)
        api.extra_total = 0
        api.caches = []
        with self.assertRaisesRegex(cache.HandoffError, 'exact cache missing'):
            cache.previous_cache(api, REF, 7, 2)

    def test_first_execution_and_single_attempt_legacy_migration(self):
        api = FakeActions()
        api.runs = [run(7, 1)]
        with self.assertRaisesRegex(cache.HandoffError, 'no proven predecessor'):
            cache.previous_cache(api, REF, 7, 1)
        api.runs[0]['run_number'] = 1
        self.assertEqual(cache.previous_cache(api, REF, 7, 1), '')
        api.runs[0]['run_number'] = 7
        api.runs.append(run(6, 1))
        api.jobs[(6, 1)] = [job(cache.LEGACY_COPY, cache.LEGACY_SAVE, conclusion='success')]
        api.caches = [dict(id=22, ref=REF, key='crypto-last-ts-6', size_in_bytes=40)]
        self.assertEqual(cache.previous_cache(api, REF, 7, 1), 'crypto-last-ts-6')

    def test_atomic_copy_validates_output_and_preserves_old_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = (Path(tmp) / p for p in ('out', 'cache'))
            original = b'{"last_timestamps":{"BTCUSDT":{"1m":2}}}'
            dest.write_bytes(original)
            for payload in (None, b'bad json', b'{"generated_at":"2026-12-28T10:00:00Z","last_timestamps":{}}'):
                if payload is not None:
                    src.write_bytes(payload)
                with self.assertRaises((OSError, ValueError)):
                    cache.stage(src, dest, prior=True)
                self.assertEqual(dest.read_bytes(), original)
            new = json.dumps(dict(generated_at=TIME, last_timestamps={'BTCUSDT': {'1m': 3}})).encode()
            src.write_bytes(new)
            with patch.object(cache.os, 'replace', side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    cache.stage(src, dest, prior=True)
            self.assertEqual(dest.read_bytes(), original)
            self.assertEqual(set(Path(tmp).iterdir()), {src, dest})
            cache.stage(src, dest, prior=True)
            self.assertEqual(dest.read_bytes(), new)

    def test_remaining_failure_falls_back_without_printing_invalid_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
            path = Path(tmp) / 'remaining'
            cache.report_remaining(path, False)
            path.write_text('BTCUSDT,ETHUSDT')
            cache.report_remaining(path, False)
            path.write_text('::error::untrusted')
            cache.report_remaining(path, False)
            self.assertIn('all configured symbols unfinished', out.getvalue())
            self.assertIn('Remaining symbols: BTCUSDT,ETHUSDT', out.getvalue())
            self.assertNotIn('untrusted', out.getvalue())


if __name__ == '__main__':
    unittest.main()
