"""承認した表し方を文書の生成に適用する規則の版と、その解決（documents D04, #1114）。

規則は、承認済みの候補を管理者が別の操作で適用したときにだけできる。範囲・文書の種別・key ごとに版を足し、
停止も、前の値へ戻すのも新しい版にする。生成へ渡すのは許可リストの key と型付きの値だけで、文書の必須項目・検査・
提供先・資格・確定の条件には触れない。適用の設定は既定で無効で、無効な間の生成は標準と同じになる。
規則の正本は docs/specs/homecare-document-feedback.md。
"""
from dataclasses import dataclass, field
import json
import time

import homecare_document_adaptations as adaptations
import homecare_records as records
import homecare_settings as settings
from homecare_store import Conflict, audit

APPLY_KEY = "core.documents.apply_adaptations"
LIFETIME = adaptations.RETENTION  # 適用した規則が効く期間。過ぎると標準へ戻り、続けるには適用し直す
_IDENTITY = ("scope", "scope_value", "document_kind", "setting_key")
_SAME = " AND ".join(f"{name}=?" for name in _IDENTITY)
_LATEST = ("SELECT * FROM document_adaptation_rules r WHERE rule_version=(SELECT MAX(rule_version) "
           "FROM document_adaptation_rules WHERE " + " AND ".join(f"{name}=r.{name}" for name in _IDENTITY) + ")")


def _identity(row):
    return tuple(row[name] for name in _IDENTITY)


# ---- 解決 ----

@dataclass(frozen=True)
class Style:
    """1回の生成で使う表し方。values は key → 型付きの値で、標準のままの key は入れない。

    rules は値の元になった規則の [番号, 版]、conflicts は範囲の間で値が食い違い、標準のままにした key。"""
    values: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)
    conflicts: tuple = ()

    def stored(self):
        """束縛に残す形。使った規則も食い違いも無ければ None。"""
        if not self.values and not self.conflicts:
            return None
        return {"values": self.values, "rules": self.rules, "conflicts": list(self.conflicts)}


def _is_applying(db, registry):
    return settings.value(db, registry, APPLY_KEY) is True


def _is_live(row, now):
    return row is not None and row["value_json"] is not None and row["expires_at"] > now


def _in_effect(db, registry, now):
    """今効いている規則の行。適用が無効なら空。

    許可リストに無い key と型の合わない値は捨てる。宣言の形が壊れていれば、文書を作れなくせず、すべて標準にする。"""
    if not _is_applying(db, registry):
        return []
    try:
        declared = adaptations.declarations(registry)
    except ValueError:
        return []
    return [row for row in db.execute(_LATEST + " ORDER BY rule_id")
            if _is_live(row, now) and adaptations.usable(declared, row)]


def _by_key(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row["document_kind"], row["setting_key"]), []).append(row)
    return groups


def _disagree(rows):
    values = [json.loads(row["value_json"]) for row in rows]
    return any(value != values[0] for value in values)


def resolve(db, registry, kind, actor, *, now=None):
    """職員 actor が種別 kind の文書を作るときの表し方。範囲の間に優先順位は無く、値が食い違う key は標準のままにする。"""
    now = time.time() if now is None else now
    rows = _in_effect(db, registry, now)
    if not rows:
        return Style()
    held = adaptations.scopes_of(db, actor)
    mine = [row for row in rows if row["document_kind"] == kind and (row["scope"], row["scope_value"]) in held]
    values, rules, conflicts = {}, {}, []
    for (_kind, key), found in _by_key(mine).items():
        if _disagree(found):
            conflicts.append(key)
            continue
        values[key] = json.loads(found[0]["value_json"])
        rules[key] = [[row["rule_id"], row["rule_version"]] for row in found]
    return Style(values, rules, tuple(sorted(conflicts)))


def still_applies(db, registry, stored, maker, *, now=None):
    """束縛に残した規則（Style.stored）が、どれも今も同じ値で効き、下書きを作った職員 maker に当たるか。

    後から足した別の規則は見ない。"""
    if not stored["values"]:
        return True
    now = time.time() if now is None else now
    current = {_identity(row): row["value_json"] for row in _in_effect(db, registry, now)}
    held = adaptations.scopes_of(db, maker)
    for key, value in stored["values"].items():
        for rule_id, _version in stored["rules"][key]:
            used = db.execute("SELECT * FROM document_adaptation_rules WHERE rule_id=?", (rule_id,)).fetchone()
            text = None if used is None else current.get(_identity(used))
            if text is None or json.loads(text) != value or (used["scope"], used["scope_value"]) not in held:
                return False
    return True


def is_stored(stored):
    """束縛から読んだ値が Style.stored の形をしているか。"""
    if not isinstance(stored, dict) or set(stored) != {"values", "rules", "conflicts"}:
        return False
    values, rules, conflicts = stored["values"], stored["rules"], stored["conflicts"]
    return (isinstance(values, dict) and isinstance(rules, dict) and set(rules) == set(values)
            and isinstance(conflicts, list) and all(isinstance(key, str) for key in conflicts)
            and all(isinstance(refs, list) and refs and all(
                isinstance(ref, list) and len(ref) == 2 and all(type(number) is int for number in ref) for ref in refs)
                for refs in rules.values()))


def described(registry, stored):
    """文書の画面に出す、生成に使った表し方。無効になったモジュールの key は名前を出せないので省く。"""
    try:
        declared = adaptations.declarations(registry)
    except ValueError:
        return []
    shown = []
    for key in sorted({*stored["values"], *stored["conflicts"]} & set(declared)):
        entry, conflict = declared[key], key in stored["conflicts"]
        value = entry["default"] if conflict else stored["values"][key]
        if not adaptations.fits(entry, value):
            continue
        shown.append({"label": entry["label"], "value_label": adaptations.value_label(entry, value), "conflict": conflict,
                      "versions": [version for _rule, version in stored["rules"].get(key, [])]})
    return shown


# ---- 適用・停止・前の版へ戻す ----

def _require_applying(db, registry):
    if not _is_applying(db, registry):
        raise ValueError("module_disabled")


def _latest(db, identity):
    return db.execute(f"SELECT * FROM document_adaptation_rules WHERE {_SAME} ORDER BY rule_version DESC LIMIT 1",
                      identity).fetchone()


def _current(db, rule_id, expected_version):
    """画面が見た規則の行。もう最新の版でなければ version_conflict。"""
    row = db.execute("SELECT * FROM document_adaptation_rules WHERE rule_id=?", (rule_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_same_version({"version": _latest(db, _identity(row))["rule_version"]}, expected_version)
    if row["rule_version"] != expected_version:
        raise Conflict("version_conflict")
    return row


def _earlier(db, row):
    """row より前で、値が違ういちばん新しい版。停止の版は飛ばす。"""
    return db.execute(f"SELECT * FROM document_adaptation_rules WHERE {_SAME} AND rule_version<? "
                      "AND value_json IS NOT NULL AND value_json IS NOT ? ORDER BY rule_version DESC LIMIT 1",
                      (*_identity(row), row["rule_version"], row["value_json"])).fetchone()


def _add(db, verb, identity, before, value_json, *, proposal_id, actor, reason, now, restores=None):
    """新しい版を1行足して監査に残す。before は今の最新の版か None。"""
    version = 1 if before is None else before["rule_version"] + 1
    expires_at = None if value_json is None else now + LIFETIME
    rule_id = db.execute(
        "INSERT INTO document_adaptation_rules(scope,scope_value,document_kind,setting_key,rule_version,value_json,"
        "expires_at,proposal_id,restores,decided_by,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (*identity, version, value_json, expires_at, proposal_id, restores, actor, reason, now)).lastrowid

    def value(text):
        return None if text is None else json.loads(text)

    audit(db, actor, f"document_adaptation.{verb}", rule_id,
          None if before is None else {"rule_id": before["rule_id"], "rule_version": before["rule_version"],
                                       "value": value(before["value_json"])},
          {**dict(zip(_IDENTITY, identity)), "rule_version": version, "value": value(value_json),
           "expires_at": expires_at, "reason": reason})
    return {"rule_id": rule_id, "rule_version": version, "applied": value_json is not None}


def apply_tx(db, registry, proposal_id, *, actor, admin, resident, expected_version, reason, now=None):
    """承認済みの候補を規則にする。expected_version は同じ範囲・種別・key の規則の今の版（無ければ 0）。

    効いている規則があるうちは、値が同じでも違っても重ねて適用しない。違う値へ替えるには、先に停止する。"""
    adaptations.require_manager(db, admin=admin, resident=resident)
    _require_applying(db, registry)
    reason = adaptations.clean_reason(reason)
    now = time.time() if now is None else now
    proposal = db.execute("SELECT * FROM document_adaptation_proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
    if proposal is None:
        raise ValueError("not_found")
    if proposal["status"] != "approved":
        raise Conflict("not_confirmed")
    declared = adaptations.declarations(registry)
    if not adaptations.usable(declared, proposal):
        raise ValueError("module_disabled")
    identity = _identity(proposal)
    before = _latest(db, identity)
    records.require_same_version({"version": 0 if before is None else before["rule_version"]}, expected_version)
    if _is_live(before, now) and adaptations.usable(declared, before):
        raise Conflict("adaptation_in_effect")
    return _add(db, "apply", identity, before, proposal["value_json"], proposal_id=proposal_id, actor=actor,
                reason=reason, now=now)


def stop_tx(db, registry, rule_id, *, actor, admin, resident, expected_version, reason, now=None):
    """規則を止め、標準へ戻す。適用の設定やモジュールが無効でも止められる。"""
    adaptations.require_manager(db, admin=admin, resident=resident)
    reason = adaptations.clean_reason(reason)
    now = time.time() if now is None else now
    row = _current(db, rule_id, expected_version)
    if not _is_live(row, now):
        raise Conflict("already_ended")
    return _add(db, "stop", _identity(row), row, None, proposal_id=row["proposal_id"], actor=actor, reason=reason, now=now)


def rollback_tx(db, registry, rule_id, *, actor, admin, resident, expected_version, reason, now=None):
    """前の違う値へ戻す。前の行は直さず、その値を持つ新しい版を足す。"""
    adaptations.require_manager(db, admin=admin, resident=resident)
    _require_applying(db, registry)
    reason = adaptations.clean_reason(reason)
    now = time.time() if now is None else now
    row = _current(db, rule_id, expected_version)
    earlier = _earlier(db, row)
    if earlier is None:
        raise ValueError("not_found")
    if not adaptations.usable(adaptations.declarations(registry), earlier):
        raise ValueError("module_disabled")
    return _add(db, "rollback", _identity(row), row, earlier["value_json"], proposal_id=earlier["proposal_id"],
                actor=actor, reason=reason, now=now, restores=earlier["rule_id"])


# ---- 読取り ----

def _conflicting(db, rows):
    """在籍する職員の誰かに、同じ種別・key で違う値が同時に当たる規則の番号。"""
    found = set()
    for staff in db.execute("SELECT staff_id FROM staff WHERE active=1").fetchall():
        held = adaptations.scopes_of(db, staff["staff_id"])
        for group in _by_key(row for row in rows if (row["scope"], row["scope_value"]) in held).values():
            if _disagree(group):
                found.update(row["rule_id"] for row in group)
    return found


def _unavailable(db, registry, row, entry):
    """今の許可リストに合わない規則の表示。値の表示名は宣言に無いので出さない。entry は key の宣言か None。"""
    return {**{name: row[name] for name in ("rule_id", "rule_version", "expires_at")}, "state": "unavailable",
            "scope_label": adaptations.scope_label(db, registry, row),
            "label": "今は使えない表し方" if entry is None else entry["label"],
            "document_label": registry.drafters.get(row["document_kind"], "文書"), "value_label": None,
            "default_label": None if entry is None else adaptations.value_label(entry, entry["default"]),
            "earlier_label": None}


def page(db, registry, *, now=None):
    """設定の画面に出す候補と規則。候補は adaptations.page に、適用できるかと、同じ範囲の違う値の有無を足す。"""
    now = time.time() if now is None else now
    shown, declared = adaptations.page(db, registry, now=now), adaptations.declarations(registry)
    latest = {_identity(row): row for row in db.execute(_LATEST + " ORDER BY rule_id DESC")}
    live = {identity: row for identity, row in latest.items() if _is_live(row, now) and adaptations.usable(declared, row)}
    conflicts = _conflicting(db, list(live.values()))
    approved = {row["proposal_id"]: row for row in db.execute(
        "SELECT * FROM document_adaptation_proposals WHERE status='approved'") if adaptations.usable(declared, row)}
    for item in shown["items"]:
        row = approved.get(item["proposal_id"])
        if row is None:
            continue
        identity = _identity(row)
        current = latest.get(identity)
        item["rule_version"] = 0 if current is None else current["rule_version"]
        item["applicable"] = identity not in live
        in_use = identity in live and live[identity]["value_json"] == row["value_json"]
        item["conflict"] = not in_use and any(
            _identity(other) == identity and other["value_json"] != row["value_json"] for other in approved.values())
    rules = []
    for identity, row in latest.items():
        entry = declared.get(row["setting_key"])
        if entry is None or row["document_kind"] not in entry["documents"] or (
                row["value_json"] is not None and not adaptations.usable(declared, row)):
            # 今の許可リストに合わない規則は効かないが、期限の中で宣言が戻ればまた効くので、止められるよう残す。
            if _is_live(row, now):
                rules.append(_unavailable(db, registry, row, entry))
            continue
        earlier = _earlier(db, row)
        state = ("stopped" if row["value_json"] is None else "expired" if identity not in live
                 else "conflict" if row["rule_id"] in conflicts else "applied")
        rules.append({**{name: row[name] for name in ("rule_id", "rule_version", "expires_at")}, "state": state,
                      "scope_label": adaptations.scope_label(db, registry, row), "label": entry["label"],
                      "document_label": registry.drafters.get(row["document_kind"], "文書"),
                      "value_label": adaptations.row_value_label(entry, row),
                      "default_label": adaptations.value_label(entry, entry["default"]),
                      "earlier_label": (adaptations.row_value_label(entry, earlier)
                                        if earlier is not None and adaptations.usable(declared, earlier) else None)})
    return {**shown, "available": shown["available"] or bool(rules), "applying": _is_applying(db, registry),
            "rules": rules}
