import unittest

from scripts.crypto_daily_cache import HandoffError
from scripts.ctrader_daily_cache import PREPARED, SETTLED, choose, generation, namespace

REF = 'refs/heads/main'
SCOPE = namespace('owner/workflow', REF, 'lineage')


def run(rid, attempt=1):
    return dict(id=rid, run_number=rid-4, run_attempt=attempt, head_branch='main', workflow_id=91,
                created_at=f'2026-12-28T10:{rid:02d}:00Z', updated_at=f'2026-12-28T10:{rid:02d}:50Z')


def job(rid, steps=(), conclusion='failure'):
    return dict(id=rid, name='daily', status='completed', conclusion=conclusion,
                started_at=f'2026-12-28T10:{rid:02d}:00Z', completed_at=f'2026-12-28T10:{rid:02d}:40Z',
                steps=[dict(name=name, conclusion='success') for name in steps])


class FakeActions:
    def __init__(self):
        self.runs = [run(5), run(6), run(7)]
        self.jobs = {(6, 1): [job(6, (PREPARED, SETTLED))]}
        self.caches = {generation(SCOPE, 6, 1, 'settled')}

    def api(self, path):
        rid = int(path.rsplit('/', 1)[-1])
        return next(r for r in self.runs if r['id']==rid)

    def lineage_runs(self, workflow_id, branch, anchor_created):
        assert workflow_id == 91 and branch == 'main'
        return [r for r in self.runs if r['created_at'] >= anchor_created]

    def complete(self, path, name, **kwargs):
        _, rid, _, attempt, _ = path.split('/')
        return self.jobs[(int(rid), int(attempt))]

    def exact_cache(self, ref, key):
        assert ref == REF
        return {} if key in self.caches else None


class SelectionTests(unittest.TestCase):
    def test_first_scheduled_attempt_can_follow_explicit_pre_onboarding_anchor(self):
        api = FakeActions()
        api.runs = api.runs[:2]
        self.assertIsNone(choose(api, REF, 6, 1, 5, SCOPE))
        api.runs[1]['run_attempt'] = 2
        api.jobs[(6, 1)] = []
        with self.assertRaisesRegex(HandoffError, 'ambiguous workflow job'):
            choose(api, REF, 6, 2, 5, SCOPE)

    def test_prior_settlement_exact_or_blocked_on_eviction(self):
        api = FakeActions()
        self.assertEqual(choose(api, REF, 7, 1, 5, SCOPE), (6, 1, 'settled', generation(SCOPE, 6, 1, 'settled')))
        api.caches = {generation(SCOPE, 6, 1, 'prepared')}
        with self.assertRaisesRegex(HandoffError, 'exact encrypted cache missing'):
            choose(api, REF, 7, 1, 5, SCOPE)

    def test_failed_attempt_with_prepared_cache_reconciles_readonly(self):
        api = FakeActions()
        api.jobs[(6, 1)] = [job(6, (PREPARED,))]
        api.caches = {generation(SCOPE, 6, 1, 'prepared')}
        self.assertEqual(choose(api, REF, 7, 1, 5, SCOPE)[2], 'prepared')
        api.jobs[(6, 1)][0]['status'] = 'in_progress'
        with self.assertRaisesRegex(HandoffError, 'not settled'):
            choose(api, REF, 7, 1, 5, SCOPE)

    def test_same_run_retry_cannot_reuse_prior_attempt_key(self):
        api = FakeActions()
        api.runs[-1]['run_attempt'] = 2
        api.jobs[(7, 1)] = [job(7, (PREPARED,))]
        key = generation(SCOPE, 7, 1, 'prepared')
        api.caches.add(key)
        self.assertEqual(choose(api, REF, 7, 2, 5, SCOPE), (7, 1, 'prepared', key))
        api.runs.pop(1)
        with self.assertRaisesRegex(HandoffError, 'history has a gap'):
            choose(api, REF, 7, 2, 5, SCOPE)

    def test_old_run_retry_rejects_gap_through_newest_visible_run(self):
        api = FakeActions()
        api.runs = [run(5), run(6), run(7, 2), run(9)]
        with self.assertRaisesRegex(HandoffError, 'history has a gap'):
            choose(api, REF, 7, 2, 5, SCOPE)

    def test_prepared_cache_readback_must_match_frozen_ciphertext(self):
        import hashlib
        import tempfile
        from pathlib import Path
        from scripts.ctrader_daily_cache import verify_bytes
        with tempfile.TemporaryDirectory() as root:
            cached, expected = (Path(root) / name for name in ('cached', 'expected'))
            cached.write_bytes(b'other attempt')
            expected.write_bytes(b'prepared')
            with self.assertRaisesRegex(HandoffError, 'differs from frozen intent'):
                verify_bytes(cached, expected)
            cached.write_bytes(b'prepared')
            self.assertEqual(verify_bytes(cached, expected), hashlib.sha256(b'prepared').hexdigest())

    def test_scope_changes_with_repo_ref_or_lineage(self):
        for other in (namespace('owner/other', REF, 'lineage'), namespace('owner/workflow', 'refs/heads/test', 'lineage'),
                      namespace('owner/workflow', REF, 'lineage2')):
            self.assertNotEqual(SCOPE, other)
