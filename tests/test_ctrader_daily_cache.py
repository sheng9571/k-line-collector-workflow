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


# cTrader Daily and repair workflow contract tests (plan-v17 W5). These parse the YAML
# and execute the inline decision scripts against temporary state; they do not run Actions.
import json as _json
import os as _os
import re as _re
import subprocess as _subprocess
import sys as _sys
import tempfile as _tempfile
from pathlib import Path as _Path

import yaml as _yaml

_WF_DIR = _Path(__file__).resolve().parents[1] / '.github' / 'workflows'


def _load_wf(name):
    with open(_WF_DIR / name, encoding='utf-8') as f:
        return _yaml.safe_load(f), (_WF_DIR / name).read_text(encoding='utf-8')


def _step(steps, name):
    matches = [s for s in steps if s.get('name') == name]
    assert len(matches) == 1, name
    return matches[0]


def _heredoc(run):
    match = _re.search(r"<<'PYCODE'\n(.*?)\nPYCODE", run, _re.S)
    assert match, 'no PYCODE heredoc'
    return match.group(1)


def _run_block_rc(run, env):
    """Execute a workflow run block under bash with only the given env; return its exit code."""
    base = {'PATH': _os.environ.get('PATH', '/usr/bin:/bin')}
    return _subprocess.run(['bash', '-c', run], env=dict(base, **env), capture_output=True, text=True).returncode


class DailyWorkflowGateTest(unittest.TestCase):
    def _decide_daily(self, outcome, summary, root):
        """Run the Daily Decide step with its summary path redirected into root."""
        doc, _ = _load_wf('forex-ctrader-daily.yml')
        script = _heredoc(_step(doc['jobs']['daily']['steps'], 'Decide next link')['run'])
        base = _Path(root)
        base.mkdir(parents=True, exist_ok=True)
        if summary is not None:
            (base / 'daily_summary.json').write_text(_json.dumps(summary), encoding='utf-8')
        script = script.replace('/tmp/ctrader-daily/out/daily_summary.json', str(base / 'daily_summary.json'))
        gh_out = base / 'github_output'
        env = {'GITHUB_OUTPUT': str(gh_out), 'DAILY_OUTCOME': outcome, 'BROKER': 'icmarkets'}
        _subprocess.run([_sys.executable, '-I', '-'], input=script, text=True, env=env, check=True)
        return dict(line.split('=', 1) for line in gh_out.read_text(encoding='utf-8').splitlines())

    def test_daily_workflow_gate_and_group(self):
        doc, text = _load_wf('forex-ctrader-daily.yml')
        triggers = doc[True]  # PyYAML parses the 'on' key as True
        self.assertIn('workflow_dispatch', triggers)
        self.assertNotIn('schedule', triggers)  # cron stays commented out until L4 (D8)
        # The cron mapping is kept as comments until L4 (icmarkets 21:00 UTC, pepperstone 23:30 UTC, Mon-Fri).
        self.assertIn("#   0 21 * * 1-5   -> icmarkets", text)
        self.assertIn("#   30 23 * * 1-5  -> pepperstone", text)
        self.assertIn("#   - cron: '0 21 * * 1-5'", text)
        self.assertIn("#   - cron: '30 23 * * 1-5'", text)
        self.assertTrue(doc['concurrency']['group'].startswith('forex-ctrader-daily-'))
        self.assertIs(doc['concurrency']['cancel-in-progress'], False)
        self.assertEqual(doc['concurrency']['queue'], 'max')
        job = doc['jobs']['daily']
        self.assertEqual(job['concurrency'],
                         {'group': 'hf-write-kline-forex-ctrader', 'cancel-in-progress': False, 'queue': 'max'})
        self.assertEqual(job['timeout-minutes'], 350)
        self.assertEqual(job['permissions'], {'contents': 'read', 'actions': 'write'})
        steps = job['steps']
        run_step = _step(steps, 'Run Daily window')
        self.assertEqual(run_step['timeout-minutes'], 335)
        self.assertIn('--deadline-minutes 315', run_step['run'])
        # plan-v19 12.6 a, b, h: no timeframe input; --schedule-json always passed; collector step non-blocking.
        self.assertEqual(set(triggers['workflow_dispatch']['inputs']), {'broker', 'symbols', 'resume_after'})
        self.assertIn('--schedule-json "/app/schedule/${BROKER}.json"', run_step['run'])
        self.assertIs(run_step.get('continue-on-error'), True)
        gate = _step(steps, 'Final gate')
        self.assertEqual(gate['if'], 'always()')
        self.assertEqual(gate['env']['DAILY_OK'], '${{ steps.decide.outputs.ok }}')
        self.assertEqual(gate['env']['DISPATCH_OUTCOME'], '${{ steps.dispatch.outcome }}')
        self.assertIn("!= 'true'", gate['run'])
        self.assertIn("!= 'success'", gate['run'])
        # Run the Final gate block itself (plan-v19 12.6 h): exit 1 on each failing case, 0 otherwise.
        self.assertEqual(gate['env']['DISPATCH_NEEDED'], '${{ steps.decide.outputs.dispatch }}')
        gate_cases = (
            (dict(DAILY_OK='true', DISPATCH_NEEDED='false', DISPATCH_OUTCOME=''), 0),
            (dict(DAILY_OK='false', DISPATCH_NEEDED='false', DISPATCH_OUTCOME=''), 'non-zero'),
            (dict(DAILY_OK='false', DISPATCH_NEEDED='true', DISPATCH_OUTCOME='success'), 'non-zero'),
            (dict(DAILY_OK='true', DISPATCH_NEEDED='true', DISPATCH_OUTCOME='failure'), 'non-zero'),
            (dict(DAILY_OK='true', DISPATCH_NEEDED='true', DISPATCH_OUTCOME='success'), 0),
        )
        for env, expected in gate_cases:
            with self.subTest(**env):
                rc = _run_block_rc(gate['run'], env)
                if expected == 'non-zero':
                    self.assertNotEqual(rc, 0)
                else:
                    self.assertEqual(rc, expected)
        clean = {'fatal': False, 'remaining': 0, 'next_cursor': 'icmarkets/AAA/D1'}
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide_daily('success', clean, _Path(root) / 'ok')
            self.assertEqual((out['ok'], out['dispatch']), ('true', 'false'))
        for outcome in ('failure', 'cancelled', 'skipped'):  # any non-success collector outcome fails the gate
            with _tempfile.TemporaryDirectory() as root:
                out = self._decide_daily(outcome, clean, _Path(root) / outcome)
                self.assertEqual(out['ok'], 'false', outcome)
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide_daily('success', dict(clean, fatal=True, fatal_reason='auth'), _Path(root) / 'fatal')
            self.assertEqual(out['ok'], 'false')
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide_daily('success', dict(clean, remaining=3), _Path(root) / 'more')
            self.assertEqual((out['ok'], out['dispatch']), ('true', 'true'))
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide_daily('success', dict(clean, remaining=3, next_cursor=''), _Path(root) / 'nocursor')
            self.assertEqual(out['ok'], 'false')
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide_daily('success', None, _Path(root) / 'missing')
            self.assertEqual(out['ok'], 'false')
        self.assertNotIn('CTRADER_DAILY_MAX_REFETCH_SLOTS', text)
        for forbidden in ('git push', 'git commit', 'create-pull-request', 'peter-evans'):
            self.assertNotIn(forbidden, text)
        dispatch = _step(steps, 'Dispatch next Daily link')
        self.assertEqual(dispatch['if'], "steps.decide.outputs.dispatch == 'true'")
        upload = _step(steps, 'Upload Daily summary')
        self.assertEqual(upload['if'], 'always()')
        self.assertEqual(upload['with']['retention-days'], 7)
        self.assertTrue(upload['with']['name'].startswith('ctrader-daily-summary-'))


class RepairFinalPrGateTest(unittest.TestCase):
    def _decide(self, mode, state, root):
        """Run the Decide chain outcome script with its state paths redirected to root."""
        doc, _ = _load_wf('forex-ctrader-repair.yml')
        script = _heredoc(_step(doc['jobs']['repair']['steps'], 'Decide chain outcome')['run'])
        base_in, base_out = _Path(root) / 'in', _Path(root) / 'out'
        for base in (base_in, base_out):
            base.mkdir(parents=True)
        if state is not None:
            (base_in if mode == 'commit_only' else base_out).joinpath('chain_state.json').write_text(
                _json.dumps(state), encoding='utf-8')
        script = (script.replace('/tmp/repair-state-in', str(base_in))
                        .replace('/tmp/repair-state-out', str(base_out)))
        gh_out = _Path(root) / 'github_output'
        env = {'GITHUB_OUTPUT': str(gh_out), 'MODE': mode, 'BROKER': 'icmarkets',
               'FIRST_RUN_ID_DEFAULT': '900'}
        _subprocess.run([_sys.executable, '-I', '-'], input=script, text=True, env=env, check=True)
        return dict(line.split('=', 1) for line in gh_out.read_text(encoding='utf-8').splitlines())

    def test_repair_final_pr_gated_fatal_commits_nothing(self):
        doc, text = _load_wf('forex-ctrader-repair.yml')
        job = doc['jobs']['repair']
        self.assertEqual(job['permissions'], {'contents': 'write', 'pull-requests': 'write', 'actions': 'write'})
        steps = job['steps']
        names = [s.get('name') for s in steps]
        self.assertLess(names.index('Upload repair state'), names.index('Create pull request'))
        create = _step(steps, 'Create pull request')
        self.assertEqual(create['if'], "steps.decide.outputs.final == 'true'")
        self.assertEqual(create['with']['commit-message'], 'chore: update cTrader repair report [skip ci]')
        self.assertEqual(create['with']['add-paths'].strip(),
                         'reports/forex/ctrader/repair_${{ steps.route.outputs.broker }}.json')
        auto = _step(steps, 'Enable auto-merge')
        self.assertIn("steps.create-pull-request.outputs.pull-request-number != ''", auto['if'])
        for name in ('Stage final report', 'Create pull request', 'Enable auto-merge'):
            self.assertNotIn('always()', str(_step(steps, name).get('if', '')))
        # Commit-only mode (ended_clean with commit_pending) must not reach the processing step.
        self.assertEqual(_step(steps, 'Run repair link')['if'], "steps.mode.outputs.mode == 'resume'")
        self.assertNotIn('CTRADER_REPAIR_MAX', text)
        # plan-v19 12.6 c-g, i: dispatch-only, outer and job groups, report_sha on every link, no symbol/timeframe input.
        self.assertEqual(list(doc[True]), ['workflow_dispatch'])
        inputs = doc[True]['workflow_dispatch']['inputs']
        self.assertEqual(set(inputs), {'broker', 'report_source', 'report_sha', 'state_run_id',
                                       'state_attempt', 'retry_aged_out_range'})
        self.assertIs(inputs['report_sha']['required'], True)
        self.assertEqual(inputs['report_source']['default'], 'audit')
        self.assertEqual(doc['concurrency'], {'group': 'forex-ctrader-repair-${{ inputs.broker }}',
                                              'cancel-in-progress': False, 'queue': 'max'})
        self.assertEqual(job['concurrency'], {'group': 'hf-write-kline-forex-ctrader',
                                              'cancel-in-progress': False, 'queue': 'max'})
        validate = _step(steps, 'Validate inputs')['run']
        self.assertIn('^[0-9a-f]{40}$', validate)
        self.assertIn('audit|manual', validate)
        dispatch = _step(steps, 'Dispatch next repair link')['run']
        self.assertIn('-f report_sha="$REPORT_SHA"', dispatch)
        self.assertIn('-f report_source="$REPORT_SOURCE"', dispatch)
        self.assertIn("has_state == 'true'", _step(steps, 'Upload repair state')['if'])
        ended = {'schema_version': 1, 'broker': 'icmarkets', 'chain_status': 'ended_clean',
                 'commit_pending': True, 'source_report_sha': 'a' * 40, 'first_run_id': '777'}
        fatal = dict(ended, chain_status='fatal', commit_pending=False)
        in_progress = dict(ended, chain_status='in_progress', commit_pending=False)
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide('resume', fatal, _Path(root) / 'fatal')
            self.assertEqual((out['final'], out['dispatch'], out['has_state']), ('false', 'false', 'true'))
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide('resume', in_progress, _Path(root) / 'progress')
            self.assertEqual((out['final'], out['dispatch']), ('false', 'true'))
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide('resume', ended, _Path(root) / 'clean')
            self.assertEqual((out['final'], out['dispatch'], out['first_run_id']), ('true', 'false', '777'))
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide('resume', None, _Path(root) / 'crash')
            self.assertEqual((out['final'], out['has_state']), ('false', 'false'))
        with _tempfile.TemporaryDirectory() as root:
            out = self._decide('commit_only', ended, _Path(root) / 'commit')
            self.assertEqual((out['final'], out['has_state']), ('true', 'false'))

    def test_repair_state_is_readable_and_a_missing_state_fails_the_job(self):
        doc, _ = _load_wf('forex-ctrader-repair.yml')
        steps = doc['jobs']['repair']['steps']
        names = [s.get('name') for s in steps]
        fix = _step(steps, 'Fix output permissions')
        self.assertEqual(fix['if'], 'always()')
        self.assertIn('chmod -R a+rX /tmp/repair-state-out', fix['run'])
        self.assertLess(names.index('Stop collector container'), names.index('Fix output permissions'))
        self.assertLess(names.index('Fix output permissions'), names.index('Decide chain outcome'))
        gate = _step(steps, 'Final gate')['run']
        base = {'PATH': '/usr/bin:/bin', 'PROCESS_OUTCOME': 'success', 'DISPATCH_NEEDED': 'false',
                'DISPATCH_OUTCOME': 'skipped'}
        for mode, status, process, expected in (
                ('resume', 'missing', 'success', 1), ('resume', '', 'success', 1),
                ('resume', 'ended_clean', 'success', 0), ('resume', 'fatal', 'failure', 1),
                ('commit_only', 'ended_clean', 'skipped', 0)):
            with self.subTest(mode=mode, status=status):
                env = dict(base, MODE=mode, CHAIN_STATUS=status, PROCESS_OUTCOME=process)
                done = _subprocess.run(['bash', '-c', gate], env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, expected, done.stderr)
