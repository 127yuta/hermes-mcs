"""#1735 C02・#1865 剤分離案に、薬剤師が指定した今回分の期間を渡す。すべて合成の純粋計算。

1/4〜1/31 の28日分を、服用全体を保って残薬を先に使う(1/11〜1/31)か、服用を短くする(1/4〜1/24)かは
指定された日付で区別する。回答の認証と根拠の再照合、公開 API はここでは通らない。
"""
from unittest import TestCase

from test_pharmacy_rp_split_plan import _case, _check, _paper, _shorten

START, END = "2027-01-04", "2027-01-31"
KEEP = {"started_on": "2027-01-11", "ended_on": END, "days": 21}  # 開始だけを後ろへ
SHORT = {"started_on": START, "ended_on": "2027-01-24", "days": 21}  # 終了だけを前へ


def _new(drugs, **fields):
    case = _case(drugs, **fields)
    for row in case["rx"]["lines"]:
        row.update(started_on=START, ended_on=END, usage="1日2回朝夕食後")
    return case


def _with(case, supplies, *unspecified):
    """回答対象にして、指定がある行には今回分の期間を渡す。"""
    case = _shorten(dict(case, adjustments={}), *supplies, *unspecified)
    for pos, supply in supplies.items():
        case["adjustments"][pos] = {"supply": dict(supply)}
    return case


def _periods(plan):
    return [(row["drug_code"], row["rp_no"], row["days"], row["started_on"], row["ended_on"])
            for row in plan["lines"]]


class SupplyPeriod(TestCase):
    def test_one_drug_keeps_the_course_or_shortens_it_as_stated(self):
        for supply in (KEEP, SHORT):
            with self.subTest(supply=supply):
                case = _new("A")
                baseline = _check(case)["lines"]
                plan = _check(_with(case, {1: supply}))
                self.assertEqual(plan["lines"], [dict(baseline[0], **supply)])
                self.assertEqual((plan["review"], plan["adjustments"][0]["prescribed_days"]), (["lines.1.period"], 21))

    def test_recorded_limit_allows_using_the_supply_later_but_not_an_earlier_end(self):
        for note in ("1/31で終了", "１月３１日まで服用", "1/31終了", "1/31に終了", "1/31で服用終了"):
            with self.subTest(note=note):
                case = _new("A")
                case["rx"]["lines"][0]["comment"] = note
                self.assertEqual(_periods(_check(_with(case, {1: KEEP}))), [("A", 1, 21, "2027-01-11", END)])
                _check(_with(case, {1: SHORT}), "adjustments.1.supply")

    def test_two_drugs_change_only_the_answered_row_and_keep_links(self):
        case = _new("AB")
        rx = case["rx"]
        rx["prep_groups"] = [dict(group_no=1, kind="one_pack", timings=["morning"], positions=[1, 2])]
        rx["instructions"] = [dict(kind="packing", targets=[dict(scope="prescription")], status="confirmed",
                                   value={"method": "one_pack"})]
        baseline = _check(case)
        plan = _check(_with(case, {1: KEEP}))
        a, b = baseline["lines"]
        self.assertEqual(plan["lines"], [dict(a, **KEEP), dict(b, rp_no=2)])
        for key in ("prep_groups", "mixes", "review_instructions"):
            self.assertEqual(plan[key], baseline[key])
        self.assertEqual([(t["old_line"], t["line_no"], t["original_line"]) for t in plan["trace"]],
                         [(1, 1, 1), (2, 2, 2)])

    def test_three_drugs_split_by_period_and_never_join_an_unspecified_one(self):
        case = _new("ABC")
        plan = _check(_with(case, {1: KEEP, 2: SHORT}))
        self.assertEqual(_periods(plan), [("A", 1, 21, "2027-01-11", END), ("B", 2, 21, START, "2027-01-24"),
                                          ("C", 3, 28, START, END)])
        # 同じ21日でも、期間を指定しない薬は終了日が未確定のままで別の剤になる。
        plan = _check(_with(case, {1: KEEP}, 2, 3))
        self.assertEqual(_periods(plan), [("A", 1, 21, "2027-01-11", END), ("B", 2, 21, START, None),
                                          ("C", 2, 21, START, None)])
        # 同じ期間の2薬は1剤にまとまり、表示順も保つ。
        plan = _check(_with(case, {1: KEEP, 3: KEEP}))
        self.assertEqual([(t["old_line"], t["line_no"], t["rp_no"]) for t in plan["trace"]],
                         [(1, 1, 1), (2, 3, 2), (3, 2, 1)])

    def test_the_same_period_never_joins_different_original_rps(self):
        plan = _check(_with(_new("AB", rps=[1, 2]), {1: KEEP, 2: KEEP}))
        self.assertEqual([(row["rp_no"], row["started_on"]) for row in plan["lines"]],
                         [(1, "2027-01-11"), (2, "2027-01-11")])

    def test_without_supply_the_existing_plan_is_unchanged(self):
        plan = _check(_shorten(_new("AB"), 1))
        self.assertEqual(_periods(plan), [("A", 1, 21, START, None), ("B", 2, 28, START, END)])

    def test_mixed_drugs_need_the_same_period(self):
        case = _new("AC")
        for row in case["rx"]["lines"]:
            row["mix_no"] = 1
        case["rx"]["mixes"] = [dict(mix_no=1, rp_no=1, ratio_text="2:1")]
        _check(_with(case, {1: KEEP, 2: SHORT}), "mixes.1.rp_no")
        _check(_with(case, {1: KEEP}, 2), "mixes.1.rp_no")
        plan = _check(_with(case, {1: KEEP, 2: KEEP}))
        self.assertEqual(([row["rp_no"] for row in plan["lines"]], plan["mixes"][0]["ratio_text"]), ([1, 1], ""))

    def test_inconsistent_supply_returns_no_plan(self):
        bad = [
            dict(KEEP, days=20, started_on="2027-01-12"),  # 回答の日数と違う
            dict(KEEP, started_on="2027-01-10"),  # 日数と終了が合わない
            dict(started_on="2027-01-05", ended_on="2027-01-25", days=21),  # 開始も終了も動く
            dict(started_on="2027-01-18", ended_on="2027-02-07", days=21),
            dict(KEEP, days=21.0), dict(KEEP, days=True), dict(KEEP, started_on="2027-1-11"),
            dict(KEEP, ended_on=None), dict(KEEP, note=""), {"days": 21}, None,
        ]
        for supply in bad:
            with self.subTest(supply=supply):
                case = _with(_new("A"), {1: KEEP})
                case["adjustments"][1]["supply"] = supply
                _check(case, "adjustments.1.supply")

    def test_original_period_must_be_complete_and_consistent(self):
        for change in (dict(ended_on=None), dict(ended_on="2027-01-30"), dict(started_on=None)):
            with self.subTest(change=change):
                case = _new("A")
                case["rx"]["lines"][0].update(change)
                _check(_with(case, {1: KEEP}), "adjustments.1.supply")

    def _refused(self, change):
        for supply in (KEEP, SHORT):
            with self.subTest(supply=supply):
                case = _new("AB", rps=[1, 2])  # 同じ剤の薬は用法と間隔が共通なので分ける
                change(case["rx"])
                _check(_with(case, {1: supply}), "adjustments.1.supply")

    def test_interval_and_free_text_schedules_cannot_move_or_shorten_by_date(self):
        def line(**fields):
            return lambda rx: rx["lines"][0].update(fields)

        def supplement(kind, text):
            return lambda rx: rx["lines"][0]["direction"].update(supplements=[dict(kind=kind, text=text)])

        changes = {
            "隔日の間隔": line(interval_days=2),
            "補足の隔日": supplement("3", "隔日"),
            "段階の補足": supplement("1", "合成の段階指示"),
            "未分類の補足": supplement("5", "合成の補足"),
            **{text: line(usage=text) for text in ("不定期", "合成用法", "隔日朝食後", "週1回月曜", "7日服用7日休薬", "漸減", "頓服")},
            **{"備考の" + text: line(comment=text) for text in ("隔日", "月・水・金のみ", "透析日のみ", "7日服用・7日休み")},
            "時点と回数の矛盾": line(timings=["morning"]),
            "1日量なし": line(daily_quantity=None),
        }
        for name, change in changes.items():
            with self.subTest(schedule=name):
                self._refused(change)
        # 期間を指定しない分離案は、従来どおり作る。
        case = _new("AB", rps=[1, 2])
        case["rx"]["lines"][0]["interval_days"] = 2
        self.assertEqual(_periods(_check(_shorten(case, 1))), [("A", 1, 21, START, None), ("B", 2, 28, START, END)])

    def test_structured_instructions_must_be_plain_daily_over_both_periods(self):
        def instruct(status="confirmed", value=None, **bounds):
            item = dict(kind="schedule", status=status, targets=[dict(scope="line", number=1)],
                        value=value or {"pattern": "daily"}, **bounds)
            return lambda rx: rx.update(instructions=[item])

        for name, change in {
                "隔日": instruct(value={"pattern": "every_other_day"}),
                "曜日": instruct(value={"pattern": "weekdays", "weekdays": ["mon"]}),
                "未確認": instruct(status="unknown"),
                "読めない指示欄": None}.items():
            with self.subTest(instruction=name):
                if name == "読めない指示欄":
                    case = _with(_new("A"), {1: KEEP})
                    case["rx"]["instructions"] = None
                    _check(case, "adjustments.1.supply")
                else:
                    self._refused(change)
        # 元の期間の端を明記した連日指示は、その端を動かす指定と両立しない。
        for bounds, supply in ((dict(starts_on=START), KEEP), (dict(ends_on=END), SHORT)):
            with self.subTest(bounds=bounds):
                case = _new("A")
                instruct(**bounds)(case["rx"])
                _check(_with(case, {1: supply}), "adjustments.1.supply")
        # 端の指定がない連日指示は、両方の指定を妨げない。
        for supply in (KEEP, SHORT):
            case = _new("A")
            instruct()(case["rx"])
            self.assertEqual(_periods(_check(_with(case, {1: supply}))),
                             [("A", 1, 21, supply["started_on"], supply["ended_on"])])

    def test_untranscribed_original_schedule_blocks_only_its_own_row(self):
        case = _new("AB")
        _paper(case["rx"], usage_supplements=[{"kind": "5", "text": "隔日"}])
        _check(_with(case, {1: KEEP}), "adjustments.1.supply")
        self.assertEqual([row["started_on"] for row in _check(_with(case, {2: KEEP}))["lines"]],
                         [START, "2027-01-11"])

    def test_other_line_kinds_stay_outside_the_answer(self):
        for kind in ("injection", "topical", "prn", "other"):
            with self.subTest(kind=kind):
                case = _with(_new("A"), {1: KEEP})
                case["rx"]["lines"][0]["line_kind"] = kind
                _check(case, "lines.1.days")

    def test_supply_is_only_for_a_row_whose_days_the_answer_changes(self):
        whole = {"started_on": START, "ended_on": END, "days": 28}
        case = _with(_new("AB"), {1: KEEP})
        case["adjustments"][2] = {"supply": dict(KEEP)}
        _check(case, "adjustments.2.supply")  # 回答にない行
        case["answer"]["days_by_line"][2] = 28
        case["adjustments"][2] = {"supply": whole}
        _check(case, "adjustments.2.supply")  # 日数を変えない行
        _check(dict(case, answer=None, adjustments={1: {"supply": dict(KEEP)}}), "adjustments.1.supply")
        # 上限を超える回答は、期間を見る前に従来どおり止まる。
        over = _with(_new("A"), {1: KEEP})
        over["answer"]["days_by_line"][1] = 29
        _check(over, "lines.1.days")
