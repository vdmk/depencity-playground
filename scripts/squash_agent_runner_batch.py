"""Squash a reviewed Agent Runner batch on local main."""

import argparse
import subprocess


def git(*args, message=None):
    return subprocess.check_output(
        ['git', *args], input=message, text=True,
    ).rstrip('\n')


def squash(base, summary):
    head = git('rev-parse', '--verify', 'HEAD')
    if git('symbolic-ref', '--quiet', 'HEAD') != 'refs/heads/main':
        raise ValueError('Check out main before squashing.')
    if git('status', '--porcelain', '--untracked-files=no'):
        raise ValueError('Tracked files and the index must be clean.')

    parent = git('rev-parse', '--verify', '--end-of-options', f'{base}^{{commit}}')
    commits = git('rev-list', '--first-parent', '--reverse', f'{parent}..{head}').splitlines()
    if len(commits) < 2 or git('show', '-s', '--format=%P', commits[0]) != parent:
        raise ValueError('BASE must be the commit immediately before a batch of at least two commits.')

    subjects = []
    for commit in commits:
        parents, subject = git('show', '-s', '--format=%P%n%s', commit).split('\n', 1)
        if len(parents.split()) != 1:
            raise ValueError(f'The batch contains a merge commit ({commit[:8]}).')
        prefix = 'auto-refactor: '
        title = subject.removeprefix(prefix)
        if title == subject or not title:
            raise ValueError(f'Unexpected batch commit subject: {subject}')
        subjects.append(title)

    tree = git('rev-parse', f'{head}^{{tree}}')
    bullets = '\n'.join(f'- {subject}' for subject in subjects)
    message = f'autorefactor: {summary}\n\n{bullets}\n'
    commit = git('commit-tree', tree, '-p', parent, '-F', '-', message=message)
    if git('rev-parse', f'{commit}^{{tree}}') != tree:
        raise ValueError('The squash commit tree differs from the reviewed batch.')
    git('update-ref', '-m', 'squash Agent Runner batch', 'refs/heads/main', commit, head)
    return commit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', help='commit immediately before the reviewed batch')
    parser.add_argument('summary', help='summary for the squash commit')
    args = parser.parse_args()
    summary = args.summary.strip()
    if not summary or len(summary.splitlines()) != 1:
        parser.error('summary must be a single nonempty line')
    try:
        commit = squash(args.base, summary)
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')
    print(commit)


if __name__ == '__main__':
    main()
