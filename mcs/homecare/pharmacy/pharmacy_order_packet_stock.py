"""旧包の観察で明示的に選んだ残薬だけを、同じ訪問・現物・服用時点に戻す。"""
from collections import defaultdict
import json

from mcs_util import positive
import pharmacy_packet_evidence as packets
import pharmacy_residual_counts as counts


def _bindings(patient, rows):
    """同じ残薬を複数箇所で選んだ場合や複数日分の現物は、特定の包に割り振らない。"""
    selected = defaultdict(list)
    for row in rows:
        if (row["patient_id"] != patient or not row["current"] or row["cancelled"] or row["visit_cancelled"]
                or row["recorded_visit_date"] != row["visit_date"]):
            continue
        for target in row["targets"]:
            if positive(target.get("item_key")):
                selected[target["item_key"]].append((row, target))
    for key, entries in selected.items():
        if len(entries) != 1:
            continue
        (row, item), = entries
        packet = row.get("packet")
        if (not packet or row["source"] != "direct" or row["result"] != "set" or not packets._place_key(row)
                or packet["starts_on"] != packet["ends_on"] or not positive(item.get("item_version"))
                or not item.get("drug_code") or not item.get("code_system") or not packet.get("packet_id")):
            continue
        product = item["code_system"], item["drug_code"]
        matching = [t for t in row["targets"] if (t.get("code_system"), t.get("drug_code")) == product]
        lines = [t for t in matching if t.get("prescription_id")]
        if (len(matching) != 2 or len(lines) != 1 or lines[0]["stale"]
                or lines[0]["drug_name"] != item["drug_name"]):
            continue
        member = {k: lines[0].get(k) for k in packets._LINE_KEYS}
        if packet["members"].count(member) == 1:
            yield key, row, item, member


def linked(db, patient, rows):
    """同じ観察に結んだ現物の現在版をまとめて読む。観察自体の有効性は変更しない。"""
    bindings = list(_bindings(patient, rows))
    if not bindings:
        return []
    snapshot = counts.Counts(db, patient)
    actions = dict(db.execute("""SELECT item_key,action FROM pharmacy_residual_items
        WHERE patient_id=? AND item_key IN (SELECT value FROM json_each(?))""",
                              (patient, json.dumps([key for key, *_ in bindings]))))
    result = []
    for key, row, target, line in bindings:
        item = snapshot.rows.get(key)
        if (not item or item["removed"] or item["visit_id"] != row["visit_id"] or item["visit_status"] == "cancelled"
                or item["version"] < target["item_version"] or not item["unit"]
                or any(item[k] != target[k] for k in ("drug_code", "code_system", "drug_name"))):
            continue
        review = snapshot.review(key)
        result.append(dict(target=line, observation_id=row["observation_id"], observation_version=row["version"],
                           day=row["packet"]["starts_on"], timing=row["timing"], place=row["place"].strip(),
                           place_kind=row["place_kind"], item_key=key, item_version=item["version"], unit=item["unit"],
                           planned=not item["taken_at"] and actions[key] in ("return", "take_back"),
                           taken_at=item["taken_at"], taken_quantity=item["taken_quantity"],
                           recounted_on=review["recounted_on"], used_quantity=review["used_quantity"]))
    return result
