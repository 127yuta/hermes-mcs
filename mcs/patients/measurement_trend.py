"""同じ条件で測った値を、測定日が原文で確かなものだけ測定日の順に並べる。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import unicodedata

from clinical_medication_text import fold_surface
import measurement_reader
from mcs_util import strict_json
from site_time import JST

KIND = 'measurement_trend_v1'
MAX_POINTS = 6
# The single-post readers refuse a post in these states; one such post anywhere leaves the relation between posts unknown.
_UNSETTLED = ('deleted', 'incomplete', 'truncated', 'correction_candidates', 'invalid_items')
_TEXT_FIELDS = ('key', 'measured_on', 'condition', 'unit', 'content_hash')


def _number(value):
    if type(value) in (int, float):
        return float(value)
    try:
        return float(unicodedata.normalize('NFKC', value)) if isinstance(value, str) else None
    except ValueError:
        return None


def read(db, project_id, *, cfg, now) -> dict:
    """``{message_id: [series]}`` for each post whose reading continues earlier ones.

    A series holds source-bound readings of one item written with one condition and unit, by written
    measurement day and ending at the post's own reading. No series is returned when the patient-wide
    reader cannot examine every post, or when one day carries two different values.
    """
    try:
        got = measurement_reader.read_measurements(db, project_id, cfg=cfg)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return {}                   # an unreadable record leaves the card without a series, never without the card
    coverage = got['coverage']
    if (coverage.get('reader_state') != 'bounded' or coverage.get('scope_state') != 'observed'
            or any(coverage.get(key) for key in _UNSETTLED)
            or got['projection_coverage'].get('invalid_count')):
        return {}
    today = datetime.fromtimestamp(now, JST).date().isoformat()
    groups = {}
    for item in got['records']:
        if (item.get('state') not in ('observed', 'history') or item.get('subject') != 'patient'
                or item.get('verification') != 'quote_supported' or _number(item.get('value')) is None
                or not all(isinstance(item.get(key), str) and item[key] for key in _TEXT_FIELDS)
                or item['measured_on'] > today):
            continue
        signature = (item['kind'], item['key'], fold_surface(item['condition']), fold_surface(item['unit']))
        groups.setdefault(signature, []).append(item)
    found = {}
    for items in groups.values():
        days = {}
        for item in sorted(items, key=lambda item: item['message_id']):
            days.setdefault(item['measured_on'], []).append(item)
        if any(len({_number(item['value']) for item in same}) > 1 for same in days.values()):
            continue                # different records of one day: which one stands is not decided here
        points = [{'day': day, 'value': same[0]['value'] if isinstance(same[0]['value'], str)
                   else format(same[0]['value'], 'g'),
                   'message_id': same[0]['message_id'], 'content_hash': same[0]['content_hash']}
                  for day, same in sorted(days.items())]
        for item in items:
            history = [point for point in points if point['day'] <= item['measured_on']][-MAX_POINTS:]
            if len(history) < 2:
                continue
            series = {'kind': item['kind'], 'key': item['key'], 'name': item.get('name'),
                      'unit': item['unit'], 'condition': item['condition'], 'points': history}
            if series not in found.setdefault(item['message_id'], []):
                found[item['message_id']].append(series)
    return found


def _analyses(db, message_ids):
    """``{message_id: identity}`` of each post's source and of the analysis results a reading is taken from."""
    message_ids = list(message_ids)
    # Rows come back by the position of the requested id (json_each.key), so each id is compared
    # by SQLite exactly as a lookup of that one id would compare it, whatever its Python type.
    # CROSS JOIN keeps the id list as the outer loop, so each id is an index lookup.
    ids = json.dumps(message_ids)
    sources = {row[0]: list(row[1:]) for row in db.execute(
        "SELECT j.key,m.content_hash,m.body_state FROM json_each(?) j "
        "CROSS JOIN messages m ON m.message_id=j.value", (ids,))}
    results = {}
    for row in db.execute("SELECT j.key,a.artifact_id,a.kind,a.created_at,length(a.content) FROM json_each(?) j "
                          "CROSS JOIN artifacts a ON a.message_id=j.value "
                          "WHERE a.kind IN ('extract_v1','extract_llm') ORDER BY a.artifact_id", (ids,)):
        results.setdefault(row[0], []).append(list(row[1:]))
    return {message_id: hashlib.sha256(json.dumps([sources.get(index), results.get(index, [])],
                                                  separators=(',', ':')).encode()).hexdigest()
            for index, message_id in enumerate(message_ids)}


def _analysis(db, message_id):
    """Identity of a post's source and of the analysis results a reading is taken from."""
    return _analyses(db, [message_id])[message_id]


def _stored_records(db, message_ids):
    """``{message_id: (project_id, analysis, series)}`` of each post's stored record, or ``(None, None, [])``."""
    message_ids = list(message_ids)
    rows = {}
    # Matched by the position of the requested id, as in _analyses.
    for row in db.execute("SELECT j.key,a.project_id,CASE WHEN length(a.content)<=16384 THEN a.content END,a.meta "
                          "FROM json_each(?) j CROSS JOIN artifacts a ON a.message_id=j.value "
                          "JOIN messages m ON m.message_id=a.message_id AND m.project_id=a.project_id "
                          "WHERE a.kind=? ORDER BY a.artifact_id",
                          (json.dumps(message_ids), KIND)):
        found = rows.setdefault(row[0], [])
        if len(found) < 2:          # two rows already make the record ambiguous
            found.append(row[1:])
    return {message_id: _stored_record(rows.get(index, [])) for index, message_id in enumerate(message_ids)}


def _stored_record(rows):
    if len(rows) != 1:
        return None, None, []
    try:
        series, meta = strict_json(rows[0][1]), strict_json(rows[0][2])
    except (ValueError, TypeError, RecursionError):
        return None, None, []
    if not isinstance(series, list) or not isinstance(meta, dict) or not isinstance(meta.get('analysis'), str):
        return None, None, []
    return rows[0][0], meta['analysis'], series


def _stored(db, message_id):
    """``(project_id, analysis, series)`` of the post's stored record, or ``(None, None, [])``."""
    return _stored_records(db, [message_id])[message_id]


def freeze(db, project_id, message_ids, *, cfg, now) -> None:
    """Store each post's series once per analysis result, inside the caller's transaction.

    A post is read again only when its own source or analysis result changed. Later posts and
    reprocessed earlier posts never refresh a stored series; ``frozen`` drops one whose sources changed.
    """
    message_ids = list(message_ids)
    stale = {}
    # The loop's writes touch only this kind's row of the post at hand, never another post's
    # inputs, so both are read once up front.
    analyses, stored = _analyses(db, message_ids), _stored_records(db, message_ids)
    for message_id in message_ids:
        analysis = analyses[message_id]
        _, stored_for, series = stored[message_id]
        if stored_for != analysis:
            stale[message_id] = analysis
        elif series and (standing := _standing(db, project_id, series)) != series:
            # a value of an edited or deleted post does not stay stored with another post
            db.execute("UPDATE artifacts SET content=? WHERE kind=? AND message_id=?",
                       (json.dumps(standing, ensure_ascii=False), KIND, message_id))
    if not stale:
        return
    found = read(db, project_id, cfg=cfg, now=now)
    for message_id, analysis in stale.items():
        db.execute("DELETE FROM artifacts WHERE kind=? AND message_id=?", (KIND, message_id))
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (KIND, project_id, message_id, json.dumps(found.get(message_id, []), ensure_ascii=False),
                    'display', json.dumps({'analysis': analysis}), now))


def _standing(db, project_id, stored):
    """The series whose every reading is still in an unchanged, undeleted post of the patient."""
    try:
        sources = sorted({point['message_id'] for series in stored for point in series['points']})
        current = dict(db.execute(
            "SELECT message_id,content_hash FROM messages WHERE project_id=? AND body_state='full' "
            "AND message_id IN (SELECT value FROM json_each(?))", (project_id, json.dumps(sources))))
        return [series for series in stored
                if all(current.get(point['message_id']) == point['content_hash'] for point in series['points'])]
    except (KeyError, TypeError):
        return []


def frozen(db, message_id) -> list:
    """The post's stored series whose every reading still stands in an unchanged, undeleted post."""
    project_id, analysis, stored = _stored(db, message_id)
    if not stored or analysis != _analysis(db, message_id):
        return []
    return _standing(db, project_id, stored)
