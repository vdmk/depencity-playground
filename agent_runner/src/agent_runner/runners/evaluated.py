"""Cumulative refactoring with tests, measurements, and accepted snapshots."""

import shutil
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import click

from agent_runner.evaluator import Evaluator, checked_workspace_path
from agent_runner.runners.in_place import InPlaceRunner


class EvaluatedRunner(InPlaceRunner):
    """Evaluate each candidate before starting the next iteration."""

    def __init__(self, codex, repo, task, iterations, target, metrics, test_script,
                 workspace, resume, reject_if_not_improved):
        target = (repo / target).resolve().relative_to(repo)
        test_script = (repo / test_script).resolve().relative_to(repo)
        if not resume:
            self._copy_workspace_inputs(repo, workspace, target, test_script)
        super().__init__(codex, workspace, task, iterations, resume=resume)
        self.evaluator = Evaluator(
            workspace, target, metrics, test_script,
            reject_if_not_improved=reject_if_not_improved,
            build_root=codex.build_root, dockerfile=codex.dockerfile,
        )
        self.task += f' Target: {target}. Tests: {test_script}.'

    def _copy_workspace_inputs(self, repo, workspace, target, test_script):
        for relative_path in (target, test_script):
            destination = checked_workspace_path(workspace, relative_path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / relative_path, destination)

    def run_worker(self, name):
        for iteration in range(1, self.iterations + 1):
            prefix = self.codex.log_dir / f'{name}.{iteration}'
            if self._restore_completed_iteration(
                prefix, Path(f'{prefix}.evaluation.json'),
            ):
                continue
            if self.stopping:
                break
            checkpoint = Path(f'{prefix}.before.py')
            if self.resume and checkpoint.exists():
                self.evaluator.restore_target(checkpoint.read_bytes())
            result = self.run_iteration(name, iteration, self.repo)
            if result.return_code != 0:
                return False
        return True

    def _restore_completed_iteration(self, prefix, report_path):
        if self.resume and report_path.exists():
            report = json.loads(report_path.read_text())
            if report.get('status') in ('accepted', 'rejected'):
                self.evaluator.restore_target(Path(
                    f"{prefix}.{'candidate' if report['accepted'] else 'before'}.py"
                ).read_bytes())
                return True
        return False

    def run_iteration(self, name, iteration, work_dir):
        self.evaluator.restore_tests()
        before = self.evaluator.snapshot()
        (self.codex.log_dir / f'{name}.{iteration}.before.py').write_bytes(before.source)
        try:
            result, report = self._evaluate_candidate(name, iteration, work_dir, before)
        except BaseException:
            self.evaluator.restore_target(before.source)
            raise
        click.echo(
            f'{name}.{iteration}: {report["status"]}; '
            f'{report["metrics"]}: {report["before"]} -> {report["after"]}'
        )
        return result

    def _evaluate_candidate(self, name, iteration, work_dir, before):
        target = self.evaluator.target.relative_to(work_dir)
        with TemporaryDirectory() as directory:
            turn = Path(directory).resolve()
            self._prepare_candidate(turn, target, work_dir)
            result = super().run_iteration(name, iteration, turn)
            candidate = checked_workspace_path(turn, target)
            checked_target = self.evaluator.check_target()
            if candidate.exists():
                shutil.copyfile(candidate, checked_target)
            else:
                checked_target.unlink()

        report = self.evaluator.evaluate(
            before, self.codex.log_dir / f'{name}.{iteration}', result.return_code,
        )
        return result, report

    def _prepare_candidate(self, turn, target, work_dir):
        for relative in (target, self.evaluator.test_script):
            destination = turn / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(work_dir / relative, destination)
