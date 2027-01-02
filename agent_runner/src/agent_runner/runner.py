"""Run manifest-defined refactoring searches."""

import os
import json
import subprocess
from importlib.metadata import PackageNotFoundError, version
from datetime import datetime, timezone
from pathlib import Path

import click

from agent_runner.cli_utils import cli_errors
from agent_runner.codex import Codex
from agent_runner.manifest import DEFAULT_TASK, load_manifest, latest_record, recorded_settings
from agent_runner.runners.comparison import ComparisonRunner
from agent_runner.runners.evaluated import EvaluatedRunner
from agent_runner.runners.fresh import FreshRunner
from agent_runner.runners.incremental import IncrementalRunner
from agent_runner.runners.in_place import InPlaceRunner


@click.group()
def main() -> None:
    """Run refactoring experiments defined by TOML manifests."""


@main.command()
@click.argument('manifest', type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option('--continue', 'resume', is_flag=True,
              help='Resume the latest run in the manifest log_root; iterations is the total.')
@click.option('--workers', type=click.IntRange(1, 100),
              help='Override agent.workers for workspaces mode.')
@click.option('--iterations', type=click.IntRange(1, 1000),
              help='Override agent.iterations. With --continue, this is the total.')
@cli_errors
def run(manifest: Path, resume: bool, workers: int | None, iterations: int | None) -> None:
    """Run MANIFEST, saving its resolved settings alongside the results."""
    settings = load_manifest(manifest)
    mode = settings['mode']
    if workers is not None:
        if mode != 'workspaces':
            raise click.UsageError('--workers requires workspaces mode')
        settings['workers'] = workers
    if iterations is not None:
        settings['iterations'] = iterations
    _execute_run(settings, resume)


def _execute_run(settings, resume):
    """Resolve run paths, record metadata, and execute the configured runner."""
    base = Path(settings['log_root'])
    mode = settings['mode']
    log_root = _resolve_log_root(settings, base, resume)
    _write_metadata(settings, log_root, resume)
    click.echo(f'Run: {log_root}')
    if not _run_configured(settings, log_root, resume, mode):
        raise click.exceptions.Exit(1)


def _resolve_log_root(settings, base, resume):
    """Find the resumed run directory or create a new one."""
    mode = settings['mode']
    if resume:
        if mode == 'workspaces':
            raise click.UsageError('workspaces mode does not support --continue')
        return _resolve_resumed_log_root(settings, base)
    run_id = datetime.now(timezone.utc).strftime(f'%Y%m%dT%H%M%S%fZ-{os.getpid()}')
    log_root = base / run_id
    log_root.mkdir(parents=True)
    return log_root


def _resolve_resumed_log_root(settings, base):
    """Validate saved settings and return the existing run directory."""
    record = latest_record(base)
    if record is None:
        raise click.ClickException(f'no run to continue under {base}')
    _validate_resumed_settings(settings, load_manifest(record))
    return record.parent


def _validate_resumed_settings(settings, saved):
    """Check that resumed settings match the saved run."""
    iterations = settings['iterations']
    if iterations < saved['iterations']:
        raise click.UsageError('agent.iterations cannot be less than the saved total')
    saved['iterations'] = iterations
    saved.pop('reject_if_not_improved', None)
    if 'reject_if_not_improved' in settings:
        saved['reject_if_not_improved'] = settings['reject_if_not_improved']
    if settings != saved:
        raise click.ClickException('manifest settings differ from the saved run')


def _write_metadata(settings, log_root, resume):
    """Preserve run metadata while replacing its resolved settings."""
    metadata_path = log_root / 'metadata.json'
    metadata = _resolved_metadata(settings, log_root, resume, metadata_path)
    pending = log_root / 'metadata.json.tmp'
    pending.write_text(json.dumps(metadata, indent=2) + '\n')
    pending.replace(metadata_path)


def _resolved_metadata(settings, log_root, resume, metadata_path):
    """Load or initialize metadata and attach the resolved settings."""
    metadata = {}
    if resume and metadata_path.exists():
        metadata = json.loads(metadata_path.read_text())
    if not resume:
        metadata = _initial_metadata(settings)
    metadata['settings'] = recorded_settings(settings, log_root)
    return metadata


def _initial_metadata(settings):
    """Collect the repository and Depencity versions for a new run."""
    commit = subprocess.run(
        ['git', 'rev-parse', 'HEAD'], cwd=settings['repo'],
        capture_output=True, text=True,
    )
    try:
        depencity_version = version('depencity')
    except PackageNotFoundError:
        depencity_version = None
    return {
        'commit_hash': commit.stdout.strip() if commit.returncode == 0 else None,
        'depencity_version': depencity_version,
    }


def _run_configured(settings, log_root, resume, mode) -> bool:
    """Build and execute the runner selected by the resolved settings."""
    if mode == 'evaluated':
        return (_run_comparison if len(settings['variants']) > 1 else _run_evaluated)(
            settings, log_root, resume,
        )
    if mode == 'workspaces':
        return _run_workspaces(settings, log_root)
    return _run_in_place(settings, log_root, resume)


def _run_comparison(settings, log_root, resume):
    """Run each evaluated variant in an isolated workspace."""
    repo = Path(settings['repo'])
    return ComparisonRunner(
        repo, log_root, settings['task'], settings['model'], settings['iterations'],
        Path(settings['target']), settings['metrics'], Path(settings['test_script']), resume,
        settings['reject_if_not_improved'], reasoning_effort=settings['reasoning_effort'],
        variants=settings['variants'], build_root=Path(settings['build_root']),
        dockerfile=settings['dockerfile'],
    ).run()


def _run_evaluated(settings, log_root, resume):
    """Run one evaluated variant in its own workspace."""
    repo = Path(settings['repo'])
    variant = settings['variants'][0]
    directory = log_root / variant
    directory.mkdir(parents=True, exist_ok=True)
    codex = _create_codex(settings, directory)
    return EvaluatedRunner(
        codex, repo, settings['task'], settings['iterations'], Path(settings['target']),
        tuple(settings['metrics']), Path(settings['test_script']), workspace=directory / 'workspace',
        resume=resume,
        reject_if_not_improved=settings['reject_if_not_improved'] in ('all', variant),
    ).run()


def _run_workspaces(settings, log_root):
    """Run concurrent workers in fresh or incremental worktrees."""
    repo = Path(settings['repo'])
    log_root.mkdir(parents=True, exist_ok=True)
    codex = _create_codex(settings, log_root)
    runner_class = FreshRunner if settings['branch_mode'] == 'fresh' else IncrementalRunner
    source_root = settings.get('source_root', '.')
    task = settings['task'] + (
        f' The source directory is {source_root}.'
        if 'source_root' in settings
        else ''
    )
    return runner_class(
        codex, repo, settings['workers'], task, settings['iterations'],
        log_root.name, _source_files(repo, source_root), settings.get('require_unchanged_coverage', False),
        settings.get('enforce_extraction_path_limits', False),
        source_root=source_root,
        improvement_metrics=settings.get('metrics', ()) if settings.get('reject_if_not_improved') else (),
    ).run()


def _source_files(repo, source_root):
    """List Python source files under the configured source root."""
    source_files = []
    for directory, subdirs, files in (repo / source_root).walk():
        subdirs[:] = filter(_include_source_directory, subdirs)
        relative_directory = directory.relative_to(repo)
        source_files.extend(
            (relative_directory / name).as_posix()
            for name in files
            if _is_source_file(name)
        )
    return sorted(source_files)


def _include_source_directory(name):
    return not name.startswith('.') and name not in ('out', 'tests')


def _is_source_file(name):
    """Return whether a file belongs to the source inventory."""
    return (
        name.endswith('.py')
        and not name.startswith(('.', 'test_'))
        and name != '__init__.py'
    )


def _run_in_place(settings, log_root, resume):
    """Run iterations directly in the repository."""
    log_root.mkdir(parents=True, exist_ok=True)
    codex = _create_codex(settings, log_root)
    return InPlaceRunner(codex, Path(settings['repo']), settings['task'], settings['iterations'], resume=resume).run()


def _create_codex(settings, directory):
    """Create a Codex client configured for the selected variant."""
    variants = settings.get('variants', ['depencity'])
    return Codex(
        settings['model'], directory,
        with_depencity=variants != ['plain'], source_root=settings.get('source_root', '.'),
        reasoning_effort=settings['reasoning_effort'],
        build_root=Path(settings['build_root']), dockerfile=settings['dockerfile'],
    )


if __name__ == '__main__':
    main()
