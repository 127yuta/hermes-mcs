"""患者シートで読み書きする補足情報の共通項目、投影と宣言済み検証。基本情報と台帳の病名は各記録が正本。"""

from copy import deepcopy
import re

_YES_NO = {"yes": "有", "no": "無"}
_UNKNOWN = {"unknown": "不明"}
_OTHER = {"other": "その他"}
_HISTORY = {"none": "なし", **_UNKNOWN, "present": "あり"}
_SELF_FAMILY = {"self": "本人", "family": "家族"}
_PROCEDURES = {
    "sterile": "無菌調剤・混注", "tpn": "中心静脈栄養（TPN）", "port": "CVポート", "iv": "点滴（留置針）",
    "narcotics": "麻薬使用", "pain": "末期疼痛管理", "pressure_ulcer": "褥瘡処置", "stoma": "ストーマ処置",
    "oxygen": "在宅酸素", "ventilator": "人工呼吸器", "tracheostomy": "気管切開・吸引", "enteral": "経管栄養",
    "tube": "経管投与ルート", "catheter": "カテーテル", "foley": "フーリー手配", "dialysis": "透析",
}
_CARE = {"unapplied": "未申請", "applying": "申請中", "ineligible": "非該当",
         "support1": "要支援1", "support2": "要支援2",
         **{f"care{n}": f"要介護{n}" for n in range(1, 6)}}
_KINDS = {"text", "select", "multi", "date", "time", "tel", "textarea", "age"}
_KEY = re.compile(r"[a-z][a-z0-9_]*")


def profile_field(key, label, kind="text", *, limit=None, options=None, exclusive=()):
    """Stable keys and choice codes are stored; labels and arrangement may change."""
    spec = {"key": key, "label": label, "kind": kind}
    if options:
        spec["options"] = options
    else:
        spec["limit"] = limit or {"tel": 20, "time": 5, "date": 10, "age": 3, "textarea": 500}.get(kind, 100)
    if exclusive:
        spec["exclusive"] = exclusive
    return spec


def profile_choice(key, label, options):
    return profile_field(key, label, "select", options=options)


def profile_many(key, label, options, *, exclusive=()):
    return profile_field(key, label, "multi", options=options, exclusive=exclusive)


def profile_group(title, key, *rows):
    return {"key": key, "title": title, "rows": rows}


# The module declarations use the field constructors. The short private aliases keep the core layout readable.
_field = profile_field
_choice = profile_choice
_many = profile_many
_group = profile_group

BASIC = [
    _group("本人・緊急連絡先", "identity",
           [_field("reported_age", "申告年齢（歳）", "age"), _field("sex", "性別", limit=20),
            _choice("destination", "訪問先", {"home": "自宅", "facility": "施設"})],
           [_field("landline", "本人の固定電話", "tel"), _field("mobile", "本人の携帯電話", "tel"),
            _choice("preferred_phone", "本人の優先電話", {"landline": "固定", "mobile": "携帯"})],
           [_field("emergency_name", "緊急連絡先氏名"), _field("emergency_relation", "緊急連絡先の続柄"),
            _field("emergency_phone", "緊急連絡先の電話", "tel")]),
]

CLINICAL = [
    _group("申告・紹介資料の病名", "reported_conditions",
           [_field("reported_condition", "主病名（疑いを含む）", "textarea", limit=200),
            _field("other_conditions", "その他の疾患・既往歴（申告）", "textarea")],
           [_field("course", "病状・経過", "textarea", limit=1000)]),
    _group("申告されたアレルギー・副作用", "reported_allergies",
           [_choice("allergy", "アレルギー歴", _HISTORY), _field("allergy_details", "原因・症状", "textarea"),
            _choice("reaction", "副作用歴", _HISTORY), _field("reaction_details", "薬剤名・症状", "textarea")]),
]

MEDICATION = [
    _group("服薬管理", "medication_management",
           [_choice("med_manager", "服薬管理者", {**_SELF_FAMILY, "nurse": "看護師", "facility": "施設", **_OTHER}),
            _field("manager_other", "その他の管理者")],
           [_many("support", "服薬支援", {"pack": "一包化", "calendar": "カレンダー", "box": "BOX", "crush": "粉砕",
                                       "suspension": "簡易懸濁", **_OTHER}), _field("support_other", "その他の支援", limit=200)],
           [_choice("administration", "嚥下・投与経路", {"oral": "経口", "tube": "経管", **_OTHER}),
            _field("route_other", "その他の投与経路"), _field("swallowing", "嚥下の状態", limit=200)],
           [_field("baseline", "麻薬の使用状況（ベース）", limit=200), _field("rescue", "麻薬の使用状況（レスキュー）", limit=200)]),
    _group("医療処置・必要物品", "procedures",
           [_many("procedures", "医療処置", _PROCEDURES)],
           [_field("isolation", "感染対策・隔離", "textarea"), _field("supplies", "必要物品・配慮", "textarea")]),
]

LIVING = [
    _group("生活・介護", "life_care",
           [_choice("living", "家族・主な支援者", {"alone": "独居", "together": "同居"}),
            _field("key_person", "キーパーソン"), _field("relation", "キーパーソンの続柄")],
           [_choice("care", "介護認定", _CARE),
            _choice("daily", "日常生活自立度", {"self": "自立", "J": "J", "A": "A", "B": "B", "C": "C", **_UNKNOWN}),
            _choice("cognition", "認知症自立度", {"self": "自立", "I": "Ⅰ", "II": "Ⅱ", "III": "Ⅲ", "IV": "Ⅳ", "M": "M", **_UNKNOWN})],
           [_choice("money", "金銭管理", {**_SELF_FAMILY, "support": "支援が必要"}),
            _field("payment", "費用・支払い", limit=200), _field("insurance", "保険・公費", limit=200)]),
    _group("訪問先・事前連絡", "visit_access",
           [_field("visit_address", "訪問先住所（台帳と異なる場合）", limit=200), _field("building", "建物・部屋番号")],
           [_choice("previsit", "訪問前の連絡", {**_SELF_FAMILY, "facility": "施設", "unneeded": "不要"}),
            _field("previsit_relation", "連絡先の続柄"), _field("previsit_name", "連絡先氏名"),
            _field("previsit_phone", "訪問前の電話", "tel")],
           [_choice("housing", "住居", {"house": "戸建て", "apartment": "集合住宅", "facility": "施設"}),
            _choice("parking", "駐車", _YES_NO), _field("entry", "入室方法", limit=300)]),
]

TEAM = [
    _group("医療機関・ケアマネジャー・訪問看護", "care_team",
           [_field("institution", "医療機関"), _field("doctor", "医師"),
            _choice("instruction", "訪問指示", {**_YES_NO, "requested": "依頼中"})],
           [_field("cm_office", "担当CM事業所"), _field("cm_name", "担当CM氏名"), _field("cm_kana", "担当CMフリガナ")],
           [_field("cm_phone", "担当CM電話", "tel"), _field("cm_fax", "担当CM FAX", "tel")],
           [_field("nursing_office", "訪問看護事業所"), _field("nursing_name", "訪問看護担当者"),
            _field("nursing_phone", "訪問看護電話", "tel"), _field("nursing_fax", "訪問看護FAX", "tel")]),
    _group("依頼元", "requester",
           [_field("requester", "依頼元"), _field("requester_role", "職種"),
            _field("requester_name", "担当者名"), _field("requester_phone", "依頼元の電話", "tel")],
           [_field("requester_fax", "依頼元FAX", "tel"), _choice("mcs", "依頼元のMCS連携", _YES_NO),
            _field("requester_kana", "担当者カナ")],
           [_choice("contact_method", "連絡方法", {"phone": "電話", "fax": "FAX", "mcs": "MCS", **_OTHER}),
            _field("contact_other", "その他の連絡方法"), _field("direct", "直通・内線")]),
]

REQUEST = [
    _group("依頼・初回訪問", "request_visit",
           [_field("received_date", "受付日", "date"), _field("received_time", "受付時刻", "time"),
            _field("received_by", "受付者"), _field("number", "受付番号", limit=40)],
           [_many("background", "依頼の背景", {"discharge": "退院", "outpatient": "通院困難",
                                             "medication": "服薬管理", "change": "調剤先の変更", **_OTHER})],
           [_field("request", "依頼内容", "textarea")],
           [_field("discharge_date", "退院日", "date"), _field("discharge_time", "退院時刻の目安", "time"),
            _field("visit_date", "初回訪問希望日", "date"), _field("visit_time", "初回訪問希望時刻", "time")]),
    _group("受領資料・確認", "received_confirmation",
           [_many("documents", "受領資料", {"prescription": "処方箋", "medication": "薬剤情報", "summary": "退院時サマリー",
                                          "insurance": "保険情報", **_OTHER}), _field("documents_other", "その他の資料", limit=200)],
           [_choice("transition_fee", "初期移行管理料の該当見込み", _YES_NO), _field("checked_by", "確認者")]),
    _group("返答・引き継ぎ", "reply_handover",
           [_field("reply_due_date", "返答期限日", "date"), _field("reply_due_time", "返答期限時刻", "time"),
            _choice("reply_to", "返答先", {"requester": "依頼元", **_OTHER}), _field("reply_destination", "その他の返答先")],
           [_field("pending_contact", "確認先"), _field("pending", "確認待ちの内容", "textarea")],
           [_choice("decision", "受け入れ判断", {"pending": "判断保留", "accepted": "受入可", "declined": "受入不可"}),
            _field("handover", "引継ぎ先")],
           [_choice("reply_status", "返答記録", {"pending": "未返答", "done": "返答済"}),
            _field("replied_date", "返答日", "date"), _field("replied_time", "返答時刻", "time"),
            _field("replied_by", "対応者")]),
]

PAGES = [
    {"key": "basic", "title": "基本情報", "groups": BASIC},
    {"key": "clinical", "title": "病名・経過", "groups": CLINICAL},
    {"key": "medication", "title": "服薬・処置", "groups": MEDICATION},
    {"key": "living", "title": "生活・訪問", "groups": LIVING},
    {"key": "team", "title": "連携先", "groups": TEAM},
    {"key": "request", "title": "依頼・対応", "groups": REQUEST},
]
FIELDS = {field["key"]: field for page in PAGES for group in page["groups"] for row in group["rows"] for field in row}

CORE_CHECKS = [
    {"kind": "choice_forbids", "choice": "allergy", "values": ("none",), "forbidden": ("allergy_details",),
     "bad": ("allergy", "allergy_details")},
    {"kind": "choice_forbids", "choice": "reaction", "values": ("none",), "forbidden": ("reaction_details",),
     "bad": ("reaction", "reaction_details")},
    {"kind": "choice_forbids", "choice": "reply_status", "values": ("pending",), "forbidden": ("replied_date", "replied_time"),
     "bad": ("reply_status",)},
]


def _valid_field(spec):
    if not (isinstance(spec, dict) and isinstance(spec.get("key"), str) and _KEY.fullmatch(spec["key"])
            and isinstance(spec.get("label"), str) and spec["label"] and spec.get("kind") in _KINDS):
        return False
    if set(spec) - {"key", "label", "kind", "limit", "options", "exclusive"}:
        return False
    if spec["kind"] in ("select", "multi"):
        options = spec.get("options")
        if (not isinstance(options, dict) or not options
                or any(not isinstance(code, str) or not code or not isinstance(label, str) or not label
                       for code, label in options.items())):
            return False
        exclusive = spec.get("exclusive", ())
        if spec["kind"] == "select":
            return not exclusive
        return isinstance(exclusive, (tuple, list)) and len(set(exclusive)) == len(exclusive) and set(exclusive) <= set(options)
    return type(spec.get("limit")) is int and spec["limit"] > 0


def valid_contribution(contribution):
    """The shape a module may declare: rows in a page/group, with a title only when adding either."""
    page = contribution.get("page") if isinstance(contribution, dict) else None
    if not isinstance(contribution, dict) or not isinstance(page, str) or not _KEY.fullmatch(page) \
            or not isinstance(contribution.get("group"), str) or not _KEY.fullmatch(contribution["group"]) \
            or not isinstance(contribution.get("rows"), (tuple, list)) or not contribution["rows"] \
            or set(contribution) - {"page", "page_title", "group", "group_title", "before_group", "rows"}:
        return False
    if contribution.get("page_title") is not None and (
            not isinstance(contribution["page_title"], str) or not contribution["page_title"]):
        return False
    if contribution.get("group_title") is not None and (
            not isinstance(contribution["group_title"], str) or not contribution["group_title"]):
        return False
    if contribution.get("before_group") is not None and (
            not isinstance(contribution["before_group"], str) or not _KEY.fullmatch(contribution["before_group"])):
        return False
    return all(isinstance(row, (tuple, list)) and row and all(_valid_field(spec) for spec in row)
               for row in contribution["rows"])


def valid_check(check):
    if not isinstance(check, dict) or set(check) - {"kind", "first", "second", "choice", "values", "forbidden", "bad"}:
        return False
    def keys(name):
        return isinstance(check.get(name), (tuple, list)) and check[name] \
            and all(isinstance(key, str) and _KEY.fullmatch(key) for key in check[name])
    if not keys("bad"):
        return False
    if check.get("kind") == "date_order":
        return all(isinstance(check.get(key), str) and _KEY.fullmatch(check[key]) for key in ("first", "second"))
    if check.get("kind") == "choice_forbids":
        return (isinstance(check.get("choice"), str) and _KEY.fullmatch(check["choice"]) and keys("forbidden")
                and isinstance(check.get("values"), (tuple, list)) and check["values"]
                and all(isinstance(value, str) and value for value in check["values"]))
    return False


def check_keys(check):
    """Every profile key a declarative cross-field check reads or reports."""
    return {*check.get("bad", ()), *check.get("forbidden", ())} | {
        key for key in (check.get("choice"), check.get("first"), check.get("second")) if key}


def projection(registry=None, *, include_disabled=False):
    """The active profile declaration: common core pages plus enabled modules' rows and checks.

    Stored keys stay the historical flat keys. The projected specification adds ``owner`` for display,
    audit and write permission; a field is writable only while its owner is enabled. ``include_disabled``
    is for audit labels, where a bundled but disabled owner still explains its past writes."""
    pages = deepcopy(PAGES)
    checks = [dict(check, owner="core") for check in CORE_CHECKS]
    for page in pages:
        for group in page["groups"]:
            group["rows"] = [list(row) for row in group["rows"]]
            for row in group["rows"]:
                for index, spec in enumerate(row):
                    row[index] = {**spec, "owner": "core"}
    if registry is not None:
        modules = registry.bundled if include_disabled else registry.modules
        for module in modules:
            if module.name == "core":
                continue
            for contribution in getattr(module, "profile_rows", ()):
                if not valid_contribution(contribution):
                    raise ValueError(f"{module.name} declares malformed profile rows")
                page = next((item for item in pages if item["key"] == contribution["page"]), None)
                if page is None:
                    if not contribution.get("page_title"):
                        raise ValueError(f"{module.name} declares profile rows for an unknown page")
                    page = {"key": contribution["page"], "title": contribution["page_title"], "groups": []}
                    pages.append(page)
                group = next((item for item in page["groups"] if item.get("key") == contribution["group"]), None)
                if group is None:
                    if not contribution.get("group_title"):
                        raise ValueError(f"{module.name} declares profile rows for an unknown group")
                    group = {"key": contribution["group"], "title": contribution["group_title"], "rows": []}
                    page["groups"].append(group)
                before = contribution.get("before_group")
                if before is not None:
                    index = next((i for i, item in enumerate(page["groups"]) if item.get("key") == before), None)
                    if index is None:
                        raise ValueError(f"{module.name} declares profile rows before an unknown group")
                    page["groups"].remove(group)
                    index = next(i for i, item in enumerate(page["groups"]) if item.get("key") == before)
                    page["groups"].insert(index, group)
                for row in contribution["rows"]:
                    group["rows"].append([{**spec, "owner": module.name} for spec in row])
            for check in getattr(module, "profile_checks", ()):
                if not valid_check(check):
                    raise ValueError(f"{module.name} declares a malformed profile check")
                checks.append({**check, "owner": module.name})
    fields = {}
    for page in pages:
        for group in page["groups"]:
            for row in group["rows"]:
                for spec in row:
                    if spec["key"] in fields:
                        raise ValueError(f"duplicate profile field: {spec['key']}")
                    fields[spec["key"]] = spec
    for check in checks:
        missing = check_keys(check) - set(fields)
        if missing:
            raise ValueError(f"profile check names an inactive or unknown field: {sorted(missing)[0]}")
    return {"pages": pages, "fields": fields, "checks": checks}


def check_answers(answers, checks):
    """Declarative cross-field checks. They run only when their owning module is in the projection."""
    bad = []
    for check in checks:
        if check["kind"] == "date_order":
            first, second = answers.get(check["first"]), answers.get(check["second"])
            if first and second and first > second:
                bad.extend(check["bad"])
        elif check["kind"] == "choice_forbids":
            if answers.get(check["choice"]) in check["values"] and any(answers.get(key) for key in check["forbidden"]):
                bad.extend(check["bad"])
    return bad
