"""Candidate configuration preflight needs only the extracted mcs source tree."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

import release_owner_source


def test_updater_ships_the_shared_core_contracts_once():
    root = Path(__file__).resolve().parents[2]
    manifest = release_owner_source.validate_manifest((root / release_owner_source.MANIFEST_PATH).read_bytes())
    for name in ("backup_config.py", "stamp_contract.py", "projection_version.py"):
        path = "mcs/core/" + name
        files = [row for row in manifest["files"] if Path(row["path"]).name == name]
        assert files == [{"path": path, "mode": "100644",
                          "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest()}]


def test_old_updater_mcs_only_validate_entrance_has_no_outside_runtime_import(tmp_path):
    source = Path(__file__).resolve().parents[2] / "mcs"
    candidate = tmp_path / "candidate" / "mcs"
    shutil.copytree(source, candidate, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    program = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
class RejectOutsideRuntime:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'mcs_standalone', 'hermes_cli', 'gateway', 'discord', 'slack_bolt', 'slack_sdk'}:
            raise AssertionError('mcs-only validate tried outside runtime import: ' + fullname)
sys.meta_path.insert(0, RejectOutsideRuntime())
import _mcs_path
import mcs_setup
import mcs_config
assert mcs_setup.validate_config is mcs_config.validate_config
import stamp_contract
assert Path(stamp_contract.__file__).resolve() == Path(sys.argv[1]).resolve() / 'core/stamp_contract.py'
check_stamps = mcs_config.CONFIG_RULES['stamps'][1]
assert check_stamps({'enabled': False}) is None
assert check_stamps({'enabled': True}) == 'MCSスタンプの設定を確認してください（stamps_identity_required）'
cfg = {'runtime_mode': 'standalone', 'mcs_login_id': 'synthetic-login', 'notify_target': 'local'}
errors, warnings = mcs_setup.validate_config(cfg)
assert isinstance(errors, list) and isinstance(warnings, list)
assert 'service_management' in sys.modules and 'service_contract' in sys.modules
import scheduled_jobs
import service_contract
validator = sys.modules['backup_config']
assert Path(validator.__file__).resolve() == Path(sys.argv[1]).resolve() / 'core/backup_config.py'
assert mcs_config.CONFIG_RULES['backup'][1] is validator.validate_backup_config
backup = {'enabled': True, 'policy': '/synthetic/policy', 'snapshot_dir': '/synthetic/snapshots',
          'verify_interval_s': 60, 'drill_interval_s': 120, 'schedule': '5 6 * * *'}
valid = dict(cfg, backup=backup)
assert mcs_setup.validate_config(valid) == (errors, warnings)
assert scheduled_jobs.configured_cron_jobs(valid)[-1][1:] == (backup['schedule'], 'mcs_offsite.sh')
assert service_contract.service_config_substitutions(valid)['BACKUP_ENABLED'] == '1'
invalid = dict(cfg, backup=dict(backup, schedule='5 6,6 * * *'))
assert mcs_setup.validate_config(invalid) == (['backup: schedule hours must be distinct'] + errors, warnings)
for check in (scheduled_jobs.configured_cron_jobs, service_contract.service_config_substitutions):
    try:
        check(invalid)
    except ValueError as exc:
        assert str(exc) == 'backup_config_invalid'
    else:
        raise AssertionError('invalid backup schedule accepted')
assert not any(name.split('.')[0] == 'mcs_standalone' for name in sys.modules)
"""
    result = subprocess.run([sys.executable, "-I", "-c", program, str(candidate)],
        env={**os.environ, "MCS_ROOT": str(tmp_path / "root"), "MCS_TEST_SANDBOX": "1"},
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
