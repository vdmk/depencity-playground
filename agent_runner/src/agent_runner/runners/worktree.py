"""Shared setup, prompts, and validation for Git worktree workers."""

import json
import shlex
from fractions import Fraction
from threading import Lock

import click

from agent_runner.evaluator import measure_root, metrics_improved
from agent_runner.extractions import candidate_extraction_failures
from agent_runner.git import Git, run_git
from agent_runner.mcp import _docker
from agent_runner.runners.base import Runner


class WorktreeRunner(Runner):
    """Give each worktree worker its own file assignment."""

    def __init__(self, codex, repo, count, task, iterations, run_id, source_files=(), require_unchanged_coverage=False,
                 enforce_extraction_path_limits=False, source_root='.', improvement_metrics=()):
        super().__init__(codex, repo, count, task, iterations)
        self.git = Git(repo, run_id)
        self.require_unchanged_coverage = require_unchanged_coverage
        self.enforce_extraction_path_limits = enforce_extraction_path_limits
        self.source_root = source_root
        self.improvement_metrics = improvement_metrics
        self.before_metrics = {}
        self.attempts = []
        self.attempt_lock = Lock()
        self.baseline_coverage = None
        source_count = len(source_files)
        self.file_assignments = {
            f'agent-{index + 1:02d}': source_files[index::count] or [source_files[index % source_count]]
            for index in range(count)
        } if source_files else {}

    def run(self):
        if self.require_unchanged_coverage:
            self.baseline_coverage = self.measure_coverage(self.repo, 'baseline')
        return super().run()

    def run_iteration(self, name, iteration, work_dir):
        if self.improvement_metrics:
            self.before_metrics[name] = measure_root(work_dir, work_dir / self.source_root)
        return super().run_iteration(name, iteration, work_dir)

    def finish_attempt(self, name, iteration, branch, result):
        status, reason = self.commit_candidate(name, iteration, branch, result.short_summary)
        record = {
            'worker': name, 'iteration': iteration, 'files': self.file_assignments.get(name, []),
            'status': status, 'report': result.report, 'reason': reason,
        }
        with self.attempt_lock, (self.codex.log_dir / 'attempts.jsonl').open('a') as ledger:
            ledger.write(json.dumps(record) + '\n')
            self.attempts.append(record)
        if status == 'rejected':
            branch.discard_candidate()

    def worker_prompt(self, name):
        assigned = self.file_assignments.get(name)
        assigned_files = set(assigned or ())
        prompt = self.task
        with self.attempt_lock:
            previous = [record for record in self.attempts
                        if (record['worker'] == name or assigned_files.intersection(record['files'])) and
                        record['status'] != 'accepted']
        if previous:
            prompt += (' Choose an untried scope in your assignment before retrying a recorded attempt. '
                       'If all scopes have been tried, use the recorded reasons to choose a different approach. '
                       'Prior attempts: ' + json.dumps(previous))
        if assigned:
            prompt += f' Refactor only these source files, in order: {", ".join(assigned)}.'
        return prompt

    def commit_candidate(self, name, iteration, branch, summary):
        return self._candidate_rejection(name, iteration, branch) or (
            ('accepted', '') if branch.commit(summary) else ('no_change', '')
        )

    def _candidate_rejection(self, name, iteration, branch):
        label = f'{name}.{iteration}'
        workspace = branch.work_dir
        if self.improvement_metrics:
            before = self.before_metrics.pop(name)
            if not run_git(workspace, 'status', '--porcelain'):
                return 'no_change', ''
            after = measure_root(workspace, workspace / self.source_root)
            if not metrics_improved(self.improvement_metrics, before, after):
                reason = f'Metrics did not improve ({", ".join(f"{key}: {before[key]} -> {after[key]}" for key in self.improvement_metrics)}).'
                click.echo(f'{label}: rejected candidate: {reason}')
                return 'rejected', reason
        if self.enforce_extraction_path_limits:
            failures = list(candidate_extraction_failures(workspace))
            for failure in failures:
                click.echo(f'{label}: rejected extraction: {failure}')
            if failures:
                return 'rejected', '\n'.join(failures)
        if (self.baseline_coverage is not None and
                self.measure_coverage(workspace, label) != self.baseline_coverage):
            click.echo(f'{label}: rejected candidate: coverage changed from baseline')
            return 'rejected', 'Coverage changed from baseline.'
        return None

    def measure_coverage(self, workspace, label):
        report = '/tmp/agent-runner-coverage.json'
        command = shlex.join([
            'sh', '-c', f'"$@" && cat {report}', 'coverage-check',
            'env', 'COVERAGE_FILE=/tmp/.coverage', 'pytest', '-q', 'agent_runner/tests',
            '-p', 'no:cacheprovider', '--import-mode=importlib', '-n', '2',
            '--cov=agent_runner/src/agent_runner',
            '--cov-branch', f'--cov-report=json:{report}',
        ])
        result = json.loads(_docker(
            '.', workspace, self.codex.build_root,
            self.codex.build_root / self.codex.dockerfile, command,
        ))
        log = self.codex.log_dir / f'{label}.coverage.log'
        return self._coverage_result(result, log, label)

    def _coverage_result(self, result, log, label):
        output = result['output']
        log.write_text(output)
        returncode = result['returncode']
        if returncode != 0:
            if returncode == 1 and label != 'baseline':
                return None
            raise click.ClickException(f'{label}: coverage check failed; see {log}')
        return self._coverage_fractions(output)

    def _coverage_fractions(self, output):
        totals = json.loads(output.splitlines()[-1])['totals']
        return (
            Fraction(totals['missing_lines'], totals['num_statements'] or 1),
            Fraction(totals['missing_branches'], totals['num_branches'] or 1),
        )
