"""Offline original run and two repair attempts through each headless executor."""
import json
import os
from pathlib import Path
import sys
import tempfile

from darkfactory.codex_executor import CodexExecutor
from darkfactory.executor import ClaudeExecutor, RunRequest
from darkfactory.repair import Repairer, Target, Verdict


class MemoryBoard:
    def __init__(self):
        self.messages = [
            '<!-- dark-factory:repair issue=Example/Tool#901 attempt=4 run=37 result=failed -->',
            '<!-- dark-factory:repair-escalated issue=Example/Tool#901 attempts=1 limit=2 reason=exhausted -->',
        ]

    def comments(self, repo, number):
        return list(self.messages)

    def comment(self, repo, number, body):
        self.messages.append(body)

    def set_status(self, repo, number, status):
        pass


class RecordingExecutor:
    def __init__(self, executor):
        self.executor = executor
        self.records = []

    def run(self, request):
        result = self.executor.run(request)
        if not result.ok:
            raise RuntimeError(f'executor did not run: {result}')
        paths = [Path(result.details[key]) for key in ('brief_log', 'output_log')]
        self.records.append((request.env.get('DARKFACTORY_REPAIR_ATTEMPT', 'original'),
                             paths, [p.read_bytes() for p in paths]))
        return result


def check(name, executor, root):
    recording = RecordingExecutor(executor)
    common = dict(key='Example/Tool#901', repo='Example/Tool', number=901, title='fixture',
                  default_branch='master', project=13, owner='Example', clone_url='unused')
    original = RunRequest(**common, attempt=37, brief='original brief', workdir=str(root / 'work'), base_sha='base')
    recording.run(original)
    target = Target(**common, run_attempt=37, workdir=str(root / 'work'))
    board = MemoryBoard()
    worker = Repairer(board, recording, limit=2, tip=lambda _: 'unchanged')
    result = worker.repair(target, Verdict('fail', 'check', 'fixture failure'),
                           lambda: Verdict('fail', 'check', 'fixture failure'),
                           lambda info: f'repair brief {info.attempt}')
    errors = []
    labels = [entry[0] for entry in recording.records]
    if labels != ['original', '5', '6'] or result.reason != 'exhausted':
        errors.append(f'expected original and repairs 5, 6; saw {labels}, reason={result.reason}')
    for column, kind in enumerate(('brief', 'output')):
        paths = [entry[1][column] for entry in recording.records]
        if len(paths) != 3 or len(set(paths)) != 3:
            errors.append(f'{kind} paths are not three distinct paths: {[p.name for p in paths]}')
        for label, files, snapshots in recording.records:
            if not files[column].exists() or files[column].read_bytes() != snapshots[column]:
                errors.append(f'{kind} of {label} was overwritten or lost: {files[column].name}')
        if len(recording.records) == 3:
            for index, attempt in ((1, '5'), (2, '6')):
                if attempt not in paths[index].name:
                    errors.append(f'{kind} name does not identify repair {attempt}: {paths[index].name}')
    for label, files, snapshots in recording.records:
        if label.encode() not in snapshots[1]:
            errors.append(f'output for {label} does not contain its distinct sentinel')
        print(f'{name} {label}: ' + ', '.join(p.name for p in files))
    if errors:
        for error in errors:
            print(f'FAIL {name}: {error}')
        return False
    print(f'PASS {name}: three distinct briefs and outputs retain their own content')
    return True


def main():
    os.environ.pop('DARKFACTORY_REPAIR_ATTEMPT', None)
    root = Path(tempfile.mkdtemp(prefix='darkfactory-9-scenario-'))
    child = ('import json,os; '
             'print(json.dumps({"result": os.environ.get("DARKFACTORY_REPAIR_ATTEMPT", "original")}))')
    argv = [sys.executable, '-c', child]
    claude = ClaudeExecutor(claude_cmd=argv, clone=False, log_dir=str(root / 'claude'))
    codex = CodexExecutor(codex_cmd=argv, clone=False, log_dir=str(root / 'codex'))
    outcomes = [check('claude', claude, root), check('codex', codex, root)]
    print(f'logs left in {root}')
    return 0 if all(outcomes) else 1


if __name__ == '__main__':
    sys.exit(main())
