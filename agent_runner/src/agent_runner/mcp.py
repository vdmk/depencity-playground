"""MCP tools for Docker testing and dependency graph inspection."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import click
from depencity import build_target, to_dot
from fastmcp import Context, FastMCP
from fastmcp.server.lifespan import lifespan

from agent_runner.docker import (
    DEFAULT_BUILD_IMAGE,
    docker_build_command,
    docker_command,
    docker_daemon_unavailable,
    run_docker,
)
from agent_runner.utils import acquire_file_semaphore


MAX_CONCURRENT_DOCKER_CHECKS = 6


@click.command(name='agent-runner-mcp')
@click.option('--workspace', type=click.Path(path_type=Path), default='.', show_default=True)
@click.option('--build-root', type=click.Path(path_type=Path), required=True)
@click.option('--dockerfile', type=click.Path(path_type=Path), required=True)
@click.option('--image', default=DEFAULT_BUILD_IMAGE, show_default=True)
def main(
    workspace: Path,
    build_root: Path,
    dockerfile: Path,
    image: str,
) -> None:
    workspace_root = workspace.resolve()
    build_root = build_root.resolve()
    dockerfile = _resolve_dockerfile(build_root, dockerfile)
    create_server(workspace_root, build_root, dockerfile, image).run()


def _resolve_dockerfile(build_root: Path, dockerfile: Path) -> Path:
    try:
        resolved = _inside(build_root, dockerfile)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    if resolved.is_file():
        return resolved
    raise click.ClickException(f'Dockerfile does not exist: {resolved}')


def create_server(
    workspace_root: Path,
    build_root: Path,
    dockerfile: Path,
    image: str = DEFAULT_BUILD_IMAGE,
) -> FastMCP:
    @lifespan
    async def app_lifespan(_server):
        yield {
            'workspace_root': workspace_root,
            'build_root': build_root,
            'dockerfile': dockerfile,
            'image': image,
        }

    mcp = FastMCP('agent-runner', lifespan=app_lifespan)
    mcp.tool(docker)
    mcp.tool(graph_dot)
    return mcp


async def docker(
    ctx: Context,
    path: str,
    command: str | None = None,
) -> str:
    return await asyncio.to_thread(
        _docker,
        path,
        command=command,
        **ctx.lifespan_context,
    )


async def graph_dot(ctx: Context, path: str) -> str:
    """Return a workspace Python file's Depencity dependency graph as DOT."""
    target = _inside(ctx.lifespan_context['workspace_root'], path)
    if target.suffix == '.py' and target.is_file():
        return await asyncio.to_thread(_build_dot, target)
    raise ValueError(f'path must point to a Python file: {path}')


def _build_dot(target: Path) -> str:
    return to_dot(build_target(target))


def _docker(
    path: str,
    workspace_root: Path,
    build_root: Path,
    dockerfile: Path,
    command: str | None = None,
    image: str = DEFAULT_BUILD_IMAGE,
) -> str:
    result = _run_docker_check(
        path,
        workspace_root,
        build_root,
        dockerfile,
        command,
        image,
    )
    return json.dumps({
        'returncode': result.returncode,
        'output': result.stdout,
    }, sort_keys=True)


def _run_docker_check(
    path: str,
    workspace_root: Path,
    build_root: Path,
    dockerfile: Path,
    command: str | None,
    image: str,
) -> subprocess.CompletedProcess[str]:
    target = _inside(workspace_root, path)
    executable = _docker_executable()
    with acquire_file_semaphore('depencity-docker-checks', MAX_CONCURRENT_DOCKER_CHECKS):
        _build_docker_image(build_root, dockerfile, image, executable)
        return _run_docker(
            docker_command(target, workspace_root, image, command, executable),
            workspace_root,
            'Docker test',
        )


def _docker_executable() -> str:
    executable = shutil.which('docker') or str(Path.home() / '.docker' / 'bin' / 'docker')
    if not Path(executable).exists():
        raise RuntimeError('Docker executable not found on PATH or in ~/.docker/bin')
    return executable


def _build_docker_image(
    build_root: Path,
    dockerfile: Path,
    image: str,
    executable: str,
) -> None:
    build = _run_docker(
        docker_build_command(build_root, dockerfile, image, executable),
        build_root,
        'Docker image build',
    )
    _raise_if_docker_build_failed(build)


def _raise_if_docker_build_failed(build: subprocess.CompletedProcess[str]) -> None:
    if build.returncode != 0:
        raise RuntimeError(f'Docker image build failed: {build.stdout.strip()}')


def _run_docker(
    command_args: list[str],
    workspace: Path,
    operation: str,
) -> subprocess.CompletedProcess[str]:
    try:
        result = run_docker(command_args, workspace)
    except OSError as error:
        raise RuntimeError(f'{operation} could not start: {error}') from error
    _raise_if_docker_daemon_unavailable(result)
    return result


def _raise_if_docker_daemon_unavailable(result: subprocess.CompletedProcess[str]) -> None:
    output = result.stdout
    if result.returncode != 0 and docker_daemon_unavailable(output):
        raise RuntimeError(f'Docker daemon is unavailable: {output.strip()}')


def _inside(root: Path, value: str | Path) -> Path:
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f'path must be inside workspace: {root}')
    return path
