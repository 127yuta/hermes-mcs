"""患者のタグ（api/hc/tags・patient-tags・tag.create・tag.update・patient-tags.save）の handler と登録（#645）。"""
import homecare_registry
import homecare_tags as tags
from homecare_records import record_id as _id


def read_tags(db, params, ctx):
    """事業所のタグの一覧。どの患者に付いているかは含まない。"""
    return {"items": tags.catalogue(db)}


def read_patient_tags(db, params, ctx):
    """訪問票に出す1人の患者のタグと、付け外しで選べるタグ。"""
    return tags.of_patient(db, _id(params.get("patient")))


def write_create(db, body, op, ctx):
    """一覧にタグを足す。"""
    return {"record": tags.create(db, body.get("values"), actor=body.get("actor"))}


def write_update(db, body, op, ctx):
    """タグの名前を変えるか、無効・有効にする。"""
    return {"record": tags.update(db, _id(body.get("id")), body.get("values"), actor=body.get("actor"),
                                  expected_version=body.get("expected_version"))}


def write_patient(db, body, op, ctx):
    """患者に付けるタグを、画面が見た状態に対して入れ替える。"""
    return {"record": tags.save_for_patient(db, _id(body.get("patient")), body.get("tag_ids"),
                                            actor=body.get("actor"), expected_revision=body.get("expected_revision"))}


READS = {"tags": homecare_registry.read(read_tags, subject="reference"),
         "patient-tags": homecare_registry.read(read_patient_tags, subject="patient")}
WRITES = {
    "tag.create": homecare_registry.write(write_create, level="nonclinical_write"),
    "tag.update": homecare_registry.write(write_update, level="nonclinical_write"),
    "patient-tags.save": homecare_registry.write(write_patient, level="nonclinical_write"),
}
ROW_REFS = {}
DIRECT = frozenset(WRITES)
ERRORS = frozenset()
