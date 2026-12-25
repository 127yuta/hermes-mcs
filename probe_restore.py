from pathlib import Path
import os,subprocess,xml.etree.ElementTree as ET
fixture=Path('tests/ops/test_update_homecare_restore.py')
patch='diff --git a/tests/ops/test_update_homecare_restore.py b/tests/ops/test_update_homecare_restore.py\nindex 0ff0a2f91..a594412f5 100644\n--- a/tests/ops/test_update_homecare_restore.py\n+++ b/tests/ops/test_update_homecare_restore.py\n@@ -50,10 +50,12 @@ def _enter(path, *at):\n         db.executemany("INSERT INTO audit_events(at,kind,entity_id) VALUES(?,\'synthetic.note\',1)", [(one,) for one in at])\n \n \n-@pytest.fixture\n-def world(updater, tmp_path, monkeypatch, request):\n-    """v1.1.0 added a home-care migration; one operation predates it and two follow it."""\n-    repo, data = _make_repo(tmp_path)[0], tmp_path / "data"\n+@pytest.fixture(scope="module")\n+def _restore_inputs(tmp_path_factory):\n+    """Prepare the two local revisions and an empty ledger from the earlier revision."""\n+    root = tmp_path_factory.mktemp("homecare-history")\n+    repo, _ = _make_repo(root)\n+    _git(repo, "remote", "remove", "origin")\n     for module in NEW:\n         shutil.copytree(module.migrations, repo / "mcs/homecare" / module.name / "migrations")\n     core = repo / "mcs/homecare/core/migrations"\n@@ -63,13 +65,22 @@ def world(updater, tmp_path, monkeypatch, request):\n     _git(repo, "add", "-A")\n     _git(repo, "commit", "-qm", "before")\n     prev = _git(repo, "rev-parse", "HEAD").stdout.strip()\n-    older = tmp_path / "older"\n-    shutil.copytree(core, older)\n+    ledger = root / "previous.db"\n+    homecare_store.connect(ledger, [replace(module, migrations=core) if module.name == "core" else module\n+                                    for module in NEW]).close()\n     added.write_bytes(body)\n     _git(repo, "add", "-A")\n     _git(repo, "commit", "-qm", "after")\n     head = _git(repo, "rev-parse", "HEAD").stdout.strip()\n+    return repo, ledger, prev, head\n+\n \n+@pytest.fixture\n+def world(updater, tmp_path, monkeypatch, request, _restore_inputs):\n+    """v1.1.0 added a home-care migration; one operation predates it and two follow it."""\n+    source, previous, prev, head = _restore_inputs\n+    repo = shutil.copytree(source, tmp_path / "repo")\n+    data = tmp_path / "data"\n     ledger = data / "homecare.db"\n     for name, value in (("HOME", tmp_path), ("BACKUP_DIR", data / "backups"), ("HOMECARE_DB", ledger),\n                         ("HOMECARE_FILES_DIR", data / "homecare_files"),\n@@ -77,8 +88,7 @@ def world(updater, tmp_path, monkeypatch, request):\n         monkeypatch.setattr(local_backup, name, str(value))\n     usage = shutil.disk_usage(tmp_path)\n     monkeypatch.setattr(local_backup.shutil, "disk_usage", lambda _: type(usage)(usage.total, usage.used, 16 * 1024**3))\n-    homecare_store.connect(ledger, [replace(module, migrations=older) if module.name == "core" else module\n-                                    for module in NEW]).close()\n+    shutil.copy2(previous, ledger)\n     _enter(ledger, 100.0)\n     if getattr(request, "param", None) == "recording":\n         with closing(sqlite3.connect(ledger)) as db, db:\n'
target='test_the_ledger_goes_back_with_the_program_and_the_replaced_one_is_kept'
module=Path('mcs/ops/update/update_homecare.py')
original=module.read_text()
old='        replace(copy["path"], copy["sha256"], before_replace, database=path, prepare_homecare=prepare)'
assert original.count(old)==1
def run(label,mutate=False):
    module.write_text(original.replace(old,'        pass  # synthetic regression: failed to copy the earlier ledger') if mutate else original)
    xml=Path(os.environ['RUNNER_TEMP'])/(label+'.xml')
    p=subprocess.run(['sh','scripts/run_tests.sh',str(fixture)+('::'+target if mutate else ''),'--tb=short','--junitxml='+str(xml)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    cases=list(ET.parse(xml).iter('testcase'))
    failed=[c.get('name')for c in cases if c.find('failure')is not None]
    errors=[c.get('name')for c in cases if c.find('error')is not None or c.find('skipped')is not None]
    print('RESULT',label,len(cases),'duration',sum(float(c.get('time'))for c in cases),'failed',failed[:5],'errors',errors[:5],flush=True)
    assert p.returncode==int(mutate) and not errors and failed==([target] if mutate else [])
    return sorted(c.get('name')for c in cases)
try:
    after=run('updated')
    run('updated-fault',True)
    subprocess.run(['git','apply','--reverse','-'],input=patch,text=True,check=True)
    before=run('original')
    run('original-fault',True)
    assert before==after and len(after)>=69
    print('PASS matching restoration cases + injected regression')
finally:
    module.write_text(original)
