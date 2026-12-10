"""Two orchestrators share an in-memory board; no GitHub writes."""
import threading
import unittest

from darkfactory.drive import build_parser
from darkfactory.executor import FakeExecutor, RunResult
from darkfactory.orchestrate import format_marker, parse_markers
from darkfactory.snapshot import Snapshot
from tests.test_orchestrate import A, Harness, load_snapshot, split


class ResumeScenario(unittest.TestCase):
    def test_resume_once_and_no_double_start(self):
        snap0 = load_snapshot()
        snap = Snapshot(snap0.owner, snap0.project, [i for i in snap0.items if i.key == A], snap0.fetched_at, snap0.complete)
        h = Harness(snap=snap)
        h.ops.set_status(*split(A), 'In Progress')
        h.ops.comment(*split(A), format_marker(A, 1, 'started'))
        resume = build_parser({}).parse_args(['99', '--resume-interrupted']).resume_interrupted
        self.assertTrue(resume)
        entered, release = threading.Event(), threading.Event()
        errors = []

        def worker(req, ex):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('timed out waiting for second orchestrator')
            ex.ops.set_status(req.repo, req.number, 'In Review')
            return RunResult(ok=True, exit_code=0)

        first = FakeExecutor(h.ops, script={A: worker})
        second = FakeExecutor(h.ops)

        def run_first():
            try:
                h.run(executor=first, resume_interrupted=resume, max_parallel=1, max_slices=1)
            except BaseException as exc:
                errors.append(exc)

        def run_second():
            try:
                h.run(executor=second, resume_interrupted=resume, max_parallel=1, max_slices=1)
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=run_first)
        competitor = threading.Thread(target=run_second)
        thread.start()
        try:
            self.assertTrue(entered.wait(10), 'the resumed worker did not start')
            competitor.start()
            competitor.join(1)  # A second orchestrator may wait for the active one.
        finally:
            release.set()
            thread.join(15)
            if competitor.ident is not None:
                competitor.join(15)
        self.assertFalse(thread.is_alive())
        self.assertFalse(competitor.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual([(c.key, c.attempt) for c in first.calls], [(A, 2)])
        self.assertEqual([(c.key, c.attempt) for c in second.calls], [], 'a second orchestrator started the active issue')
        starts = [m.attempt for m in parse_markers(h.comments(A), A) if m.state == 'started']
        self.assertEqual(starts, [1, 2])
        self.assertEqual(h.status(A), 'In Review')
        # A later orchestrator with the same flag must also leave the finished issue alone.
        later = FakeExecutor(h.ops)
        h.run(executor=later, resume_interrupted=resume, max_parallel=1, max_slices=1)
        self.assertEqual(later.calls, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
