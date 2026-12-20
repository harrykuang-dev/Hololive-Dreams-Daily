"""Check the pinned component tree and optionally compare another local Git ref."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / 'upstream/holodori'


def git(*args):
    return subprocess.check_output(['git', '-C', UPSTREAM, *args], text=True, encoding='utf-8', timeout=30).strip()


def check(ref=None):
    lock = json.loads((ROOT / 'dependencies.lock.json').read_text(encoding='utf-8'))['holodori']
    head = git('rev-parse', 'HEAD')
    if head != lock['commit'] or git('status', '--porcelain', '--untracked-files=no'):
        raise ValueError('Unpinned Holodori checkout')
    actual = set(git('ls-tree', '--name-only', 'HEAD:components').splitlines())
    if actual != set(lock['modules']):
        raise ValueError('Component inventory changed')
    for name, module in lock['modules'].items():
        if module != dict(path='components/'+name, commit=head):
            raise ValueError('Stale lock for '+name)
    report = dict(commit=head, modules=sorted(actual))
    if ref:
        target = git('rev-parse', '--verify', '--end-of-options', ref+'^{commit}')
        report.update(target=target, changes=git('diff', '--name-status', head, target, '--',
                      'components', 'holodori', 'requirements*.txt', 'tools', 'LICENSES.md').splitlines())
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--compare')
    print(json.dumps(check(parser.parse_args().compare), indent=2))
