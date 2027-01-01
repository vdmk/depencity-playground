"""Independent branches for each worker iteration."""

from agent_runner.runners.worktree import WorktreeRunner


class FreshRunner(WorktreeRunner):
    """Run each iteration in a new branch and temporary worktree."""

    def run_worker(self, name):
        return all(
            self._run_attempt(name, iteration)
            for iteration in range(1, self.iterations + 1)
            if not self.stopping
        )

    def _run_attempt(self, name, iteration):
        with self.git.create_workspace_branch(name, iteration) as branch:
            result = self.run_iteration(name, iteration, branch.work_dir)
            success = result.return_code == 0
            if success:
                self.finish_attempt(name, iteration, branch, result)
        return success
