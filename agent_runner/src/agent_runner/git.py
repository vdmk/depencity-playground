"""Manage temporary worktrees while preserving their branches."""

import subprocess
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

import click


BRANCH_PREFIX = 'codex-batch'


class Branch:
    """An isolated working directory that can commit its changes."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir

    def discard_candidate(self):
        """Restore the isolated worker checkout to its latest accepted commit."""
        run_git(self.work_dir, 'restore', '--source=HEAD', '--staged', '--worktree', '--', '.')
        run_git(self.work_dir, 'clean', '-fdx', '--', '.')

    def commit(self, message: str):
        status = run_git(self.work_dir, 'status', '--porcelain')
        if not status:
            return False
        run_git(self.work_dir, 'add', '--all')
        message = 'auto-refactor: ' + message.partition('\n')[0]
        run_git(self.work_dir, 'commit', '-m', message)
        click.echo(f'Committed changes: {message}')
        return True

class Git:
    """Create temporary worktrees and preserve branches and uncommitted edits."""

    def __init__(self, repo: Path, run_id: str) -> None:
        if run_git(repo, 'status', '--porcelain'):
            raise ValueError('repository must be clean so all agents start from the same commit')
        self.repo = repo
        self.root = repo / '.worktrees' / BRANCH_PREFIX / run_id
        self.base = run_git(repo, 'rev-parse', 'HEAD')
        self.base_ref = run_git(repo, 'rev-parse', '--symbolic-full-name', 'HEAD')
        self.lock = Lock()

    @contextmanager
    def create_workspace_branch(self, name, iteration):
        workspace = self._create_workspace(name, iteration)
        try:
            yield Branch(workspace)
        finally:
            self._finish_workspace(workspace)

    def _create_workspace(self, name, iteration):
        base = self.base
        if iteration > 1 and self.base_ref != 'HEAD':
            base = run_git(self.repo, 'rev-parse', self.base_ref)
        with self.lock:
            return create_worktree(self.repo, self.root, name, iteration, base)

    def _finish_workspace(self, workspace):
        dirty = run_git(workspace, 'status', '--porcelain')
        if dirty:
            click.echo(f'Preserving worktree with uncommitted changes: {workspace}')
            raise OSError(f'uncommitted changes; preserving worktree: {workspace}')
        with self.lock:
            run_git(self.repo, 'worktree', 'remove', str(workspace))
            click.echo(f'Deleted worktree: {workspace}; branch preserved')


def create_worktree(repo, root, name, iteration, base):
    branch = f'{BRANCH_PREFIX}/{root.name}/{name}/iteration-{iteration}'
    workspace = root / name / f'iteration-{iteration}'
    run_git(repo, 'worktree', 'add', '-b', branch, str(workspace), base)
    click.echo(f'Created worktree: {workspace}; branch={branch} base={base}')
    return workspace


def run_git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ['git', '-C', str(repo), *args], text=True, stderr=subprocess.PIPE,
    ).strip()
