"""Pure shape validation for the enabled home-care module list.

This small contract is shared by the full configuration validator and lightweight
patient-state resolution. It deliberately does not import the feature catalog,
installation record, routes, screens or migrations.
"""


def module_list(v, default_module):
    """Read the list and report malformed outer blocks. Only an omitted list gets the historical default."""
    if not isinstance(v, dict) or set(v) - {"modules"}:
        return None, "modulesだけを持つJSONオブジェクトを指定してください"
    return v.get("modules", [default_module]), None


def module_list_problem(names):
    """Malformed enabled-module lists, independent of what this installation permits."""
    if not isinstance(names, list) or not names or any(not isinstance(name, str) or not name for name in names):
        return "modules: 有効にするモジュール名の文字列の並びを指定してください"
    if len(set(names)) != len(names):
        return "modules: 同じモジュールを重ねて指定しないでください"
    return None
