"""Contract tests for the cTrader audit, repair and publish workflows.

They parse the YAML and run the inline scripts with `gh` and `docker` replaced by stubs; they do not run Actions.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.apply_ctrader_reports import apply

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github' / 'workflows'
HF_GROUP = {'group': 'hf-write-kline-forex-ctrader', 'cancel-in-progress': False, 'queue': 'max'}
REPO_GROUP = {'group': 'repo-write-forex-ctrader', 'cancel-in-progress': False, 'queue': 'max'}
SHA = 'a' * 40


def load(name):
    return yaml.safe_load((WORKFLOWS / f'forex-ctrader-{name}.yml').read_text(encoding='utf-8'))


def step(job, name):
    return next(s for s in job['steps'] if s.get('name') == name)


class WorkflowCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.calls_file = self.root / 'calls.txt'

    def stub(self, name, body=''):
        path = self.bin / name
        path.write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.calls_file}"\n{body}\n', encoding='utf-8')
        path.chmod(0o755)

    def run_step(self, run, env, replace=()):
        """Run a step; returns (exit code, stub calls, outputs, stderr)."""
        for old, new in replace:
            run = run.replace(old, str(new))
        out, summary = self.root / 'output', self.root / 'summary'
        for path in (out, summary, self.calls_file):
            path.write_text('')
        base = {'PATH': f"{self.bin}:{os.environ['PATH']}", 'GITHUB_OUTPUT': str(out), 'GITHUB_STEP_SUMMARY': str(summary),
                'GITHUB_WORKSPACE': str(self.root), 'GITHUB_REF_NAME': 'main', 'GITHUB_REPOSITORY': 'o/r',
                'GITHUB_RUN_ID': '77', 'GITHUB_RUN_ATTEMPT': '1'}
        done = subprocess.run(['bash', '-eo', 'pipefail', '-c', run], env={**base, **env}, cwd=self.root,
                              capture_output=True, text=True)
        outputs = dict(line.split('=', 1) for line in out.read_text().splitlines())
        return done.returncode, self.calls_file.read_text().splitlines(), outputs, done.stderr

    def write(self, path, doc):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(doc))


class QueueTest(unittest.TestCase):
    def test_hf_jobs_share_group_1_and_repository_writes_share_group_2(self):
        for name, job in (('backfill', 'backfill'), ('daily', 'daily'), ('audit', 'audit'), ('repair', 'repair')):
            self.assertEqual(load(name)['jobs'][job]['concurrency'], HF_GROUP, name)
        self.assertEqual(load('publish')['jobs']['publish']['concurrency'], REPO_GROUP)
        for name in ('audit', 'repair', 'coverage', 'symbol-update'):
            job = load(name)['jobs']['publish']
            self.assertEqual(job['uses'], './.github/workflows/forex-ctrader-publish.yml', name)
            self.assertEqual(job['permissions'], {'contents': 'write', 'pull-requests': 'write'}, name)

    def test_only_the_publish_workflow_writes_to_the_repository(self):
        for path in WORKFLOWS.glob('forex-ctrader-*.yml'):
            text = path.read_text(encoding='utf-8')
            if path.name == 'forex-ctrader-publish.yml':
                continue
            for forbidden in ('git push', 'git commit', 'peter-evans', 'gh pr merge'):
                self.assertNotIn(forbidden, text, path.name)
            for name, job in yaml.safe_load(text)['jobs'].items():
                if name != 'publish':
                    self.assertNotEqual((job.get('permissions') or {}).get('contents'), 'write', f'{path.name}:{name}')

    def test_every_chain_queues_without_dropping_runs(self):
        for path in WORKFLOWS.glob('forex-ctrader-*.yml'):
            if path.name != 'forex-ctrader-publish.yml':
                group = yaml.safe_load(path.read_text(encoding='utf-8'))['concurrency']
                self.assertEqual((group['cancel-in-progress'], group['queue']), (False, 'max'), path.name)


class RetryTest(WorkflowCase):
    def test_clone_pull_and_dispatch_are_tried_three_times(self):
        runs = [s['run'] for path in sorted(WORKFLOWS.glob('forex-ctrader-*.yml'))
                for job in yaml.safe_load(path.read_text(encoding='utf-8'))['jobs'].values()
                for s in job.get('steps', []) if 'run' in s]
        commands = [line.strip() for run in runs for line in run.splitlines()
                    if re.search(r'(^|\s)(git clone|docker pull|gh workflow run|gh run download)\b', line)]
        self.assertGreater(len(commands), 15)
        self.assertEqual([c for c in commands if not c.startswith('retry ')], [])

    def test_retry_stops_at_the_first_success_and_keeps_the_failure(self):
        job = load('daily')['jobs']['daily']
        run = step(job, 'Pull k-line-collector image')['run']
        self.stub('sleep')
        for failures, code, tries in ((0, 0, 1), (2, 0, 3), (9, 1, 3)):
            count = self.root / 'count'
            count.write_text('')
            self.stub('docker', f'echo x >> "{count}"; [ "$(wc -l < "{count}")" -gt {failures} ]')
            done, calls, _, _ = self.run_step(run, {'IMAGE': 'img'})
            self.assertEqual((done != 0, sum(c.startswith('docker') for c in calls)), (bool(code), tries))


class DailyGateTest(WorkflowCase):
    def test_failed_symbols_make_the_job_red_but_the_chain_goes_on(self):
        job = load('daily')['jobs']['daily']
        out = self.root / 'daily-out'
        out.mkdir()
        good = {'fatal': False, 'remaining': 2, 'next_cursor': 'icmarkets/EURUSD/M1'}
        for summary, dispatch, gate in ((good, 'true', 0), ({**good, 'failed_symbols': []}, 'true', 0),
                                        ({**good, 'failed_symbols': ['XRPUSD']}, 'true', 1),
                                        ({**good, 'fatal': True}, 'false', 1)):
            self.write('daily-out/daily_summary.json', summary)
            _, _, outputs, _ = self.run_step(step(job, 'Decide next link')['run'],
                                             {'DAILY_OUTCOME': 'success', 'BROKER': 'icmarkets'},
                                             [('/tmp/ctrader-daily/out', out)])
            self.assertEqual(outputs['dispatch'], dispatch)
            env = {'DAILY_OK': outputs['ok'], 'DISPATCH_NEEDED': dispatch, 'DISPATCH_OUTCOME': 'success', 'FAILED': outputs['failed']}
            self.assertEqual(self.run_step(step(job, 'Final gate')['run'], env)[0], gate)


class InputDocumentationTest(unittest.TestCase):
    def test_every_input_is_documented_and_nothing_else(self):
        text = (ROOT / '.github/README.md').read_text(encoding='utf-8')
        section = text.split('## cTrader Workflow Inputs\n', 1)[1].split('\n## ', 1)[0]
        documented = {}
        for part in section.split('\n### ')[1:]:
            title, body = part.split('\n', 1)
            documented[title] = re.findall(r'^\| `(\w+)` \|', body, re.M)
        actual = {}
        for path in WORKFLOWS.glob('forex-ctrader-*.yml'):
            doc = yaml.safe_load(path.read_text(encoding='utf-8'))
            if 'workflow_dispatch' in doc[True]:  # PyYAML reads the key `on` as True
                actual[doc['name']] = list(doc[True]['workflow_dispatch']['inputs'])
        self.assertEqual(documented, actual)


class AuditWorkflowTest(WorkflowCase):
    def setUp(self):
        super().setUp()
        self.jobs = load('audit')['jobs']
        self.stub('gh')

    def test_all_starts_one_run_per_exported_broker(self):
        for name in ('icmarkets', 'pepperstone', 'coverage_icmarkets'):
            self.write(f'reports/forex/ctrader/{name}.json', {})
        run = step(self.jobs['fan-out'], 'Start one audit per broker')['run']
        code, calls, _, _ = self.run_step(run, {'RETRY_NO_BARS': 'EURUSD', 'RESUME_AFTER': ''})
        self.assertEqual((code, [re.search(r'broker=(\S+)', c)[1] for c in calls]), (0, ['icmarkets', 'pepperstone']))
        self.assertTrue(all(c.endswith('retry_no_bars=EURUSD') for c in calls))
        self.assertNotEqual(self.run_step(run, {'RETRY_NO_BARS': '', 'RESUME_AFTER': 'X'})[0], 0)
        # A broker whose audit cannot be started does not stop the next one.
        self.stub('sleep')
        self.stub('gh', '[[ "$*" != *broker=icmarkets* ]]')
        code, calls, _, err = self.run_step(run, {'RETRY_NO_BARS': '', 'RESUME_AFTER': ''})
        self.assertEqual((code, sum('broker=pepperstone' in c for c in calls)), (1, 1))
        self.assertIn('icmarkets', err)

    def test_collector_arguments(self):
        self.stub('docker')
        run = step(self.jobs['audit'], 'Run audit link')['run']
        where = [('/tmp/audit-out', self.root / 'audit-out')]
        _, (call,), _, _ = self.run_step(run, {'BROKER': 'icmarkets', 'RESUME_AFTER': '', 'IMAGE': 'img'}, where)
        self.assertIn('img forex-ctrader audit --broker icmarkets --deadline-minutes 315 --state-out /app/state-out '
                      '--reports-dir /app/reports --schedule-json /app/reports/icmarkets.json', call)
        self.assertNotIn('--resume-after', call)
        _, (call,), _, _ = self.run_step(run, {'BROKER': 'icmarkets', 'RESUME_AFTER': 'EURUSD', 'IMAGE': 'img'}, where)
        self.assertTrue(call.endswith('--resume-after EURUSD'))

    def decide(self, summary):
        out, artifact = self.root / 'audit-out', self.root / 'audit-publish'
        for path in (out, artifact):
            subprocess.run(['rm', '-rf', str(path)], check=True)
        out.mkdir()
        if summary is not None:
            (out / 'publish/audit/icmarkets').mkdir(parents=True)
            self.write('audit-out/publish/audit/icmarkets/EURUSD.json', {})
            self.write('audit-out/audit_summary.json', summary)
        run = step(self.jobs['audit'], 'Decide chain outcome')['run']
        code, _, outputs, err = self.run_step(run, {}, [('/tmp/audit-out', out), ('/tmp/audit-publish', artifact)])
        self.assertEqual(code, 0, err)
        gate = step(self.jobs['audit'], 'Final gate')['run']
        env = {'READY': outputs['ready'], 'FATAL': outputs['fatal'], 'FAILED': outputs['failed']}
        return outputs, self.run_step(gate, env)[0], artifact

    def test_outcomes(self):
        good = {'broker': 'icmarkets', 'fatal_reason': None, 'revision': 'r', 'audited': 1, 'with_gaps': 1, 'failed': [],
                'delete': ['audit/icmarkets/OLD.json'], 'next_cursor': 'EURUSD', 'remaining': 2}
        outputs, gate, artifact = self.decide(good)
        self.assertEqual((outputs['remaining'], outputs['next_cursor'], outputs['fatal'], gate), ('2', 'EURUSD', 'false', 0))
        reports = self.root / 'target'
        (reports / 'audit/icmarkets').mkdir(parents=True)
        (reports / 'audit/icmarkets/OLD.json').write_text('{}')
        self.assertEqual(apply(artifact, reports), (1, 1))
        self.assertEqual([p.name for p in reports.rglob('*.json')], ['EURUSD.json'])
        # A failed symbol makes the job red but the chain goes on; a stopped link still publishes its files.
        outputs, gate, _ = self.decide(dict(good, failed=[{'symbol': 'X', 'error': 'e'}]))
        self.assertEqual((outputs['ready'], outputs['fatal'], gate), ('true', 'false', 1))
        outputs, gate, _ = self.decide(dict(good, fatal_reason='source_unavailable'))
        self.assertEqual((outputs['ready'], outputs['fatal'], gate), ('true', 'true', 1))
        outputs, gate, _ = self.decide(None)
        self.assertEqual((outputs['ready'], outputs['fatal'], gate), ('false', 'true', 1))

    def test_next_link_or_repair(self):
        job = self.jobs['next']
        run = step(job, 'Dispatch next audit link')['run']
        _, (call,), _, _ = self.run_step(run, {'BROKER': 'icmarkets', 'RETRY_NO_BARS': '', 'NEXT_CURSOR': 'EURUSD'})
        self.assertIn('-f broker=icmarkets -f retry_no_bars= -f resume_after=EURUSD', call)
        run = step(job, 'Dispatch repair when there is something to repair')['run']
        env = {'BROKER': 'icmarkets', 'REPORT_SHA': SHA, 'RETRY_NO_BARS': ''}
        report = 'reports/forex/ctrader/audit/icmarkets/EURUSD.json'
        self.write(report, {'timeframes': {'H1': {'gaps': [], 'missing_count': 5, 'confirmed_no_bars': 5}}})
        self.assertEqual(self.run_step(run, env)[:2], (0, []))  # only confirmed ranges: no repair
        _, (call,), _, _ = self.run_step(run, dict(env, RETRY_NO_BARS='EURUSD, GBPUSD'))
        self.assertTrue(call.endswith(f'-f broker=icmarkets -f report_sha={SHA} -f retry_no_bars=EURUSD,GBPUSD'))
        self.write(report, {'timeframes': {'H1': {'gaps': []}, 'D1': {'gaps': [[1, 1, 1]]}}})
        self.assertEqual(len(self.run_step(run, env)[1]), 1)
        self.assertIn("needs.publish.result == 'success'", job['if'])
        self.assertIn('!cancelled()', job['if'])


class RepairWorkflowTest(WorkflowCase):
    def setUp(self):
        super().setUp()
        self.jobs = load('repair')['jobs']

    def test_input_validation(self):
        run = step(self.jobs['repair'], 'Validate inputs')['run']
        good = {'BROKER': 'icmarkets', 'REPORT_SHA': SHA, 'STATE_RUN_ID': '', 'STATE_ATTEMPT': '', 'RETRY_NO_BARS': ''}
        for change, ok in (({}, True), ({'RETRY_NO_BARS': 'EURUSD, GBPUSD'}, True), ({'STATE_RUN_ID': '5', 'STATE_ATTEMPT': '1'}, True),
                           ({'BROKER': 'all'}, False), ({'BROKER': '$(id)'}, False), ({'REPORT_SHA': ''}, False),
                           ({'REPORT_SHA': 'main'}, False), ({'STATE_RUN_ID': '5'}, False), ({'STATE_ATTEMPT': '1'}, False),
                           ({'RETRY_NO_BARS': 'a;b'}, False),
                           ({'RETRY_NO_BARS': 'all', 'STATE_RUN_ID': '5', 'STATE_ATTEMPT': '1'}, False)):
            with self.subTest(change=change):
                code, _, outputs, _ = self.run_step(run, {**good, **change})
                self.assertEqual(code == 0, ok)
                if ok:
                    self.assertEqual(outputs['retry_no_bars'], change.get('RETRY_NO_BARS', '').replace(' ', ''))

    def test_collector_arguments(self):
        self.stub('docker')
        run = step(self.jobs['repair'], 'Run repair link')['run']
        where = [('/tmp/repair-out', self.root / 'out'), ('/tmp/repair-data', self.root / 'data')]
        env = {'BROKER': 'icmarkets', 'REPORT_SHA': SHA, 'STATE_RUN_ID': '', 'RETRY': 'false', 'RETRY_NO_BARS': '', 'IMAGE': 'img'}
        code, (call,), _, err = self.run_step(run, env, where)
        self.assertEqual(code, 0, err)
        self.assertTrue(call.endswith(f'img forex-ctrader repair --broker icmarkets --report-sha {SHA} --deadline-minutes 315 '
                                      '--audit-dir /app/audit --reports-dir /app/reports --state-out /app/state-out'), call)
        _, (call,), _, _ = self.run_step(run, dict(env, RETRY='true', RETRY_NO_BARS='EURUSD'), where)
        self.assertTrue(call.endswith('--retry-no-bars EURUSD --retry-aged-out-range'))
        _, (call,), _, _ = self.run_step(run, dict(env, STATE_RUN_ID='5'), where)
        self.assertTrue(call.endswith('--state-in /app/state-in'))

    def decide(self, state):
        out, artifact = self.root / 'repair-out', self.root / 'repair-publish'
        for path in (out, artifact):
            subprocess.run(['rm', '-rf', str(path)], check=True)
        out.mkdir()
        if state is not None:
            (out / 'publish').mkdir()
            self.write('repair-out/state/chain_state.json', state)
        run = step(self.jobs['repair'], 'Decide chain outcome')['run']
        code, _, outputs, err = self.run_step(run, {}, [('/tmp/repair-out', out), ('/tmp/repair-publish', artifact)])
        self.assertEqual(code, 0, err)
        gate = step(self.jobs['repair'], 'Final gate')['run']
        return outputs, self.run_step(gate, {'CHAIN_STATUS': outputs['chain_status'], 'REPORT_SHA': SHA,
                                             'FAILED': outputs['failed']})[0], artifact

    def test_outcomes(self):
        state = {'broker': 'icmarkets', 'chain_status': 'in_progress', 'fatal_reason': None, 'remaining_symbols': 3, 'counts': {},
                 'source_report_sha': SHA, 'first_run_id': '11', 'errors': [{'symbol': 'A', 'timeframe': 'H1', 'reason': 'x'}]}
        for status, gate in (('in_progress', 0), ('ended_clean', 0), ('fatal', 1)):
            outputs, code, artifact = self.decide(dict(state, chain_status=status))
            self.assertEqual((outputs, code), ({'has_state': 'true', 'chain_status': status, 'first_run_id': '11',
                                                'failed': '0'}, gate))
            self.assertEqual(apply(artifact, self.root / 'target'), (0, 0))  # a link may finish no symbol
        # A symbol that was passed over makes the job red; the next link depends on chain_status only.
        outputs, code, _ = self.decide(dict(state, failed_symbols=['A']))
        self.assertEqual((outputs['chain_status'], code), ('in_progress', 1))
        outputs, code, _ = self.decide(None)
        self.assertEqual((outputs['has_state'], outputs['chain_status'], code), ('false', 'missing', 1))

    def test_next_link_runs_after_publication_even_if_that_failed(self):
        job = self.jobs['next']
        self.assertEqual(job['needs'], ['repair', 'publish'])
        self.assertEqual(job['if'], "${{ !cancelled() && needs.repair.outputs.chain_status == 'in_progress' }}")
        self.stub('gh')
        _, (call,), _, _ = self.run_step(step(job, 'Dispatch next repair link')['run'],
                                         {'BROKER': 'icmarkets', 'REPORT_SHA': SHA, 'RETRY': 'false'})
        self.assertTrue(call.endswith(f'-f broker=icmarkets -f report_sha={SHA} -f state_run_id=77 -f state_attempt=1 '
                                      '-F retry_aged_out_range=false'), call)
        names = [s.get('with', {}).get('name', '') for s in self.jobs['repair']['steps']]
        self.assertIn('ctrader-repair-state-${{ inputs.broker }}-${{ github.run_attempt }}', names)


class PublishWorkflowTest(WorkflowCase):
    def test_merge_waits_until_the_pull_request_is_merged(self):
        run = step(load('publish')['jobs']['publish'], 'Merge pull request')['run']
        # --auto is refused, the first direct merge fails, the second one works.
        self.stub('gh', f'''
case "$*" in
  *--auto*) exit 1 ;;
  *"pr merge"*) echo x >> "{self.root}/tries"; [ "$(wc -l < "{self.root}/tries")" -ge 2 ] ;;
  *"--json state"*) [ "$(wc -l < "{self.root}/tries")" -ge 2 ] && echo MERGED || echo OPEN ;;
  *mergeCommit*) echo {SHA} ;;
esac''')
        code, _, outputs, err = self.run_step(run, {'PR_URL': 'u', 'MERGE_WAIT_SECONDS': '0'})
        self.assertEqual((code, outputs), (0, {'sha': SHA}), err)
        self.stub('gh', 'case "$*" in *state*) echo OPEN ;; *) exit 1 ;; esac')
        self.assertEqual(self.run_step(run, {'PR_URL': 'u', 'MERGE_WAIT_SECONDS': '0'})[0], 1)

    def test_unexpected_files_change_nothing(self):
        reports = self.root / 'reports'
        for name, data, deletion in (('README.md', '{}', ''), ('audit/icmarkets/.x.json', '{}', ''),
                                     ('audit/icmarkets/A.json', 'not json', ''), ('audit/icmarkets/A.json', '{}', '../README.md'),
                                     ('audit/icmarkets/A.json', '{}', 'icmarkets.json')):
            with self.subTest(name=name, deletion=deletion), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / 'files' / name
                target.parent.mkdir(parents=True)
                (Path(tmp) / 'files/audit/icmarkets').mkdir(parents=True, exist_ok=True)
                target.write_text(data)
                (Path(tmp) / 'delete.txt').write_text(deletion)
                with self.assertRaises(ValueError):
                    apply(Path(tmp), reports)
                self.assertFalse(reports.exists())

    def test_script_entry_point(self):
        self.write('artifact/files/coverage_icmarkets.json', {})
        self.write('artifact/files/no_bars/icmarkets/BRK.B-24.json', {})
        done = subprocess.run([sys.executable, '-I', str(ROOT / 'scripts/apply_ctrader_reports.py'), str(self.root / 'artifact'),
                               str(self.root / 'reports')], capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), 'reports written=2 deleted=0', done.stderr)


if __name__ == '__main__':
    unittest.main()
