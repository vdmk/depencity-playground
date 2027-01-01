"""Run isolated plain and Depencity variants concurrently, with restart recovery."""

import json
from pathlib import Path

from agent_runner.codex import Codex
from agent_runner.runners.base import Runner
from agent_runner.runners.evaluated import EvaluatedRunner


VARIANTS = ('plain', 'depencity')


def _prepare_iteration_checkpoint(runner, prefix):
    checkpoint = Path(f'{prefix}.before.py')
    evaluator = runner.evaluator
    if checkpoint.exists():
        evaluator.restore_target(checkpoint.read_bytes())
        return
    checkpoint.write_bytes(evaluator.check_target().read_bytes())


def _run_iteration(runner, variant, iteration):
    prefix = runner.codex.log_dir / f'{variant}.{iteration}'
    _prepare_iteration_checkpoint(runner, prefix)
    return runner.run_iteration(variant, iteration, runner.repo).return_code == 0


def _restore_finished_iteration(runner, prefix):
    report_path = Path(f'{prefix}.evaluation.json')
    suffix = _finished_iteration_suffix(report_path) if report_path.exists() else None
    if suffix is None:
        return False
    runner.evaluator.restore_target(Path(f'{prefix}.{suffix}.py').read_bytes())
    return True


def _finished_iteration_suffix(report_path):
    try:
        report = json.loads(report_path.read_text())
    except json.JSONDecodeError:
        return None
    return ('candidate' if report['accepted'] else 'before') if report.get(
        'status'
    ) in ('accepted', 'rejected') else None


class ComparisonRunner(Runner):
    def __init__(self, repo, log_root, task, model, iterations, target, metrics,
                 test_script, resume, reject_if_not_improved, build_root, dockerfile,
                 reasoning_effort: str, variants=VARIANTS):
        super().__init__(None, repo, len(variants), task, iterations)
        self.variant_names = tuple(variants)
        self.variants = {}
        for variant in self.variant_names:
            directory = log_root / variant
            directory.mkdir(parents=True, exist_ok=True)
            workspace = directory / 'workspace'
            target_path = workspace / target
            self.variants[variant] = EvaluatedRunner(
                Codex(model, directory, build_root, dockerfile, reasoning_effort,
                      with_depencity=variant == 'depencity'),
                repo, task, iterations, target, metrics, test_script,
                workspace=workspace,
                resume=resume and target_path.exists(),
                reject_if_not_improved=reject_if_not_improved in ('all', variant),
            )

    def run_worker(self, name):
        variant = self.variant_names[int(name.rsplit('-', 1)[1]) - 1]
        runner = self.variants[variant]
        log_dir = runner.codex.log_dir
        for iteration in range(1, self.iterations + 1):
            prefix = log_dir / f'{variant}.{iteration}'
            if _restore_finished_iteration(runner, prefix):
                continue
            if self.stopping:
                break
            if not _run_iteration(runner, variant, iteration):
                return False
        return True
