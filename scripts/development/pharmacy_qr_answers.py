"""印刷用の紙と複雑処方の正解。QR の生成器・解析器・登録処理から値を作らない。"""

_TWICE = "１日２回朝夕食後　服用"
_ONCE = "１日１回朝食後　服用"


def _drug(name, code, amount, unit="錠", *, instructions=(), prep=(), notes=(), restrictions=(), portions=None):
    """転記欄と原指示の対。薬品番号は各 RP 内で付ける。"""
    entered = {"name": name, "code_type": "receipt", "code": code, "amount": amount, "unit": unit,
               "potency": False, "supplements": [], "instructions": list(instructions), "prep": list(prep)}
    source = {"portions": portions, "portion_codes": ["", ""] if portions else None, "portions_conflict": None,
              "single": None, "single_count": None, "conversion": None, "supplements": list(notes),
              "change_restrictions": list(restrictions), "brand_preference": False}
    return entered, source


def _note(seq, kind, label, text, *, usage=False):
    return {"seq": seq, "kind": kind, "label": label, "text": text, "code": None, **({"site": None} if usage else {})}


def _rp(drugs, quantity, usage=_TWICE, frequency="2", *, forms=("1", "1"), unit="日分", current=None,
        instructions=(), prep=(), notes=()):
    """紙の剤形と転記用の剤形、処方の総数と今回量を区別する。"""
    block = {"drugs": [row for row, _ in drugs], "instructions": list(instructions), "prep": list(prep),
             "usage": {"name": usage, "quantity": current if current is not None else quantity, "unit": unit,
                       "form": forms[1], "frequency": frequency}}
    source = {"form": forms[0], "form_name": None, "quantity": quantity, "code_type": "1", "code": None,
              "split_total": quantity if current is not None else None, "split_current": current,
              "usage_supplements": list(notes), "drugs": [dict(row, seq=i) for i, (_, row) in enumerate(drugs, 1)]}
    return block, source


def _paper(*rps, hospital="合成診療所", institution_code="1219100003", department="合成科", prescriber="合成 医師",
           patient=("合成 空", "1998-08-17"), instructions=(), prep=(), split=None, note_prep=()):
    order = {"institution": {"name": hospital}, "prescriber": prescriber, "department": department,
             "issued_on": "2026-12-17", "rps": [block for block, _ in rps],
             "instructions": list(instructions), "prep": list(prep)}
    source = {"institution_code": institution_code, "expires_on": None, "refill_count": None, "split": split,
              "residual_instruction": None, "note_divided": False, "note_prep": list(note_prep),
              "rps": [dict(row, rp_no=i) for i, (_, row) in enumerate(rps, 1)]}
    return {"format": "rx", "version": "11", "prescriptions": [order], "source": source,
            "patient": {"name": patient[0], "birth_date": patient[1], "kana": ""}}


def single_paper():
    return _paper(_rp([_drug("", "690000001", "2")], 8))


def _quantities(conflict):
    """今回分と総量、朝夕の対象行、日量矛盾の有無が異なる7行の正解。"""
    first = _drug("合成先発錠５ｍｇ", "690000011", "2", portions=["1.5", "1.5"] if conflict else ["1.5", "0.5"],
                  instructions=["不均等服用 1.5、1.5" if conflict else "不均等服用 1.5、0.5", "後発品変更不可"],
                  notes=[_note(1, "3", "後発品変更不可", "後発品変更不可")], restrictions=["generic_prohibited"])
    if conflict:
        first[1]["portions_conflict"] = "sum_mismatch"
    half = _drug("合成薬B錠５ｍｇ", "690000002", "1", instructions=["1回服用量 1/2"])
    half[1].update(single="1/2", single_count=2)
    eye = _drug("合成点眼液", "690000010", "3", "容器", instructions=["単位変換係数 250"])
    eye[1]["conversion"] = "250"
    course = {"current": 14, "instructions": ["分割調剤 今回14／総数42"]}
    topical = {"forms": ("3", "5"), "unit": "調剤", "current": 1, "instructions": ["分割調剤 今回1／総数3"]}
    two = _rp([_drug("合成軟膏", "690000013", "10", "g")], 6, "合成外用", "", forms=("3", "5"),
              unit="調剤", current=2, instructions=["分割調剤 今回2／総数6"])
    two[0]["usage"]["quantity"] = 1
    two[0]["unresolved_quantity"] = "2"
    doc = _paper(
        _rp([first, half], 42, **course), two,
        _rp([_drug("合成軟膏Ｂ", "690000015", "20", "g")], 3, "合成外用", "", **topical),
        _rp([eye], 3, "合成点眼", "", **topical),
        _rp([_drug("合成薬A錠５ｍｇ", "690000001", "2")], 42, _ONCE, "1", **course),
        _rp([_drug("合成薬A錠５ｍｇ", "690000001", "1")], 42, "１日１回夕食後　服用", "1", **course),
        patient=("合成 花子", "1955-01-01"), split={"total": 3, "current": 1},
        instructions=["使用期限", "調剤する薬剤を減量した上で、保険医療機関へ情報提供", "分割調剤 3回中1回目"])
    doc["source"].update(expires_on="2026-12-20", residual_instruction="reduce_inform")
    doc["prescriptions"][0]["residual_instruction"] = "reduce_inform"
    return doc


def r09(name, book):
    """book は手帳標準見本の独立した正解。混在時も文書ごとに全欄を比べる。"""
    if name == "multi_independent":
        return [
            _paper(_rp([_drug("合成薬A錠", "690000001", "2")], 14),
                   hospital="合成内科医院", department="内科", prescriber="合成 太郎"),
            _paper(_rp([_drug("合成軟膏B", "690000002", "10", "g")], 1, "１日２回塗布", "",
                       forms=("3", "5"), unit="調剤"),
                   hospital="合成皮膚科診療所", institution_code="1219100004", department="皮膚科", prescriber="合成 次郎"),
        ]
    if name == "multi_page_append":
        drugs = [_drug("合成薬A錠5mg", "690000001", "2"), _drug("合成薬B錠10mg", "690000002", "1")]
        return [_paper(_rp(drugs, 14), hospital="合成総合病院", institution_code="1219100005",
                       department="在宅診療科", prescriber="合成 三郎")]
    if name == "split_separate":
        return [_paper(_rp([_drug("合成分割薬錠", "690000001", "1")], 30, _ONCE, "1", current=10,
                           instructions=["分割調剤 今回10／総数30"]),
                       instructions=[f"分割調剤 3回中{i}回目"], split={"total": 3, "current": i}) for i in (1, 2)]
    if name == "mixed_paper_book":
        drug = _drug("合成薬A錠5mg", "690000001", "2", instructions=["後発品変更不可"],
                     notes=[_note(1, "3", "後発品変更不可", "後発品変更不可")], restrictions=["generic_prohibited"])
        rp = _rp([drug], 14, instructions=["一包化"], prep=["one_pack"],
                 notes=[_note(1, "2", "一包化", "一包化", usage=True)])
        return [_paper(rp, patient=("合成 花子", "1955-01-01")), book]
    if name == "correction_and_book":
        drug = _drug("合成先発錠５ｍｇ", "690000011", "2", instructions=["含量規格変更不可"],
                     notes=[_note(1, "5", "含量規格変更不可", "含量規格変更不可")], restrictions=["strength_prohibited"])
        original = _paper(_rp([drug], 14), patient=("合成 花子", "1955-01-01"),
                          hospital="合成医療法人 合成病院", institution_code="1319100001", department="内科")
        order, = book["prescriptions"]
        order["dispensed_on"] = "2026-12-18"
        rp, = order["rps"]
        rp["drugs"][0].update(name="合成後発錠５ｍｇ", code="690000012", amount="2")
        rp["usage"].update(name=_TWICE, quantity=10)
        return [original, book]
    if name in ("mixed_versions", "duplicate_paper"):
        doc = _paper(_rp([_drug("合成先発錠５ｍｇ", "690000011", "2")], 14), patient=("合成 花子", "1955-01-01"),
                     instructions=["調剤する薬剤を減量した上で、保険医療機関へ情報提供"])
        doc["source"]["residual_instruction"] = "reduce_inform"
        doc["prescriptions"][0]["residual_instruction"] = "reduce_inform"
        return [doc]
    if name in ("paper_quantities", "conflicting_portions"):
        return [_quantities(name == "conflicting_portions")]
    if name == "unsupported_10_82":
        return []
    raise ValueError("scenario")


def complex_paper(case):
    """X16 の6系統と複合症例。自由文と構造化欄をそれぞれ独立に記す。"""
    if case == "crush":
        return _paper(_rp([_drug("合成徐放錠５ｍｇ", "690000011", "2", instructions=["粉砕"], prep=["crush"],
                                 notes=[_note(1, "2", "粉砕", "粉砕")])], 14))
    if case == "one_pack":
        drugs = [_drug("合成内服錠Ａ", "690000012", "1"),
                 _drug("合成吸湿錠Ｂ", "690000013", "1", instructions=["補足：別包・吸湿のため包外"],
                       notes=[_note(1, "", "補足", "別包・吸湿のため包外")])]
        return _paper(_rp(drugs, 14, _ONCE, "1", instructions=["一包化"], prep=["one_pack"],
                          notes=[_note(1, "2", "一包化", "一包化", usage=True)]))
    topical_notes = [_note(1, "6", "部位", "左前腕", usage=True), _note(2, "5", "用法の続き", "軟膏1:1混合", usage=True)]
    topical = {"forms": ("3", "5"), "unit": "調剤", "notes": topical_notes,
               "instructions": ["部位：左前腕", "用法の続き：軟膏1:1混合"]}
    if case == "topical_mix":
        drugs = [_drug("合成軟膏Ａ０．１％", "690000014", "10", "g"), _drug("合成ワセリン", "690000015", "10", "g")]
        return _paper(_rp(drugs, 1, "１日２回塗布", "", **topical))
    if case == "powder_mix":
        drug = _drug("合成散剤Ａ１０％", "690000016", "2", "g", portions=["0.5", "1.5"], instructions=["不均等服用 0.5、1.5"])
        return _paper(_rp([drug], 7, instructions=["用法の続き：乳糖賦形して分包"],
                          notes=[_note(1, "5", "用法の続き", "乳糖賦形して分包", usage=True)]))
    if case == "injection":
        return _paper(_rp([_drug("合成自己注射ペン", "690000017", "2", "本")], 1, "皮下注射　１日１回", "",
                          forms=("5", "4"), unit="調剤", instructions=["用法の続き：生食溶解して施用"],
                          notes=[_note(1, "5", "用法の続き", "生食溶解して施用", usage=True)]))
    pca = "麻薬PCA持続0.5mL/hロックアウト15分"
    if case == "narcotic_pca":
        return _paper(_rp([_drug("合成麻薬持続注射液", "690000018", "1", "袋")], 1, "持続皮下注射", "",
                          forms=("5", "4"), unit="調剤", instructions=["用法の続き：" + pca],
                          notes=[_note(1, "5", "用法の続き", pca, usage=True)]))
    if case == "combined":
        drug = _drug("合成複合錠Ａ", "690000019", "2", portions=["0.5", "1.5"], prep=["crush"],
                     instructions=["不均等服用 0.5、1.5", "粉砕", "後発品変更不可"], restrictions=["generic_prohibited"],
                     notes=[_note(1, "2", "粉砕", "粉砕"), _note(2, "3", "後発品変更不可", "後発品変更不可")])
        oral = _rp([drug], 14, current=7, instructions=["分割調剤 今回7／総数14", "隔日", "漸減", "用法の続き：" + pca],
                   notes=[_note(1, "3", "隔日", "隔日", usage=True), _note(2, "1", "漸減", "漸減", usage=True),
                          _note(3, "5", "用法の続き", pca, usage=True)])
        topical["instructions"].insert(0, "分割調剤 今回1／総数1")
        ointment = _rp([_drug("合成複合軟膏", "690000020", "10", "g")], 1, "１日２回塗布", "", current=1, **topical)
        return _paper(oral, ointment, instructions=["分割調剤 3回中1回目", "一包化"], prep=["one_pack"],
                      split={"total": 3, "current": 1}, note_prep=[{"seq": 1, "kind": "one_pack"}])
    raise ValueError("case")
