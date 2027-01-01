"""Check same-module coordinator extractions against the previous commit."""

import os
import subprocess
from pathlib import Path

from depencity import NodeKind, Scope, ScopeKind, build, profile


def candidate_extraction_failures(workspace: Path):
    paths = subprocess.check_output(
        ['git', 'diff', '--no-renames', '--name-only', '-z', '--diff-filter=M',
         'HEAD', '--', '*.py'], cwd=workspace,
    )
    paths = os.fsdecode(paths).split('\0')
    paths.pop()
    for path in paths:
        for failure in extraction_failures(
                subprocess.check_output(['git', 'show', f'HEAD:{path}'], cwd=workspace),
                (workspace / path).read_bytes()):
            yield f'{path}: {failure}'


def extraction_failures(before, after):
    previous = {}
    current = {}
    for scope in build(before).walk_scopes():
        if scope.kind == ScopeKind.FUNCTION:
            previous[scope.path()] = scope
    for scope in build(after).walk_scopes():
        if scope.kind == ScopeKind.FUNCTION:
            current[scope.path()] = scope
    helpers = {current[name] for name in current.keys() - previous.keys()}
    for name in sorted(previous.keys() & current.keys()):
        yield from _caller_extraction_failures(name, previous[name], current[name], helpers)


def _caller_extraction_failures(name, previous, caller, helpers):
    called = set()
    for node in caller.nodes:
        if node.kind != NodeKind.CALL:
            continue
        called.update(node.collect_call_targets()[0])
    before_count = profile(previous).graph__paths__expressions__count
    after_count = profile(caller).graph__paths__expressions__count
    called.intersection_update(helpers)
    for helper in sorted(called, key=Scope.path):
        helper_count = profile(helper).graph__paths__expressions__count
        if (None not in (before_count, after_count, helper_count)
                and after_count + helper_count < before_count
                and helper_count > after_count):
            continue
        yield (f'{name} -> {helper.path()}: source_before={before_count}, '
               f'source_after={after_count}, helper_after={helper_count}')
