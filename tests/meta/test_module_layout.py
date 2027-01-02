"""Fresh imports use this checkout and retain clinical behavior in either import order."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from ci import import_graph

ROOT = Path(__file__).resolve().parents[2]
MODULES = {
    'backup_config': 'core/backup_config.py',
    'stamp_contract': 'core/stamp_contract.py',
    'projection_version': 'core/projection_version.py',
    'patient_context_artifacts': 'core/patient_context_artifacts.py',
    'anthropic_client': 'llm/providers/anthropic_client.py',
    'openai_client': 'llm/providers/openai_client.py',
    'cloud_client': 'llm/transport/cloud_client.py',
    'local_llm': 'llm/transport/local_llm.py',
    'llm_retry': 'llm/transport/llm_retry.py',
    'llm_admission': 'llm/admission/llm_admission.py',
    'llm_availability': 'llm/admission/llm_availability.py',
    'cloud_send_admission': 'llm/admission/cloud_send_admission.py',
    'extract': 'extract/rules/extract.py',
    'extract_llm': 'extract/llm/extract_llm.py',
    'clinical_values': 'extract/clinical/clinical_values.py',
    'clinical_chunking': 'extract/clinical/clinical_chunking.py',
    'semantic_quantities': 'extract/clinical/semantic_quantities.py',
    'patient_context': 'patients/patient_context.py',
    'patient_context_refresh': 'patients/patient_context_refresh.py',
    'patient_context_projection': 'patients/patient_context_projection.py',
    'patient_context_selection': 'patients/patient_context_selection.py',
    'extraction_context': 'extract/llm/extraction_context.py',
    'semantic_publication': 'semantic/semantic_publication.py',
    'semantic_conversion': 'semantic/semantic_conversion.py',
    'rollup': 'patients/rollup.py',
    'drug_map': 'medications/drug_map.py',
    'drug_alias': 'medications/drug_alias.py',
    'c1_contract': 'export/c1_contract.py',
    'c1_receiver': 'export/c1_receiver.py',
    'snapshot_evidence': 'core/snapshot_evidence.py',
    'history_walk': 'core/history_walk.py',
    'notify_outbox_contract': 'core/notify_outbox_contract.py',
    'release_auto_ids': 'ops/update/release_auto_ids.py',
    'semantic_snapshot_contract': 'semantic/eval/semantic_snapshot_contract.py',
    'mcs_signals': 'signals/mcs_signals.py',
    'present_slack': 'notify/presentation/present_slack.py',
    'present_discord': 'notify/presentation/present_discord.py',
    'present_lineworks': 'notify/presentation/present_lineworks.py',
}


def test_extracted_shared_contracts_do_not_reintroduce_forbidden_imports():
    pairs = {
        ROOT / 'mcs/ops/diagnostics/attachment_audit.py': 'mcs_repair',
        ROOT / 'mcs/semantic/eval/semantic_snapshot_blind.py': 'semantic_snapshot',
        ROOT / 'mcs/llm/cloud_backlog_codes.py': 'patient_context_schedule',
        ROOT / 'mcs/homecare/core/homecare_visits.py': 'homecare_absences',
    }
    for path, forbidden in pairs.items():
        tree = ast.parse(path.read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split('.')[0])
        assert forbidden not in imported


def test_queue_module_does_not_own_generic_validation_primitives():
    generic = {'canonical', 'payload_hash', 'positive', 'valid_text', 'valid_uuid'}
    offenders = []
    source_roots = ('mcs', 'adapters', 'hermes_plugin', 'lineworks_adapter',
                    'mcs_standalone', 'integration', 'scripts', 'deployment')
    paths = [path for source_root in source_roots
             for path in (ROOT / source_root).rglob('*.py')]
    for path in paths:
        tree = ast.parse(path.read_text())
        aliases = {'mcs_requests'}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                aliases.update(alias.asname or alias.name for alias in node.names
                               if alias.name == 'mcs_requests')
        # human_commands receives the queue module through adapters.common.mcs_api.modules().
        owners = aliases | ({'requests'} if path == ROOT / 'adapters/common/human_commands.py' else set())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == 'mcs_requests':
                hit = {alias.name for alias in node.names} & generic
                if hit:
                    offenders.append(f'{path.relative_to(ROOT)}:{node.lineno}: {sorted(hit)}')
            elif (isinstance(node, ast.Attribute) and node.attr in generic
                    and isinstance(node.value, ast.Name) and node.value.id in owners):
                offenders.append(f'{path.relative_to(ROOT)}:{node.lineno}: {node.attr}')
    assert offenders == []


# Why each upward import exists (docs/development/REPOSITORY_STRUCTURE.md, 「coreから上位の領域へのimport」):
# intended = core runs a cross-area step and asks the owning area for its rule; compat = kept only for an
# existing entry point; violation = a shared reader of core depends on how a feature area interprets data.
UPWARD_KINDS = {'intended', 'compat', 'violation'}
CORE_UPWARD_IMPORTS = {
    # Pruning asks the owner of each usage record which rows may go.
    'history_retention': {'cloud_usage_accounting': 'intended', 'semantic_runtime': 'intended'},
    # Verifying a lost dependency re-reads the patient-context and semantic interpretation.
    'inference_dependency_loss': {'patient_context_plan': 'violation', 'patient_context_projection': 'violation',
                                  'semantic_audit': 'violation', 'semantic_runtime': 'violation'},
    # Saving a post updates the dependent OCR and intake records in the ledger's own transaction.
    'ledger_capture': {'attachment_ocr': 'intended', 'semantic_intake_unstored': 'intended'},
    # Seeding semantic work applies the hold, notice and summary rules in the ledger's own transaction.
    'ledger_semantic_sources': {'semantic_intake_hold': 'intended', 'semantic_notice': 'intended',
                                'semantic_runtime': 'intended', 'semantic_summary_chunks': 'intended'},
    # The shared observation reader takes its thresholds from the signals area.
    'message_observations': {'signal_policy': 'violation'},
    # A backup verifies the home-care database and leaves the same free disk space as LLM admission.
    'local_backup': {'homecare_store': 'intended', 'llm_availability': 'intended'},
    # Cleanup asks OCR which downloaded payloads it still needs.
    'maintenance': {'attachment_ocr': 'intended'},
    # Configuration validation collects each area's own check in one place.
    'mcs_config': {'attachment_ocr': 'intended', 'cloud_policy': 'intended',
                   'drug_map': 'intended', 'notify_digest': 'intended', 'notify_urgent': 'intended',
                   'semantic_policy': 'intended', 'upgrade_scope': 'intended'},
    # The shared queries build patient context, OCR and semantic summaries with the feature areas' rules.
    'mcs_queries': {'attachment_extraction': 'violation', 'attachment_observation_seeds': 'violation',
                    'attachment_ocr': 'violation', 'extract_llm': 'violation', 'extract_quality': 'violation',
                    'patient_context': 'violation', 'patient_context_plan': 'violation',
                    'patient_context_projection': 'violation', 'semantic_policy': 'violation',
                    'semantic_send_gate': 'violation', 'semantic_store': 'violation',
                    'semantic_transport': 'violation'},
    # The common config loader keeps its old entry point via the dedicated upper-layer provider config loader (#1296).
    'mcs_util': {'provider_config_loader': 'compat'},
    # The source key of an attachment depends on which OCR result is current.
    'original_source_keys': {'attachment_ocr': 'violation'},
    # The artifact reader checks the plan, scan, cloud and semantic evidence itself.
    'patient_context_artifacts': {'clinical_chunking': 'violation', 'cloud_inference': 'violation',
                                  'cloud_policy': 'violation', 'patient_context_plan': 'violation',
                                  'patient_context_scan': 'violation', 'provider_registry': 'violation',
                                  'semantic_audit': 'violation', 'semantic_runtime': 'violation'},
    # Provider settings use each area's limits and defaults.
    'provider_settings_model': {'llm_retry': 'intended', 'provider_registry': 'intended',
                                'semantic_runtime': 'intended'},
    # Writing provider settings uses the cloud policy's initial budgets and blocking checks.
    'provider_settings_write': {'cloud_policy': 'intended'},
    # The update and recovery boundary measures the release tree with the updater's rule.
    'quarantine_bootstrap': {'release_quarantine': 'intended'},
    # Startup tenant binding asks the patient-context area whether pre-setup housekeeping artifacts are empty.
    'tenant_database': {'patient_context_schedule': 'intended', 'patient_context_status': 'intended'},
    # The writer lock checks the holder's process and the restore hold before anything writes.
    'writer_lock': {'environment_diagnostics': 'intended', 'notify_spool': 'intended'},
}


def _upward_import_problems(actual, classified):
    """Upward imports missing from the classification, entries no longer imported, and unknown kinds."""
    found = {(module, name) for module, names in actual.items() for name in names}
    kinds = {(module, name): kind for module, names in classified.items() for name, kind in names.items()}
    return sorted([f'{module} -> {name}: unclassified' for module, name in found - kinds.keys()]
                  + [f'{module} -> {name}: no longer imported' for module, name in kinds.keys() - found]
                  + [f'{module} -> {name}: unknown kind {kind!r}' for (module, name), kind in kinds.items()
                     if kind not in UPWARD_KINDS])


def test_upward_import_check_reports_new_stale_and_unclassified_imports():
    actual = {'a': {'x', 'y'}, 'b': {'z'}}
    assert _upward_import_problems(actual, {'a': {'x': 'intended', 'y': 'compat'}, 'b': {'z': 'violation'}}) == []
    assert _upward_import_problems(actual, {'a': {'x': 'intended', 'y': None, 'w': 'compat'}, 'b': {'z': 'other'}}) == [
        'a -> w: no longer imported', 'a -> y: unknown kind None', "b -> z: unknown kind 'other'"]
    assert _upward_import_problems(actual, {'a': {'x': 'intended', 'y': 'compat'}}) == ['b -> z: unclassified']


@pytest.fixture(scope='module')
def module_imports():
    package = ROOT / 'mcs'
    modules = import_graph.find_modules(package)
    edges = import_graph.build_edges(package, modules)
    areas = {name: path.relative_to(package).parts[0] for name, path in modules.items()
             if path.parent != package}
    return areas, edges


def test_core_does_not_gain_new_upward_feature_imports(module_imports):
    areas, edges = module_imports
    actual = {}
    for source, target in set().union(*edges.values()):
        if areas.get(source) == 'core' and target in areas and areas[target] != 'core':
            actual.setdefault(source, set()).add(target)
    assert _upward_import_problems(actual, CORE_UPWARD_IMPORTS) == []
    # Adding a classification alone must not expand the budget or pull deferred work into startup.
    upward = {(source, target) for source, targets in actual.items() for target in targets}
    assert len(upward) <= 54
    assert len(upward & edges['top_level']) <= 7


def test_patient_context_artifact_consumers_by_area(module_imports):
    """Keep the placement decision in REPOSITORY_STRUCTURE.md in sync with direct imports."""
    areas, edges = module_imports
    consumers = {}
    for source, target in set().union(*edges.values()):
        if target == 'patient_context_artifacts':
            consumers.setdefault(areas[source], set()).add(source)
    assert consumers == {
        'core': {'history_retention', 'inference_baseline', 'inference_dependency_loss',
                 'mcs_queries', 'patient_context_scan_snapshot'},
        'patients': {'patient_context_quality_controller', 'patient_context_quality_receipts',
                     'patient_context_refresh_readiness', 'patient_context_refresh_save',
                     'patient_context_refresh_sources', 'patient_context_refresh_state',
                     'patient_context_refresh_work', 'patient_context_reset', 'patient_context_status'},
        'llm': {'cloud_usage_tally'},
        'semantic': {'semantic_usage_receipts'},
        'extract': {'extract_llm_source_contract', 'extract_llm'},  # digest and compatibility export
    }


def _import_time_modules(body):
    """The modules a module body imports while it loads: not inside a function, nor for type checking only."""
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if isinstance(node, ast.Import):
            yield from (alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module.split('.')[0]
        elif isinstance(node, ast.If) and 'TYPE_CHECKING' in ast.unparse(node.test):
            yield from _import_time_modules(node.orelse)
        else:
            yield from _import_time_modules([child for child in ast.iter_child_nodes(node)
                                             if isinstance(child, ast.stmt | ast.ExceptHandler | ast.match_case)])


def _import_cycles(sources):
    """Groups of modules that reach each other through import-time imports."""
    graph = {name: set(_import_time_modules(ast.parse(source).body)) & (sources.keys() - {name})
             for name, source in sources.items()}

    def reached(start):
        seen, pending = set(), list(graph[start])
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                pending.extend(graph[name])
        return seen

    reach = {name: reached(name) for name in graph}
    return {frozenset(other for other in reach[name] if name in reach[other])
            for name in graph if name in reach[name]}


def test_import_cycles_ignore_deferred_and_typing_imports():
    assert _import_cycles({
        'a': 'import b', 'b': 'try:\n    from c import x\nexcept ImportError:\n    x = None', 'c': 'import a',
        'd': 'import e', 'e': 'def f():\n    import d',
        'g': 'import h', 'h': 'from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import g',
        'i': 'import a',
    }) == {frozenset({'a', 'b', 'c'})}


def test_modules_do_not_gain_import_time_cycles():
    sources = {path.stem: path.read_text() for path in (ROOT / 'mcs').rglob('*.py')
               if path.name not in ('_mcs_path.py', '__init__.py')}
    # The cloud profile now registers its judge with the policy. No reciprocal import is needed.
    assert _import_cycles(sources) == set()


@pytest.mark.parametrize('first', ['extract', 'clinical_values'])
def test_fresh_imports_and_lazy_clinical_calls_use_the_current_layout(tmp_path, first):
    code = f'''
import sys, importlib, json, hashlib
from pathlib import Path
sys.path.insert(0, {str(ROOT / 'mcs')!r})
import _mcs_path
importlib.import_module({first!r})
for name, relative in {MODULES!r}.items():
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve() == Path({str(ROOT / 'mcs')!r}) / relative, name
import config_edit, mcs_util, provider_settings_files
import extraction_predicates, mcs_queries, projection_version, semantic_projection
assert config_edit.ConfigConflict is provider_settings_files.ConfigConflict is mcs_util.ConfigConflict
assert issubclass(config_edit.ConfigConflict, ValueError)
assert (semantic_projection.PROJECTION_VERSION == projection_version.PROJECTION_VERSION
        == mcs_queries.PROJECTION_VERSION == extraction_predicates.PROJECTION_VERSION)
import extract_llm
for source_label, module_name in {{
    "semantic_v4": "semantic_publication",
    "semantic_v4_cohort": "semantic_conversion",
    "patient_state_context": "extraction_context",
    "patient_context_state": "patient_context_projection",
}}.items():
    module = importlib.import_module(module_name)
    assert extract_llm._LOADED_SOURCE_DIGESTS[source_label] == hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    assert module_name not in extract_llm._LOADED_SOURCE_DIGESTS
for name in ("CloudFallback", "CloudBusy", "_CloudProvider", "_current_cloud_settings", "_cloud_settings",
             "_cloud_contract", "_known_cloud_contract", "_cloud_repair_answer_evidence"):
    assert not hasattr(extract_llm, name), name
import clinical_values
assert clinical_values.grounded_vitals('本人P72 家族80', {{'hr':72}}) == {{'hr':72}}
assert clinical_values.patient_current_vitals({{'hr':80}}, '本日ご家族P80') == {{}}
assert clinical_values.patient_current_vitals({{'spo2':2}}, 'SpO2 95% 酸素2L') == {{}}
print(json.dumps({{'ok':True}}))
'''
    result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path,
                            env={**os.environ, 'MCS_ROOT': str(tmp_path / 'data-root')},
                            capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(result.stdout) == {'ok': True}


@pytest.mark.parametrize("isolated", [False, True], ids=["normal", "isolated"])
def test_snapshot_cli_bootstraps_before_extraction_imports_from_other_cwd(tmp_path, isolated):
    args = [sys.executable, "-B", *(["-I"] if isolated else []),
            str(ROOT / "mcs/semantic/eval/semantic_snapshot.py"), "--help"]
    result = subprocess.run(args, cwd=tmp_path,
                            env={**os.environ, "HOME": str(tmp_path / "home"),
                                 "MCS_ROOT": str(tmp_path / "data-root")},
                            capture_output=True, text=True, timeout=30, check=True)
    assert "blind-prepare" in result.stdout and "generate" in result.stdout
    assert "ModuleNotFoundError" not in result.stderr
    assert not (tmp_path / "data-root").exists()
