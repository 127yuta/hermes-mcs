"""Keep the pharmacy module's dependencies outside homecare from spreading (#1713)."""
import ast
from collections import Counter
from pathlib import Path
import re

from ci import import_graph

ROOT = Path(__file__).resolve().parents[2]
HOMECARE = ROOT / "mcs/homecare"

# Delete entries as callers switch to module declarations. A removed use must also retire
# its allowance, so another caller cannot reuse it, even within the same file.
ALLOWED = {
    # Installation and defaults, the HTTP registration and its dedicated adapter.
    "mcs/core/mcs_config.py": ["pharmacy"],
    "mcs/core/tenant_database.py": ["pharmacy"] * 2,
    "mcs/ops/local_chat/local_chat_pharmacy_read.py": ["import pharmacy_read_session", "pharmacy"],
    "mcs/ingest/run_derive.py": ["pharmacy_module_disabled"],
    "mcs/notify/notify_assignment.py": ["pharmacy.pharmacist"],
    # Compatibility with the original backup inventories.
    "mcs/ops/backup/backup_evidence.py": [
        "pharmacy", "pharmacy_prescriptions", "pharmacy_prescription_lines",
        "pharmacy_prescription_prep_groups", "pharmacy_prescription_prep_members",
        "pharmacy_prescription_mixes", "pharmacy_adopted_drugs", "pharmacy_supply_adjustments",
        "pharmacy_usage_presets"],
    # Existing summary, role and export keys share the spelling of the module name.
    "mcs/core/summary_schedule.py": ["pharmacy"],
    "mcs/export/export_schema.py": ["pharmacy"],
    "mcs/notify/notify_digest.py": ["pharmacy"],
    "mcs/notify/notify_morning_brief.py": ["pharmacy"] * 2,
    "mcs/notify/notify_patient_summary.py": ["pharmacy_state"],
    "mcs/notify/notify_periodic_summary.py": ["pharmacy"],
    "mcs/ops/brain_export.py": ["pharmacy"] * 2,
    # The compatibility asset manifest names the bundled owner while its files stay owner-neutral.
    "mcs/ops/local_chat/local_chat_assets.py": ["pharmacy"] * 3,
    # The rollup key pharmacy_state is a stored/viewed API name and cannot be renamed in place.
    "mcs/patients/rollup_builder.py": ["pharmacy_state"],
    "mcs/semantic/semantic_llm.py": ["pharmacy"],
    "mcs/semantic/semantic_render.py": ["pharmacy"] * 2,
    "mcs/views/mcs_stats.py": ["pharmacy"],
    "mcs/views/patient_context_view.py": ["pharmacy"] * 3,
    # Lightweight patient-state resolution keeps legacy fingerprints and the bundled declaration
    # outside the homecare import tree; all occupation judgment remains behind those declarations.
    "mcs/patients/patient_context.py": ["pharmacy"],
    "mcs/patients/patient_state_configuration.py": ["pharmacy", "pharmacy", "pharmacy_patient_state"],
}

IDENTIFIER = re.compile(r"^pharmacy\.?$|\bpharmacy(?:_\w*|\.\w+[\w.-]*)|(?:^|(?<=/))pharmacy/[\w.-]*", re.I)


def _references(tree, modules):
    """Find direct imports, module names, qualified codes, API paths and table names in SQL."""
    for _, node in import_graph.iter_imports(tree):
        for name in import_graph.imported_modules(node, modules, {"mcs", "homecare", "ops"}):
            yield f"import {name}"
    docs = {node.value for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or node in docs or not isinstance(node.value, str):
            continue
        # Script and style names are owned by the browser asset manifest.
        if re.fullmatch(r"pharmacy(?:_\w+)?\.(?:css|js)", node.value):
            continue
        yield from IDENTIFIER.findall(node.value)


def test_direct_pharmacy_references_outside_homecare_only_shrink():
    modules = {p.stem: p for p in (HOMECARE / "pharmacy").rglob("*.py")}
    modules.update({p.stem: p for p in (ROOT / "mcs/ops/local_chat").glob("local_chat_pharmacy*.py")})
    # Parse only possible matches, including any future helpers without the module prefix.
    other_names = [name for name in modules if "pharmacy" not in name]
    actual = {}
    for base in ("mcs", "adapters", "mcs_standalone", "lineworks_adapter", "hermes_plugin"):
        for path in (ROOT / base).rglob("*.py"):
            if HOMECARE in path.parents:
                continue
            source = path.read_text(encoding="utf-8")
            if "pharmacy" not in source.lower() and not any(name in source for name in other_names):
                continue
            tree = ast.parse(source, filename=str(path))
            if refs := Counter(_references(tree, modules)):
                actual[path.relative_to(ROOT).as_posix()] = refs
    assert actual == {path: Counter(refs) for path, refs in ALLOWED.items()}


def test_references_include_deferred_imports_and_repeated_codes():
    tree = ast.parse('''
"""pharmacy.internal is just documentation."""
from pharmacy_cues import match_all
def query():
    import pharmacy_api as api
    from mcs.homecare.pharmacy import pharmacy_api
    return "SELECT * FROM pharmacy_visits WHERE kind='pharmacy.daily'", "pharmacy.daily", "/hc/pharmacy/scan"
''')
    assert Counter(_references(tree, {"pharmacy_api": Path("pharmacy_api.py")})) == Counter({
        "import pharmacy_api": 2, "pharmacy_visits": 1, "pharmacy.daily": 2, "pharmacy/scan": 1})
