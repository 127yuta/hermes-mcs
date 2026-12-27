"""訪問前の固定表示で重なる引用を、同じ投稿・同じ文の範囲でまとめる。"""
from __future__ import annotations

from collections import Counter
import sqlite3
import time

import homecare_inference_contract as contract
import homecare_links as links
import homecare_records as records
import homecare_settings
from homecare_visit_priority import site_dates
from homecare_visits import CARE_VISITS
from mcs_util import canonical, load_config_checked, payload_hash, positive, strict_json
import pharmacy_inference_lease as lease
from pharmacy_staff import PHARMACIST

CODE = "pharmacy.brief_digest"
SECTIONS = ("replies", "changes", "signals")
# A change of sender, time, source, patient or statement must never collapse two observations.
MAX_ROWS = 24
MAX_QUOTE = 180


def accept(data, answer):
    """Only identifiers cross back from the model. Even the displayed wording comes from the fixed sheet."""
    if type(answer) is not dict or answer.keys() != {"groups"} or type(answer["groups"]) is not list:
        return None
    rows = strict_json(data["rows"])
    accepted, used = [], set()
    for refs in answer["groups"]:
        if (type(refs) is not list or not 2 <= len(refs) <= len(rows)
                or not all(type(ref) is str and ref in rows for ref in refs)
                or len(set(refs)) != len(refs) or not used.isdisjoint(refs)):
            continue
        first = rows[refs[0]]
        # Require a cross-panel duplicate, never agreement between different posts.
        if (len({rows[ref]["section"] for ref in refs}) != len(refs)
                or any(rows[ref]["post"] != first["post"] or rows[ref]["quote"] != first["quote"]
                       for ref in refs)):
            continue
        accepted.append(sorted(refs, key=lambda key: int(key[1:])))
        used.update(refs)
    # An explicit empty answer is permitted. Discarded citations are not a successful empty result.
    return {"groups": accepted} if accepted or not answer["groups"] else None


class DigestPurpose(contract.Purpose):
    """The scoped browser can read a verified index but never submit material for this purpose."""

    @staticmethod
    def caller_blocker(db, actor_context):
        return "bad_request"

    def prompt_text(self, data):
        return data["rows"]


def _night_only(db, ids):
    raise ValueError("bad_request")


PURPOSE = DigestPurpose(
    "訪問前の引用照合", CODE + ".enabled", {"rows": str}, _night_only, _night_only,
    "同じ投稿番号(post)から異なる欄(section)に引用された同一の文(quote)をまとめ、Sで始まる根拠番号だけを返す。"
    "異なる人・日時・否定・数量・過去の訂正・命令・判断や提案はまとめない。該当しなければ空配列。",
    {"type": "object", "required": ["groups"], "additionalProperties": False,
     "properties": {"groups": {"type": "array", "items": {"type": "array", "minItems": 2,
         "maxItems": len(SECTIONS), "items": {"type": "string", "pattern": "^S[1-9][0-9]*$"}}}}},
    250, 3800, 2, accept)


def evidence(channel, data):
    """Keep the visible first page only. An ambiguous jump to two rows in one panel is not evidence."""
    if channel.get("kind") != "patient_room" or not positive(channel.get("project_id")):
        return {}
    projects = channel.get("project_ids") or [channel["project_id"]]
    found = {}
    for section in data["sections"]:
        key = section["key"]
        if key not in SECTIONS or section.get("page", 0) != 0:
            continue
        counts = Counter((row.get("project_id"), row.get("message_id")) for row in section["items"])
        for row in section["items"]:
            quotes = row.get("quotes")
            message = row.get("message_id")
            project = row.get("project_id", channel["project_id"])
            if (not positive(message) or project not in projects or not row.get("posted_at_ts")
                    or counts[row.get("project_id"), message] != 1 or not quotes or len(quotes) != 1
                    or type(quotes[0]) is not str or not quotes[0].strip() or len(quotes[0]) > MAX_QUOTE):
                continue
            found["S" + str(len(found) + 1)] = {
                "section": key, "project": project, "message": message, "paired": "project_id" in row,
                "at": row["posted_at_ts"], "quote": quotes[0], "source": row.get("source"), "group": row.get("group")}
            if len(found) >= MAX_ROWS:
                break
        if len(found) >= MAX_ROWS:
            break
    return found


def _duplicates(channel, data):
    rows = evidence(channel, data)
    recurring = Counter((r["project"], r["message"], r["at"], r["quote"]) for r in rows.values())
    return {key: r for key, r in rows.items() if recurring[r["project"], r["message"], r["at"], r["quote"]] > 1}


def material(db, patient, visit, channel, data, sources, target):
    """Only send exact recurring quotations. Keep real IDs, scope and version information on this Mac."""
    rows = _duplicates(channel, data)
    if not rows:
        return None
    posts = sorted({(r["project"], r["message"]) for r in rows.values()})
    hashes = sources.content_hashes(posts)
    if not all(hashes.get(post) for post in posts):
        return None
    inputs = {key: dict(post=posts.index((r["project"], r["message"])) + 1, section=r["section"], quote=r["quote"])
              for key, r in rows.items()}
    text = canonical(inputs).decode()
    if len(text) > PURPOSE.max_chars:
        return None
    revision = payload_hash([patient, visit["patient_version"], links.history_heads(db, patient_id=patient).get(patient),
                             channel.get("guidance_material_key"), channel.get("since"),
                             channel.get("project_ids"),
                             rows, [hashes[post] for post in posts], PURPOSE.digest(), target])
    return revision, {"rows": text}, rows


def display(rows, groups):
    """A stored group references sheet rows, not independent reports or a clinical conclusion."""
    return [{"quote": rows[group[0]]["quote"],
             "refs": [{"section": rows[key]["section"], "message_id": rows[key]["message"],
                       **({"project_id": rows[key]["project"]} if rows[key]["paired"] else {})}
                      for key in group]} for group in groups]


def targets(db, first, last, *, patient=None):
    """One home visit per patient, in appointment order. Facility visits and errands have their own sheet."""
    sql = f"""SELECT v.patient_id,v.visit_id,v.version,v.visit_date,v.staff_id,p.version AS patient_version
        FROM {CARE_VISITS} v JOIN patients p USING(patient_id)
        WHERE v.status='planned' AND v.visit_date BETWEEN ? AND ? AND p.status!='ended'
          AND v.kind GLOB 'pharmacy.*' AND v.kind!='pharmacy.online'
          AND NOT EXISTS (SELECT 1 FROM patient_residencies r WHERE r.patient_id=v.patient_id
                          AND r.started_on<=v.visit_date AND (r.ended_on IS NULL OR r.ended_on>=v.visit_date))"""
    params = [first, last]
    if patient is not None:
        sql += " AND v.patient_id=?"
        params.append(patient)
    sql += " ORDER BY v.visit_date,v.start_time IS NULL,v.start_time,v.visit_id"
    unique = {}
    for row in db.execute(sql, params):
        unique.setdefault(row["patient_id"], dict(row))
    return unique


def supplement(db, ctx, patient, channel, data, *, defer=False):
    """A failed optional read must never hide or replace a fixed row. No screen starts a worker."""
    actor = ctx.actor_context or {}
    if ctx.allowed is not None or not ctx.inference_runs or actor.get("auth_method") != "session":
        return
    try:
        if channel.get("guidance_key") and not channel.get("comparison_key"):
            return
        if homecare_settings.value(db, ctx.registry, PURPOSE.setting) is not True:
            data["digest_state"] = "disabled"
            return
        records.require_actor(db, actor.get("staff_id"))
        if PHARMACIST not in records.qualifications(db, actor["staff_id"]):
            return
        visit = targets(db, *site_dates(time.time()), patient=patient).get(patient)
        selected = channel.get("comparison_visit")
        if not visit or selected and any(selected.get(k) != visit[k] for k in ("visit_id", "version")):
            return
        if visit["staff_id"] not in (None, actor["staff_id"]) and not db.execute(
                "SELECT 1 FROM visit_staff WHERE visit_id=? AND staff_id=?",
                (visit["visit_id"], actor["staff_id"])).fetchone():
            return
        if defer:
            # The fixed rows never wait for optional model readiness, cached data or source hashes.
            data["digest_state"] = "deferred"
            return
        # Only an authorized reader may see the outcome, including a failure to check the cache.
        data["digest_state"] = "partial"
        cfg, root = load_config_checked(wait=False), ctx.inference_runs.root
        if cfg is None or contract.readiness(db, ctx.registry, CODE, cfg, root=root) != "ready":
            data["digest_state"] = "disabled"
            return
        cached = db.execute("SELECT * FROM pharmacy_brief_digests WHERE patient_id=?", (patient,)).fetchone()
        if not cached:
            data["digest_state"] = "pending" if _duplicates(channel, data) else "empty"
            return
        current = material(db, patient, visit, channel, data, ctx.care_events, contract.resolve(db, ctx.registry, CODE, cfg, root))
        if not current:
            data["digest_state"] = "partial" if _duplicates(channel, data) else "empty"
            return
        if lease.pending(cached, current[0], time.time()):
            data["digest_state"] = "pending"
            return
        if cached["state"] != "done":
            data["digest_state"] = "partial"
            return
        checked = accept(current[1], {"groups": strict_json(cached["groups_json"])})
        data["digest_state"] = "partial" if not checked else "available" if checked["groups"] else "empty"
        if checked and checked["groups"]:
            data["digest"] = display(current[2], checked["groups"])
            data["digest_at"] = cached["updated_at"]
    except (ValueError, KeyError, TypeError, AttributeError, OSError, sqlite3.Error, RuntimeError):
        return
