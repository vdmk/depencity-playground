"""Measure file refactorings and retain changes that pass tests."""

import difflib
import json
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_runner.mcp import _docker


def measure_root(repo, target):
    executable = shutil.which('depencity')
    result = subprocess.run(
        [executable, 'profile', '--format', 'json', '--depth', '0', str(target)],
        cwd=repo, capture_output=True, text=True, check=True,
    )
    scopes = json.loads(result.stdout)['scopes']
    if scopes and scopes[0]['id'] == '__root__':
        return scopes[0]['profile']
    raise ValueError(f'no root profile for {target}')


def metrics_improved(metrics, before, after):
    improved = False
    for key in metrics:
        after_value = after[key]
        before_value = before[key]
        if after_value > before_value:
            return False
        if after_value < before_value:
            improved = True
    return improved


def checked_workspace_path(root, relative):
    """Reject symlinks and non-regular files before host-side file access."""
    root = Path(root).absolute()
    relative = Path(relative)
    _check_relative_path(relative)
    path = root / relative
    _check_workspace_path(root, relative, path)
    _check_regular_file(path)
    return path


def _check_relative_path(relative):
    if relative.is_absolute() or '..' in relative.parts:
        raise OSError(f'path must be relative to workspace: {relative}')


def _check_workspace_path(root, relative, path):
    """Reject symlinks in the workspace root and target path."""
    resolved_root = root.resolve()
    if root.is_symlink() or path.resolve() != resolved_root / relative:
        raise OSError(f'workspace symlinks are not allowed: {path}')


def _check_regular_file(path):
    if not path.exists() or path.is_file():
        return
    raise OSError(f'workspace file must be regular: {path}')


@dataclass
class Snapshot:
    source: bytes
    values: dict


class Evaluator:
    """Evaluate one Python file using Depencity and a pytest script."""

    def __init__(self, repo, target, metrics, test_script, reject_if_not_improved,
                 build_root, dockerfile):
        self.build_root = build_root
        self.dockerfile = build_root / dockerfile
        self.repo = repo
        self.target = checked_workspace_path(repo, target)
        self.metrics = metrics
        self.test_script = test_script
        self.test_source = checked_workspace_path(repo, test_script).read_bytes()
        self.reject_if_not_improved = reject_if_not_improved

    def measure(self):
        self.check_target()
        return measure_root(self.repo, self.target)

    def snapshot(self):
        return Snapshot(self.check_target().read_bytes(), self.measure())

    def check_target(self):
        return checked_workspace_path(self.repo, self.target.relative_to(self.repo))

    def restore_target(self, source):
        self.check_target().write_bytes(source)

    def restore_tests(self):
        checked_workspace_path(self.repo, self.test_script).write_bytes(self.test_source)

    def run_tests(self, log_path):
        result = json.loads(_docker(
            str(self.test_script), self.repo, self.build_root, self.dockerfile,
            shlex.join(['python', '-m', 'pytest', '-q', str(self.test_script),
                        '-p', 'no:cacheprovider']),
        ))
        Path(f'{log_path}.tests.txt').write_text(result['output'])
        return result['returncode']

    def accepts(self, before, after_values):
        return (
            not self.reject_if_not_improved
            or metrics_improved(self.metrics, before.values, after_values)
        )

    def evaluate(self, before, log_path, agent_return_code):
        accepted = False
        try:
            self.restore_tests()
            self.check_target()
            target = self.target
            candidate = target.read_bytes() if target.exists() else b''
            Path(f'{log_path}.before.py').write_bytes(before.source)
            Path(f'{log_path}.candidate.py').write_bytes(candidate)
            before_lines = before.source.decode().splitlines(keepends=True)
            candidate_lines = candidate.decode().splitlines(keepends=True)
            diff = difflib.unified_diff(
                before_lines, candidate_lines,
                fromfile=f'before/{target.name}', tofile=f'candidate/{target.name}',
            )
            Path(f'{log_path}.diff').write_text(''.join(diff))
            after_values = None
            status = 'rejected' if agent_return_code == 0 else 'agent_failed'
            test_return_code = (
                self.run_tests(log_path) if agent_return_code == 0 else None
            )
            if test_return_code == 0:
                after_values = self.measure()
                Path(f'{log_path}.profile.json').write_text(
                    json.dumps(after_values, indent=2) + '\n'
                )
                accepted = self.accepts(before, after_values)
            if accepted:
                status = 'accepted'
            report = {
                'target': str(self.target), 'metrics': self.metrics,
                'before': {key: before.values[key] for key in self.metrics},
                'after': ({key: after_values[key] for key in self.metrics}
                          if after_values is not None else None),
                'accepted': accepted,
                'status': status, 'agent_return_code': agent_return_code,
                'test_return_code': test_return_code,
                'reject_if_not_improved': self.reject_if_not_improved,
            }
            pending = Path(f'{log_path}.evaluation.json.tmp')
            pending.write_text(json.dumps(report, indent=2) + '\n')
            pending.replace(Path(f'{log_path}.evaluation.json'))
            return report
        finally:
            if not accepted:
                self.restore_target(before.source)
