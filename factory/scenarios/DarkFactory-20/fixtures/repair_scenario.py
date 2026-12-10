"""Offline acceptance exercise; only temporary local repositories are modified."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from darkfactory import drive
from darkfactory.codex_executor import CodexExecutor
from darkfactory.repair import parse_history
from darkfactory.snapshot import Snapshot
from tests.test_orchestrate import A, Harness, load_snapshot
from tests.test_repair import FIX_CHANGE, Remote, git

ROOT = Path(__file__).resolve().parents[4]
STUB = ROOT / 'tests/fixtures/orchestrate/stub_codex.py'


class RepairScenario(unittest.TestCase):
    def exercise(self, changes, limit=2):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        remote = Remote(root, 'issue')
        initial = remote.tip()
        snap0 = load_snapshot()
        snap = Snapshot(snap0.owner, snap0.project, [i for i in snap0.items if i.key == A], snap0.fetched_at, snap0.complete)
        captured = []

        def codex(req, _):
            index = int(req.env['DARKFACTORY_REPAIR_ATTEMPT']) - 1
            req.env.update(STUB_MODE='edit', STUB_OUT=str(root / f'codex-{index}.json'),
                           STUB_FILES=json.dumps(changes[min(index, len(changes) - 1)]))
            result = CodexExecutor([sys.executable, str(STUB)], sandbox='workspace-write').run(req)
            captured.append((req, result))
            return result

        h = Harness(snap=snap, script={A: ['review', codex]})
        plan = json.loads((ROOT / 'tests/fixtures/orchestrate/plan.json').read_text())
        plan['repos']['GuicedEE/DarkFactory']['clone_url'] = remote.url
        plan['clone_root'] = str(root / 'clones')
        plan['issues'][A]['allowed_paths'] = ['app.py']
        plan_file = root / 'plan.json'
        plan_file.write_text(json.dumps(plan))
        policy = json.loads((ROOT / 'docs/routing.example.json').read_text())
        policy['permission_profiles']['delivery']['codex']['approved'] = True
        policy_file = root / 'routing.json'
        policy_file.write_text(json.dumps(policy))
        args = ['99', '--plan', str(plan_file), '--routing', str(policy_file), '--log-dir', str(root / 'logs'), '--max-parallel', '1',
                '--repair-attempts', str(limit), '--check', f'{sys.executable} -m unittest discover -s tests -t .']
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            drive.main(args, env={}, ops=h.ops, snapshot_fn=h.snapshot, executor=h.executor, pause_check=lambda: None)
        return h, remote, initial, captured

    def test_fix_is_delivered_and_commented(self):
        h, remote, base, calls = self.exercise([FIX_CHANGE])
        self.assertEqual(h.status(A), 'In Review', h.comments(A))
        self.assertEqual(len(calls), 1)
        req, result = calls[0]
        self.assertEqual(req.route.provider, 'codex')
        self.assertEqual(result.details.get('delivery', {}).get('status'), 'pushed', result)
        sha = remote.tip()
        self.assertNotEqual(sha, base)
        self.assertEqual(result.details['delivery']['head_sha'], sha)
        comments = [c for c in h.comments(A) if 'dark-factory:repair ' in c and 'result=fixed' in c]
        self.assertEqual(len(comments), 1, h.comments(A))
        self.assertIn(sha, comments[0])
        self.assertEqual(git(remote.url, 'show', 'master:app.py'), FIX_CHANGE['app.py'].strip())

    def test_bad_repairs_are_bounded_and_blocked(self):
        changes = [{'app.py': 'def add(a, b):\n    return a - b\n# attempted repair 1\n'},
                   {'app.py': 'def add(a, b):\n    return a - b\n# attempted repair 2\n'}]
        h, remote, base, calls = self.exercise(changes)
        self.assertEqual(len(calls), 2)
        self.assertEqual(h.status(A), 'Blocked')
        self.assertEqual([(x.attempt, x.result) for x in parse_history(h.comments(A), A).attempts],
                         [(1, 'failed'), (2, 'failed')])
        self.assertTrue(all(result.details.get('delivery', {}).get('status') == 'pushed' for _, result in calls))
        self.assertNotEqual(remote.tip(), base)
        self.assertIn('decision required', '\n'.join(h.comments(A)).lower())

    def test_disallowed_file_refuses_entire_delivery(self):
        h, remote, base, calls = self.exercise([{**FIX_CHANGE, 'outside.txt': 'not allowed\n'}], limit=1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1].details.get('delivery', {}).get('status'), 'refused', calls[0][1])
        self.assertEqual(remote.tip(), base)
        self.assertEqual(h.status(A), 'Blocked')
        self.assertIn('outside.txt', calls[0][1].error)


if __name__ == '__main__':
    unittest.main(verbosity=2)
