#!/bin/sh
set -eu

python=/tmp/nightshift-venv/bin/python
pip_install() {
    "$python" -m pip install --no-cache-dir "$@"
}

pip_install --upgrade 'pip>=25.1'
if [ -f pyproject.toml ] || [ -f setup.py ] || [ -f setup.cfg ]; then
    pip_install .
fi

metadata() {
    "$python" - "$@" <<'PY'
import sys
import tomllib
from pathlib import Path

path = Path('pyproject.toml')
if path.is_file():
    with path.open('rb') as stream:
        data = tomllib.load(stream)
    if sys.argv[1] == 'extras':
        declared = data.get('project', {}).get('optional-dependencies', {})
        print(','.join(name for name in ('test', 'tests', 'testing') if name in declared))
    else:
        declared = data.get('dependency-groups', {})
        for name in ('test', 'tests', 'testing', 'dev'):
            if name in declared:
                print(name)
PY
}

extras=$(metadata extras)
if [ -n "$extras" ]; then
    pip_install ".[${extras}]"
fi

groups=$(metadata groups)
while IFS= read -r group; do
    if [ -n "$group" ]; then
        pip_install --group "$group"
    fi
done <<EOF_GROUPS
$groups
EOF_GROUPS

for file in requirements.txt requirements-test.txt requirements-tests.txt tests/requirements.txt; do
    if [ -f "$file" ]; then
        pip_install -r "$file"
    fi
done
pip_install pytest pytest-xdist pytest-timeout
