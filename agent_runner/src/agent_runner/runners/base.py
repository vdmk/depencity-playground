"""Shared worker scheduling and Codex iteration execution."""

import signal
import subprocess
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed

import click


class Runner(ABC):
    """Schedule workers and execute Codex iterations."""

    def __init__(self, codex, repo, count, task, iterations):
        self.codex = codex
        self.repo = repo
        self.count = count
        self.task = (
            f'{task} Do not commit changes. '
            'For short_summary: One concise imperative commit subject, without prefix or commentary. '
            'Put measurements, tradeoffs and validation results in report. The agent caller will commit as "auto-refactor: {short_summary}".'
        )
        self.iterations = iterations
        self.stopping = False

    def run(self) -> bool:
        previous_handler = signal.signal(signal.SIGINT, self.handle_interrupt)
        try:
            with ThreadPoolExecutor(max_workers=self.count) as workers:
                futures = {}
                for number in range(1, self.count + 1):
                    name = f'agent-{number:02d}'
                    futures[workers.submit(self.run_worker, name)] = name
                successful = self._collect_results(futures)
            click.echo('All current runs stopped; not relaunching agents.' if self.stopping
                       else 'No agents remain; stopping.')
            return successful
        finally:
            signal.signal(signal.SIGINT, previous_handler)

    def handle_interrupt(self, _signum, _frame):
        if self.stopping:
            raise KeyboardInterrupt
        self.stopping = True
        click.echo('Stopping after current runs; press Ctrl+C again to interrupt the runner.')

    @abstractmethod
    def run_worker(self, name):
        """Run the iterations assigned to one worker."""

    def worker_prompt(self, name):
        return self.task

    def run_iteration(self, name, iteration, work_dir):
        run_name = f'{name}.{iteration}'
        click.echo(f'{run_name}: launching')
        result = self.codex.run(run_name, work_dir, self.worker_prompt(name))
        click.echo(f'{run_name}: finished with return code {result.return_code}')
        if result.return_code != 0:
            click.echo(f'{name}: stopped after nonzero exit')
        return result

    def _collect_results(self, futures):
        failures = [self._future_failed(future, futures[future]) for future in as_completed(futures)]
        return not any(failures)

    @staticmethod
    def _future_failed(future, name):
        try:
            result = future.result()
        except (OSError, subprocess.CalledProcessError) as error:
            click.echo(f'{name}: stopped after runner error ({error})')
            return True
        return not result
