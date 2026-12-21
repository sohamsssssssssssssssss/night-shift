import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize('power,override,allowed', [
    ('Battery Power', '0', False), ('Battery Power', '1', True), ('AC Power', '0', True),
])
def test_mac_power_check(tmp_path, power, override, allowed):
    scripts, commands = tmp_path / 'scripts', tmp_path / 'bin'
    scripts.mkdir()
    commands.mkdir()
    (tmp_path / 'runs').mkdir()
    script = scripts / 'night.sh'
    shutil.copyfile(Path(__file__).resolve().parents[1] / 'scripts/night.sh', script)
    stubs = {'uname': 'echo Darwin', 'pmset': f'echo "Now drawing from \'{power}\'"',
             'caffeinate': 'exit 0'}
    for name, command in stubs.items():
        stub = commands / name
        stub.write_text(f'#!/bin/sh\n{command}\n')
        stub.chmod(0o755)
    env = dict(os.environ, PATH=f'{commands}:{os.environ["PATH"]}', NIGHTSHIFT_ALLOW_BATTERY=override)
    result = subprocess.run(['/bin/bash', str(script)], env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == (0 if allowed else 1)
    assert ('Plug in the charger and keep the lid open' in result.stderr) is not allowed
    assert bool(list((tmp_path / 'runs').iterdir())) is allowed
