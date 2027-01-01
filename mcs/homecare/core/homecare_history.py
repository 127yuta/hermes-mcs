"""予定の変更の履歴と管理者向け監査ログの読取り: 書込みは一切しない。"""
import datetime
import json
import re

import homecare_links as links
from homecare_modules import VISIT_CAUSES
import homecare_profile_fields
import homecare_records as records
import homecare_visits
from mcs_util import positive

_JST = datetime.timezone(datetime.timedelta(hours=9))

# 画面の語と項目の対応（#583 の語に合わせる）。職種固有の列名はモジュールが audit_field_labels で寄与する。
# 知らない列は列名のまま出す（設計5）。
FIELD_LABELS = {
    "file_id": "添付", "visit_id": "訪問", "inquiry_id": "提案・照会番号",
    "inquiry_module": "提案・照会の職種", "inquiry_kind": "提案・照会の種類", "inquiry_version": "提案・照会の版",
    "category": "区分", "content": "内容", "quantity": "数量", "unit": "単位", "reason": "理由",
    "action": "対応", "started_on": "開始日",
    "state": "確認結果", "actor_staff_id": "記録者",
    "cancelled_at": "取消日時", "cancelled_by": "取消者", "version": "版", "created_by": "登録者",
    "created_at": "登録日時", "updated_at": "更新日時",
    "staff_id": "担当", "companions": "同行の職員", "visit_date": "日付", "start_time": "時刻", "status": "状態",
    "purposes": "目的", "purpose_note": "目的の一言", "cause": "きっかけ", "cause_ref": "関連する記録",
    "request_on": "要請を受けた日", "request_note": "要請の内容", "outcome": "結果",
    "kind": "種類", "note": "備考", "patient_id": "患者", "round_id": "巡回",
    "planned_minutes": "所要時間（分）", "time_confirmed": "訪問時刻の連絡済み",
    "actual_start_time": "実際の開始", "actual_end_time": "実際の終了", "actual_end_next_day": "終了は翌日",
    "purpose": "用件", "recipient_kind": "相手の区分", "recipient_id": "相手の番号", "direction": "向き",
    "result": "結果", "decision": "決まったこと", "contacted_at": "連絡した日時", "next_staff_id": "次の担当",
    "due_date": "期限の日", "due_time": "期限の時刻", "notice_key": "元のお知らせ", "thread_id": "用件の番号",
    "reverses_id": "取り消した記録", "settles_id": "用件が終わったときの最後の記録",
    "recipient_type": "相手の区分", "recipient_contact_id": "相手の担当者の番号", "subject_kind": "伝えた内容の種類",
    "subject_id": "伝えた内容の番号", "subject_version": "伝えた版", "told_on": "伝えた日", "method": "方法",
    "communication_id": "伝達の記録", "handover_id": "予定表を渡した記録", "provision_id": "文書の提供の記録",
    "document_version": "文書の版", "physician_name": "医師名", "filled": "記入のあった項目",
    "doc_kind": "文書の種類", "template_version": "文書の版", "delivered_on": "渡した日", "recipient": "渡した相手",
    "confirmed_on": "確かめた日", "confirmed_version": "確かめた版", "reverses": "打ち消した記録",
    "name": "名前", "confirmed": "確認済み", "deadline": "期限",
    "tag_ids": "タグ番号", "visibility": "表示する場所",
    "care_started_on": "開始日", "care_ended_on": "終了日",
}
# core の監査の種類の表示名。職種の種類はモジュールが audit_kinds・audit_nouns で宣言する。
KIND_LABELS = {
    "visit.create": "予定の登録", "visit.update": "予定の変更",
    "visit_batch.apply": "まとめての操作", "visit_batch.revert": "まとめての操作の取り消し",
    "staff.create": "職員の登録", "staff.update": "職員の変更",
    "patient.create": "患者の登録", "patient.update": "患者の変更",
    "availability.update": "稼働予定の変更",
    "duty.create": "当番の登録", "duty.update": "当番の変更", "duty.end": "当番の終了",
    "duty_kind.create": "当番の種類の登録", "duty_kind.update": "当番の種類の変更", "duty_kind.end": "当番の種類の終了",
    "duty_swap.request": "当番の交代の申し出", "duty_swap.approved": "当番の交代の承認", "duty_swap.refused": "当番の交代の拒否",
    "identity.create": "外部IDの登録", "identity.end": "外部IDの終了",
    "session.enroll": "端末の初回登録", "session.signout": "ログアウト",
    "session.revoke": "端末の個別ログアウト", "session.revoke_staff": "全端末ログアウト",
    "passkey.register": "パスキーの登録", "passkey.login": "パスキーでログイン",
    "passkey.revoke": "パスキーの失効",
    "organization.create": "関係機関の登録", "organization.update": "関係機関の変更",
    "organization_contact.create": "機関担当者の登録", "organization_contact.update": "機関担当者の変更",
    "patient_organization.link": "関係機関の紐付け", "patient_organization.end": "関係機関の紐付け終了",
    "settings.update": "設定の変更",
    "office_calendar.save": "休業日・祝日の登録", "office_calendar.remove": "休業日・祝日の削除",
    "office_calendar.confirm_year": "休業日・祝日の年の確認",
    "office_calendar.unconfirm_year": "休業日・祝日の年の確認の取消し",
    "document_adaptation.propose": "文書の表し方の候補の作成", "document_adaptation.approve": "文書の表し方の候補の承認",
    "document_adaptation.dismiss": "文書の表し方の候補の見送り", "document_adaptation.expire": "文書の表し方の候補の期限切れ",
    "document_adaptation.apply": "文書の表し方の適用", "document_adaptation.stop": "文書の表し方の停止",
    "document_adaptation.rollback": "文書の表し方を前の版へ戻す操作",
    "contact.record": "連絡の記録", "contact.reverse": "連絡の記録の取消し",
    "contact.settle": "お知らせが消えた連絡の終了", "contact.withdraw": "照会の取下げによる連絡の終了",
    "communication.record": "伝達の記録", "communication.reverse": "伝達の記録の打ち消し",
    "communication.confirm": "相手の確認の記録", "communication.confirm_reverse": "相手の確認の記録の打ち消し",
    "visit_contact.skip": "訪問前の連絡の確定なしで実施した理由",
    "workflow.start": "工程の開始", "workflow.advance": "工程の状態の変更",
    "received_document.record": "受け取った文書の記録", "received_document.reverse": "受け取った文書の記録の打ち消し",
    "delivered_document.record": "渡した文書の記録", "delivered_document.reverse": "渡した文書の記録の打ち消し",
    "tag.create": "タグの登録", "tag.update": "タグの変更", "patient_tag.update": "患者のタグの変更",
    "inference.request": "下書きの依頼", "inference.result": "下書きの作成結果",
    "map.download": "訪問地図のダウンロード開始", "map.cancel": "訪問地図のダウンロード中止依頼",
    "map.restore": "訪問地図の復元", "map.result": "訪問地図の更新結果",
    "route.map": "訪問マップの閲覧", "route.location": "訪問先の位置の閲覧",
    "route.location.save": "訪問先の位置の変更", "route.plan": "訪問ルートの試算",
    "route.candidates": "訪問候補日の確認",
    "route.suggest": "訪問ルートの提案", "route.apply": "訪問ルートの反映",
    "audio_consent.record": "録音の同意の記録",
    "audio_diarization_consent.record": "話者分離の同意の記録",
    "audio.start": "録音の開始", "audio.stop": "録音の終了", "audio.refuse": "この訪問の録音を断る記録",
    "audio.transcribe": "録音を文字にし直す依頼", "audio.listen": "訪問の会話の音を聞いた記録",
    "audio.delete": "録音の削除の受付", "audio.purged": "録音の音声の削除",
    "audio.diarization.save": "話者分離結果の保存",
    "audio.diarization.delete": "話者分離の削除の受付",
    "audio.diarization.purged": "話者分離区間の物理削除",
    "audio.diarization.roles_purged": "話者役割の期限消去",
    "audio.mark.add": "訪問録音への印の記録",
    "audio.review.save": "訪問会話の確認状態の保存",
    "audio.transcript.speaker_role": "話者役割の設定",
    "audio.transcript.segment_speaker": "発言話者の変更",
    "audio.transcript.correction": "文字起こしの訂正・確認",
    "transcription.state": "訪問会話の文字起こし",
}
BATCH_KIND_LABELS = {
    "core.series": "繰り返しの生成", "core.facility_visit": "施設訪問", "core.absence": "不在のまとめての取り消し",
    "core.proposal": "提案の確定", "core.reassign": "振り直し", "core.revert": "取り消し",
    "core.route": "訪問ルートの反映",
}
# 個別の語がない種別は「対象の操作」と組み立て、内部の種別コードを画面に出さない。
_KIND_NOUNS = {
    "absence": "不在", "allergy": "アレルギー", "availability": "稼働予定", "bookmark": "ブックマーク",
    "building": "建物", "care_plan": "ケアプラン", "care_team": "ケアチーム", "check": "確認項目",
    "condition": "病名", "core": "基本データ", "coverage": "保険の別", "document": "文書", "duty": "当番", "external_visit": "他事業所の訪問",
    "facility": "施設", "facility_contact": "施設の連絡先", "facility_unit": "施設のユニット", "file": "ファイル",
    "followup_item": "確認項目", "handover": "申し送り", "identity": "外部ID", "import.mcs_channel": "MCSの部屋",
    "import.mcs_patient": "MCSの患者", "keyperson": "キーパーソン", "meeting": "会議", "monthly": "月の実績",
    "notice": "お知らせ", "notification": "通知", "notification_prefs": "通知の設定", "organization": "関係機関",
    "patient": "患者", "patient_professional": "専門職の紐付け", "preferences": "表示の設定", "report": "報告書",
    "residency": "入居", "route": "訪問ルート", "series": "繰り返しの予定", "staff": "職員",
    "staff_duty": "当番", "staff_event": "職員の予定", "staff_identity": "外部ID", "statistics": "統計",
    "suggestion": "提案", "tenant_message": "連絡", "tenant_task": "依頼", "visit_record": "訪問記録",
    "visit_carryover": "次回への申し送り", "visit_round": "巡回",
}
_KIND_VERBS = {
    "create": "登録", "update": "変更", "end": "終了", "start": "開始", "confirm": "確定", "revise": "改訂",
    "assign": "割当て", "dismiss": "非表示", "restore": "戻し", "add": "追加", "remove": "解除", "view": "閲覧",
    "withdraw": "取下げ", "mark": "記録", "record": "記録", "import": "取込み", "none": "「なし」の記録",
    "deactivate": "無効化", "reorder": "並べ替え", "delete": "削除", "ack": "確認", "unack": "確認の取消し",
    "snooze": "一時停止", "profile": "基本情報の変更", "review": "確認", "plan": "作成", "favorite": "お気に入り",
    "accept": "採用", "propose": "提案", "reject": "見送り", "archive": "保管", "pin": "固定", "react": "反応",
    "unreact": "反応の取消し", "resolve": "解決", "comment": "コメント", "checklist": "チェック項目の変更",
    "bulk_update": "まとめての変更", "draft": "下書き", "provided": "提供の記録", "correct": "訂正", "link": "紐付け",
    "void": "取消し", "merge": "統合", "unmerge": "統合の取消し", "backfill": "補完", "apply_failed": "反映の失敗",
    "answer_document": "回答書の作成", "transfer_discharge": "退院時の引継ぎ", "transfer_first_visit": "初回訪問の引継ぎ",
    "transition": "状態の変更", "save": "保存", "generate": "生成", "correct_cancel": "訂正の取りやめ",
    "retarget": "担当者の変更",
}


def kind_label(kind, registry=None):
    """The staff-facing name of an audit kind; an unknown one never shows its internal code.

    ``registry`` adds the names every shipped module declares, enabled or not; without it only the core's are known."""
    declared_kinds, declared_nouns = (registry.audit_kinds, registry.audit_nouns) if registry else ({}, {})
    label = KIND_LABELS.get(kind) or declared_kinds.get(kind)
    if label:
        return label
    noun_key, _, verb = str(kind or "").rpartition(".")
    nouns = (_KIND_NOUNS.get(key) or declared_nouns.get(key) for key in (noun_key, noun_key.partition(".")[0]))
    noun = next(filter(None, nouns), None)
    action = _KIND_VERBS.get(verb)
    return f"{noun}の{action}" if noun and action else "その他の操作"


def cause_ref_label(ref, registry=None):
    """The staff-facing name of a stored visit-cause reference; an unknown form stays exactly as stored."""
    if not isinstance(ref, str) or registry is None:
        return ref
    post = re.fullmatch(r"mcs:([1-9][0-9]{0,18}):([1-9][0-9]{0,18})", ref)
    if post:
        return f"部屋 {post[1]} の投稿 {post[2]}"
    parsed = homecare_visits.parse_cause_target_reference(ref)
    if parsed is None:
        return ref
    key = f"{parsed['owner']}/{parsed['kind']}"
    target = registry.known_visit_cause_targets.get(key) or registry.visit_cause_targets.get(key)
    if target is None:
        return ref
    return f"{target.label} {parsed['id']}（版 {parsed['version']}）"


def field_label(key, registry=None, *, kind=None):
    """The patient profile names its own answers. Other fields use shared names before the writer's labels."""
    if kind == "patient.profile":
        schema = homecare_profile_fields.projection(registry, include_disabled=True) if registry is not None \
            else {"fields": homecare_profile_fields.FIELDS}
        if key in schema["fields"]:
            return schema["fields"][key]["label"]
    if registry is None or key in FIELD_LABELS:
        return FIELD_LABELS.get(key, key)
    if kind is None:
        return registry.audit_field_labels.get(key, key)
    owner = kind.partition(".")[0]
    return registry.audit_field_labels_by_module.get(owner, {}).get(key, key)


SYSTEM_ACTOR_LABEL = "仕組み"


def _row(entry, *, visible_visits=None, registry=None):
    # Reversal stores a full batch snapshot for auditing, including earlier visit notes
    # and request metadata. Only the outcome belongs in the change history.
    before = (json.loads(entry["before_json"])
              if entry["kind"] != "visit_batch.revert" and entry["before_json"] else None)
    after = json.loads(entry["after_json"]) if entry["after_json"] else None
    if visible_visits is not None and after:
        if entry["kind"] == "visit_batch.apply":
            ids = [vid for vid in after.get("visit_ids", ()) if vid in visible_visits]
            after = {"kind": after.get("kind"), "visit_ids": ids, "count": len(ids)}
        elif entry["kind"] == "visit_batch.revert":
            after = {"reverted_items": [vid for vid in after.get("reverted_items", ()) if vid in visible_visits],
                     "skipped": [item for item in after.get("skipped", ()) if item["visit_id"] in visible_visits]}
    for side in (before, after):
        if side and entry["kind"] in ("visit.create", "visit.update"):
            if side.get("cause") in VISIT_CAUSES:
                side["cause"] = VISIT_CAUSES[side["cause"]]
            if side.get("cause_ref"):
                side["cause_ref"] = cause_ref_label(side["cause_ref"], registry)
        if side and isinstance(side.get("companions"), list):
            side["companions"] = "、".join(entry["name"] + (f"（{entry['role']}）" if entry["role"] else "")
                                          for entry in side["companions"])
        if side and isinstance(side.get("filled"), list):
            side["filled"] = "、".join(field_label(key, registry, kind=entry["kind"]) for key in side["filled"])
    changed = []
    if before is None and after is not None:
        changed = list(after)
    elif before is not None and after is not None:
        changed = [key for key in set(before) | set(after)
                   if before.get(key) != after.get(key) and not (before.get(key) is None and key not in after)
                   and not (after.get(key) is None and key not in before)]
    fields = []
    for key in sorted(changed):
        if key in ("version", "updated_at", "instruction_positions"):
            continue
        label = field_label(key, registry, kind=entry["kind"])  # 知らない列は落とさず列名のまま
        if key in ("note", "purpose_note", "request_note", "outcome"):
            if before is not None or after.get(key):
                fields.append({"field": label, "changed": True})
        else:
            fields.append({"field": label, "before": None if before is None else before.get(key),
                           "after": None if after is None else after.get(key)})
    return {"at": entry["at"], "kind": entry["kind"], "kind_label": kind_label(entry["kind"], registry),
            "actor": entry["actor_name"] if entry["actor_name"] else SYSTEM_ACTOR_LABEL,
            "entity_id": entry["entity_id"], "fields": fields,
            "version": (after or {}).get("version"), "visit_date": (after or {}).get("visit_date"),
            "start_time": (after or {}).get("start_time")}


def _entries(db, where, params, *, limit=50, offset=0, registry=None):
    rows = db.execute(
        "SELECT a.*, s.name AS actor_name FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
        f"WHERE {where} ORDER BY a.at DESC, a.rowid DESC LIMIT ? OFFSET ?", (*params, limit + 1, offset)).fetchall()
    page = [_row(row, registry=registry) for row in rows[:limit]]
    return {"items": page, "more": len(rows) > limit, "offset": offset + limit}


def _attach_batches(db, result):
    """Attach each batch to the exact visit version it wrote (#693 design 6)."""
    visit_ids = {item["entity_id"] for item in result["items"]}
    if not visit_ids:
        return result
    marks = ",".join("?" * len(visit_ids))
    rows = db.execute(
        f"SELECT i.visit_id,i.batch_id,i.after_version,b.kind FROM visit_batch_items i JOIN visit_batches b USING(batch_id) "
        f"WHERE i.visit_id IN ({marks})", tuple(visit_ids)).fetchall()
    by_visit = {}
    for row in rows:
        key = (row["visit_id"], row["after_version"])
        by_visit.setdefault(key, []).append(
            {"batch_id": row["batch_id"], "kind": row["kind"], "kind_label": BATCH_KIND_LABELS.get(row["kind"], row["kind"])})
    for item in result["items"]:
        batches = by_visit.get((item["entity_id"], item["version"]))
        if batches:
            item["batches"] = batches
    return result


def of_visit(db, visit_id, *, limit=50, offset=0, registry=None):
    """One visit's history, newest first; a fixed number of queries however many visits exist."""
    result = _entries(db, "a.kind IN ('visit.create','visit.update') AND a.entity_id=?", (visit_id,),
                      limit=limit, offset=offset, registry=registry)
    return _attach_batches(db, result)


def of_patient(db, patient_id, *, limit=50, offset=0, through=None, registry=None):
    """Page through this patient's append-only changes, excluding writes after the first page."""
    scope = ("kind IN ('visit.create','visit.update') AND entity_id IN "
             "(SELECT visit_id FROM visits WHERE patient_id=?)")
    if through is None:
        through = db.execute(f"SELECT MAX(event_id) FROM audit_events WHERE {scope}", (patient_id,)).fetchone()[0]
    if through is None:
        return {"items": [], "more": False, "offset": 0}
    result = _entries(db, f"{scope} AND a.event_id<=?", (patient_id, through),
                      limit=limit, offset=offset, registry=registry)
    result["through"] = through
    return _attach_batches(db, result)


def of_day(db, day, *, limit=50, offset=0, patients=None, registry=None):
    """Changes to visits scheduled on ``day`` (the visits' own day, not the day of the change), newest first.

    ``patients`` limits the visits to those patients (None includes all, empty none) (#1206)."""
    clause, scope_values = links.patients_clause(patients, "patient_id")
    ids = [row[0] for row in db.execute("SELECT visit_id FROM visits WHERE visit_date=?" + clause,
                                        (day,) + scope_values)]
    if not ids:
        return {"items": [], "more": False, "offset": 0}
    marks = ",".join("?" * len(ids))
    return _entries(db, f"a.kind IN ('visit.create','visit.update') AND a.entity_id IN ({marks})", tuple(ids),
                    limit=limit, offset=offset, registry=registry)


def of_batch(db, batch_id, *, patients=None, registry=None):
    """The batch's own row plus every visit it wrote, so one can move across the batch's other visits."""
    clause, values = links.patients_clause(patients, "v.patient_id")
    visits = [row[0] for row in db.execute(
        "SELECT i.visit_id FROM visit_batch_items i JOIN visits v USING(visit_id) WHERE i.batch_id=?"
        + clause + " ORDER BY i.item_order", (batch_id, *values))]
    if not visits:
        return {"entries": [], "kind": None, "kind_label": None, "visits": []}
    visible = set(visits) if patients is not None else None
    rows = db.execute(
        "SELECT a.*, s.name AS actor_name FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
        "WHERE (a.kind IN ('visit_batch.apply','visit_batch.revert') AND a.entity_id=?) ORDER BY a.at DESC",
        (batch_id,)).fetchall()
    batch = db.execute("SELECT kind,actor_staff_id,at,reverted_at FROM visit_batches WHERE batch_id=?", (batch_id,)).fetchone()
    return {"entries": [_row(row, visible_visits=visible, registry=registry) for row in rows],
            "kind": batch["kind"] if batch else None,
            "kind_label": BATCH_KIND_LABELS.get(batch["kind"], batch["kind"]) if batch else None,
            "visits": visits}


def _day_bounds(start_day, end_day):
    """Convert optional JST YYYY-MM-DD bounds to (start_ts, end_exclusive_ts)."""
    start_ts = end_ts = None
    if start_day:
        if not records.calendar_date(start_day):
            raise records.InvalidFields(["start_day"])
        d = datetime.date.fromisoformat(start_day)
        start_ts = datetime.datetime(d.year, d.month, d.day, tzinfo=_JST).timestamp()
    if end_day:
        if not records.calendar_date(end_day):
            raise records.InvalidFields(["end_day"])
        d = datetime.date.fromisoformat(end_day)
        # One day is exactly 86400 seconds in the fixed JST offset; adding a day to the date itself
        # would overflow at the calendar maximum (9999-12-31).
        end_ts = datetime.datetime(d.year, d.month, d.day, tzinfo=_JST).timestamp() + 86400
    if start_ts is not None and end_ts is not None and end_ts <= start_ts:
        raise records.InvalidFields(["start_day", "end_day"])
    return start_ts, end_ts


def _audit_summary(entry, registry=None):
    before = json.loads(entry["before_json"]) if entry["before_json"] else None
    after = json.loads(entry["after_json"]) if entry["after_json"] else None
    parts = []
    if entry["kind"].startswith("office_calendar."):
        # A first registration has no before and a removal no after, so the day comes from the side that is there.
        shown = after or before or {}
        parts.append(f"年: {shown['year']}年" if "year" in shown else f"日付: {shown.get('day')}")
    if isinstance(after, dict):
        reason = after.get("reason")
        if isinstance(reason, str) and reason.strip():
            parts.append(f"理由: {reason.strip()}")
        if "revoked" in after and isinstance(after["revoked"], int):
            parts.append(f"終了したログイン: {after['revoked']}件")
        if "sessions_revoked" in after and isinstance(after["sessions_revoked"], int) and after["sessions_revoked"]:
            parts.append(f"連動してログアウトした端末: {after['sessions_revoked']}件")
    if isinstance(before, dict) and isinstance(after, dict):
        changed = [k for k in sorted(set(before) | set(after))
                   if k not in ("version", "updated_at", "created_at", "instruction_positions") and before.get(k) != after.get(k)]
        if changed:
            labels = [field_label(k, registry, kind=entry["kind"]) for k in changed[:8]]
            suffix = f" ほか{len(changed) - 8}項目" if len(changed) > 8 else ""
            parts.append("変更: " + "・".join(labels) + suffix)
    return " ／ ".join(parts)


def _listened_summary(db, entry):
    """Who was heard, for a listen to a visit's conversation: the row keeps only the ids, and the patient's name is
    looked up when the list is made (the audit tab is read office-wide by an administrator only). Other kinds: None."""
    if entry["kind"] != "audio.listen" or not entry["after_json"]:
        return None
    after = json.loads(entry["after_json"])
    patient = db.execute("SELECT name FROM patients WHERE patient_id=?", (after.get("patient_id"),)).fetchone()
    who = f"患者: {patient['name']}" if patient else f"患者ID: {after.get('patient_id')}"
    return f"{who} ／ 訪問ID: {after.get('visit_id')}"


def audit_log(db, *, tab="audit", kind=None, staff_id=None, start_day=None, end_day=None, limit=50, offset=0,
              through=None, label=None, registry=None):
    """Administrator read view across audit_events, output_events and staff_device_events.

    ``registry`` names the modules' audit kinds (``kind_label``).

    ``label`` narrows the audit tab to every kind shown under that staff-facing name, so several kinds
    that share a name (two unknown ones are both "その他の操作") are one choice; ``kinds`` lists each name once.

    All three tables are append-only, so paging pins the newest row of the first page in ``through``
    (the same cursor pattern as ``of_patient``): rows appended while the reader pages down never shift
    the boundary, and no row appears twice or is skipped. ``offset`` still pages inside the pinned set."""
    if tab not in ("audit", "output", "device"):
        raise ValueError("bad_request")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("bad_request")
    if type(offset) is not int or not 0 <= offset <= 10**9:
        raise ValueError("bad_request")
    if through is not None and not positive(through):
        raise ValueError("bad_request")
    start_ts, end_ts = _day_bounds(start_day, end_day)

    if tab == "audit":
        clauses, params = [], []
        labelled = {}
        for (code,) in db.execute("SELECT DISTINCT kind FROM audit_events ORDER BY kind"):
            labelled.setdefault(kind_label(code, registry), []).append(code)
        if label:
            if not isinstance(label, str) or len(label) > 80:
                raise records.InvalidFields(["kind_label"])
            codes = labelled.get(label, [])
            clauses.append(f"a.kind IN ({','.join('?' for _ in codes)})" if codes else "0")
            params.extend(codes)
        if kind:
            if not isinstance(kind, str) or len(kind) > 80:
                raise records.InvalidFields(["kind"])
            if kind.endswith("."):
                # A trailing dot asks for the prefix family; the text is literal, never a LIKE pattern.
                clauses.append("substr(a.kind, 1, ?) = ?")
                params.extend((len(kind), kind))
            else:
                clauses.append("a.kind=?")
                params.append(kind)
        if staff_id is not None:
            clauses.append("a.actor_staff_id=?")
            params.append(staff_id)
        if start_ts is not None:
            clauses.append("a.at>=?")
            params.append(start_ts)
        if end_ts is not None:
            clauses.append("a.at<?")
            params.append(end_ts)
        where = " AND ".join(clauses) if clauses else "1=1"
        if through is None:
            through = db.execute(f"SELECT MAX(a.event_id) FROM audit_events a WHERE {where}",
                                 tuple(params)).fetchone()[0]
        rows = []
        if through is not None:
            rows = db.execute(
                "SELECT a.event_id, a.at, a.actor_staff_id, a.kind, a.entity_id, a.before_json, a.after_json, "
                "s.name AS actor_name FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
                f"WHERE {where} AND a.event_id<=? ORDER BY a.at DESC, a.event_id DESC LIMIT ? OFFSET ?",
                (*params, through, limit + 1, offset),
            ).fetchall()
        items = [{
            "event_id": r["event_id"],
            "at": r["at"],
            "kind": r["kind"],
            "kind_label": kind_label(r["kind"], registry),
            "actor_staff_id": r["actor_staff_id"],
            "actor": r["actor_name"] if r["actor_name"] else SYSTEM_ACTOR_LABEL,
            "entity_id": r["entity_id"],
            "summary": _listened_summary(db, r) or _audit_summary(r, registry),
        } for r in rows[:limit]]
        kinds = [{"label": label} for label in labelled]
        return {"tab": "audit", "items": items, "more": len(rows) > limit, "offset": offset, "limit": limit,
                "kinds": kinds, "through": through}

    if tab == "output":
        clauses, params = [], []
        if staff_id is not None:
            clauses.append("o.actor_staff_id=?")
            params.append(staff_id)
        if start_ts is not None:
            clauses.append("o.at>=?")
            params.append(start_ts)
        if end_ts is not None:
            clauses.append("o.at<?")
            params.append(end_ts)
        where = " AND ".join(clauses) if clauses else "1=1"
        if through is None:
            through = db.execute(f"SELECT MAX(o.output_id) FROM output_events o WHERE {where}",
                                 tuple(params)).fetchone()[0]
        rows = []
        if through is not None:
            rows = db.execute(
                "SELECT o.output_id, o.at, o.actor_staff_id, s.name AS actor_name, o.report, o.scope_json, "
                "o.format, o.fieldset, o.row_count FROM output_events o "
                "LEFT JOIN staff s ON s.staff_id=o.actor_staff_id "
                f"WHERE {where} AND o.output_id<=? ORDER BY o.at DESC, o.output_id DESC LIMIT ? OFFSET ?",
                (*params, through, limit + 1, offset),
            ).fetchall()
        items = [{
            "output_id": r["output_id"],
            "at": r["at"],
            "actor_staff_id": r["actor_staff_id"],
            "actor": r["actor_name"] if r["actor_name"] else SYSTEM_ACTOR_LABEL,
            "report": r["report"],
            "scope_json": r["scope_json"],
            "format": r["format"],
            "fieldset": r["fieldset"],
            "row_count": r["row_count"],
        } for r in rows[:limit]]
        return {"tab": "output", "items": items, "more": len(rows) > limit, "offset": offset, "limit": limit,
                "through": through}

    clauses, params = [], []
    if staff_id is not None:
        clauses.append("e.staff_id=?")
        params.append(staff_id)
    if start_ts is not None:
        clauses.append("e.at>=?")
        params.append(start_ts)
    if end_ts is not None:
        clauses.append("e.at<?")
        params.append(end_ts)
    where = " AND ".join(clauses) if clauses else "1=1"
    if through is None:
        through = db.execute(f"SELECT MAX(e.event_id) FROM staff_device_events e WHERE {where}",
                             tuple(params)).fetchone()[0]
    rows = []
    if through is not None:
        rows = db.execute(
            "SELECT e.event_id, e.device_key, d.label AS device_label, e.mode, e.staff_id, s.name AS staff_name, "
            "e.source, e.at FROM staff_device_events e "
            "LEFT JOIN staff_devices d ON d.device_key=e.device_key "
            "LEFT JOIN staff s ON s.staff_id=e.staff_id "
            f"WHERE {where} AND e.event_id<=? ORDER BY e.at DESC, e.event_id DESC LIMIT ? OFFSET ?",
            (*params, through, limit + 1, offset),
        ).fetchall()
    items = [{
        "event_id": r["event_id"],
        "at": r["at"],
        "device_key": r["device_key"],
        "device_label": r["device_label"] or "",
        "mode": r["mode"],
        "staff_id": r["staff_id"],
        "staff_name": r["staff_name"] or "",
        "source": r["source"],
    } for r in rows[:limit]]
    return {"tab": "device", "items": items, "more": len(rows) > limit, "offset": offset, "limit": limit,
            "through": through}
