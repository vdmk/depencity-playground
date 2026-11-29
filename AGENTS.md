# Repository Guidelines

Run Agent Runner through `uv run` from the repository root so its subprocesses can find `depencity` on `PATH`:

```sh
uv run agent-runner run agent_runner/auto-refactor.toml --workers 20 --iterations 10
```

Before pushing, run Gitleaks from the repository root:

```sh
gitleaks git --redact --log-opts='-m HEAD' .
```

Resolve any findings before pushing. To scan all local refs, replace `HEAD` with `--all`.
