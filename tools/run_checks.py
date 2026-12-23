"""Run the public Windows checks from a Git checkout or source ZIP."""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(name, *argv):
    print('\n== ' + name + ' ==', flush=True)
    subprocess.run(argv, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline', action='store_true', help='use cached Rust dependencies only')
    args = parser.parse_args()
    if (ROOT / '.git').exists():
        run('Git index', sys.executable, '-B', 'tools/check_public.py')
    else:
        print('SKIP: No .git directory in this copy, cannot check the Git index.', flush=True)
    run('Synthetic gunnery tests', sys.executable, '-B', 'tests/test_public_math.py')
    run('Synthetic carrier tests', sys.executable, '-B', 'tests/test_public_air.py')
    run('Compile Windows helpers', 'powershell.exe', '-NoProfile', '-File', 'tools/build_network.ps1')
    options = ['--offline'] if args.offline else []
    run('Rust tests', 'cargo', 'test', '--locked', '--manifest-path', 'server/Cargo.toml', *options)


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except FileNotFoundError as error:
        sys.exit('Required command not found: %s' % (error.filename or str(error)))
