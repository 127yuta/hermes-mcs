"""Synthetic edits change one property at a time to check correction specificity."""
import unittest

from clinical_measurement_review import review_vitals
import extract_validation


class VitalComparison(unittest.TestCase):
    def test_disclaimed_readings_neither_ground_nor_compete_with_the_patient_reading(self):
        readings = {"bt": 36.5}
        current = "本人の体温３６．５℃。"
        for quote in ("「本人の体温36.5℃、記載は誤りです」", "「本人の体温36.5℃。記載は誤りです」",
                      "『本人の体温36.5℃』", "「本人の体温36.5℃、食事済み」", "「本人の体温37.5℃。」"):
            for report in ("との報告はありません。", "との報告を待っています。",
                           "との報告がありました。その報告を撤回します。"):
                unconfirmed = quote + report
                with self.subTest(unconfirmed=unconfirmed):
                    review, = review_vitals(unconfirmed, readings)
                    self.assertEqual((review.decision, review.reason, review.candidate),
                                     ("hold", "value_or_label", None))
                    self.assertFalse(review_vitals(unconfirmed, {}))
                    for body in (current + unconfirmed, unconfirmed + current):
                        self.assertEqual(review_vitals(body, readings)[0].decision, "supported")
                    for other in ("母の体温36.5℃。", "昨日の体温36.5℃。", "本人の体温36.5mg。"):
                        self.assertEqual(review_vitals(unconfirmed + other, readings)[0].decision, "hold")

        received = "「本人の体温36.5℃」との報告がありました。"
        self.assertEqual(review_vitals(received, readings)[0].decision, "supported")
        self.assertEqual(review_vitals(current + received, readings)[0].reason, "ambiguous")
        for other in ("母の体温36.5℃", "昨日の体温36.5℃", "本人の体温36.5mg", "本人の体温36.5℃、記載は誤りです"):
            with self.subTest(other=other):
                self.assertEqual(review_vitals(f"「{other}」との報告がありました。", readings)[0].decision, "hold")
        pressure = "「血圧１３２／８０mmHg」との報告はありません。本人の血圧132/80mmHg。"
        self.assertEqual(review_vitals(pressure, {"sbp": 132, "dbp": 80})[0].decision, "supported")

    def test_received_time_does_not_supply_a_second_measurement(self):
        quote = "「本人の体温36.5℃」との報告"
        for tail in ("が先ほど届きました。", "を先程受けました。", "が本日午後2時半ごろありました。",
                     "が14:20に入りました。", "を９：３０に確認しました。"):
            with self.subTest(tail=tail):
                body = quote + tail + "『本人の脈拍70回/分』との連絡も今しがたありました。"
                reviews = review_vitals(body, {"bt": 36.5, "hr": 70})
                self.assertEqual([(v.key, v.decision) for v in reviews], [("bt", "supported"), ("hr", "supported")])
                self.assertFalse(review_vitals(body, {}))
        for tail in ("が先ほど届きませんでした。", "を先ほど受けたか確認中です。", "が14:20に届いたら確認します。",
                     "が14:20に届きましたか？", "が14:20に届きました。その報告は撤回済みです。",
                     "が14:20に届きましたが、本人の体温37.5℃。", "が25:80に届きました。"):
            with self.subTest(tail=tail):
                self.assertEqual(review_vitals(quote + tail, {"bt": 36.5})[0].decision, "hold")

    def test_bare_withdrawal_applies_only_immediately_after_the_report(self):
        for gap in ("", "食事を終えました。"):
            report = "体温36.5℃。" + gap + "「体温は誤り」との報告がありましたが、"
            for tail, expected in (("撤回します。", "supported"), ("撤回しません。", "hold"),
                                   ("撤回してください。", "hold"), ("訪問を撤回します。", "hold"),
                                   ("訪問を予定しました。撤回します。", "hold"), ("別の報告がありました。撤回します。", "hold"),
                                   ("その報告を撤回したとの連絡がありました。", "supported"),
                                   ("その報告を撤回するとの連絡を待っています。", "hold")):
                with self.subTest(gap=gap, tail=tail):
                    self.assertEqual(review_vitals(report + tail, {"bt": 36.5})[0].decision, expected)

    def test_report_predicate_governs_the_whole_quoted_correction(self):
        for gap in ("", "食事を終えました。"):
            base = "脈拍72回/分。体温36.5℃。" + gap
            for statement in ("『体温は誤り、脈拍は正しい』", "「脈拍は正しい、体温は誤り」",
                              "「体温は誤りでした、脈拍は正しい。」", "「体温の記録を撤回します」",
                              "体温は誤り、脈拍は正しい", "体温は誤り"):
                for report, expected in (("との報告はありません。", "supported"),
                                         ("という連絡を待っています。", "supported"),
                                         ("との報告がありました？", "supported"),
                                         ("という連絡がありました。その連絡を撤回します。", "supported"),
                                         ("との報告があったので、変化があれば連絡をお願いします。その報告を撤回します。", "supported"),
                                         ("との報告がありましたが、その報告は誤りでした。", "supported"),
                                         ("との報告がありましたが、その報告は誤りではありません。", "hold"),
                                         ("との報告がありました。別の報告は誤りでした。", "hold"),
                                         ("との報告がありました。別の報告も届きました。その報告は誤りです。", "hold"),
                                         ("との報告です。", "hold"),
                                         ("とのことです。", "hold"),
                                         ("との報告がありました。", "hold"),
                                         ("という連絡を受けました。", "hold")):
                    body = base + statement + report
                    with self.subTest(body=body):
                        results = review_vitals(body, {"bt": 36.5, "hr": 72})
                        self.assertEqual({x.key: x.decision for x in results}, {"bt": expected, "hr": "supported"})
                        self.assertIsNone(results[0].candidate)
            body = base + "「体温は誤り、脈拍は正しい」との報告はありません。体温の測定値を訂正します。"
            review, = review_vitals(body, {"bt": 36.5})
            self.assertEqual(review.decision, "hold")

    def test_short_retraction_before_an_independent_measurement_clause(self):
        statement = "体温は誤り、脈拍は正しいです。"
        result, = review_vitals("体温36.5℃。食事を終えました。" + statement, {"bt": 36.5})
        self.assertEqual((result.decision, result.reason, result.candidate), ("hold", "possible_correction", None))

        readings = {"bt": 36.5, "hr": 72}
        for gap in ("", "食事を終えました。"):
            for correction in (statement, "体温は間違い, 心拍数は正しいです。", "体温を訂正、脈拍は正しいです。",
                               "体温は誤りでした、脈拍は正しいです。", "脈拍は正しく、体温は誤記です。",
                               "脈拍は正しいですが、体温は誤りです。", "体温の記録は誤り、食事は済みました。",
                               "体温は誤り、脈拍は間違いがありません。", "体温は誤り、脈拍に誤りはありません。"):
                body = "体温36.5℃。脈拍72回/分。" + gap + correction
                with self.subTest(body=body):
                    results = review_vitals(body, readings)
                    self.assertEqual({x.key: x.decision for x in results}, {"bt": "hold", "hr": "supported"})
        for notice in ("昨日の体温は誤り、脈拍も誤りです。", "母の体温は誤り、脈拍も誤りです。",
                       "体温の訂正、追記はありません。", "体温の訂正、脈拍の追記はありません。",
                       "体温は誤り、との報告はありません。", "体温は誤り、確認はまだです。",
                       "体温は誤りかもしれず、脈拍は正しいです。"):
            body = "体温36.5℃。脈拍72回/分。食事を終えました。" + notice
            with self.subTest(body=body):
                self.assertEqual([x.decision for x in review_vitals(body, readings)], ["supported", "supported"])

    def test_a_list_of_changes_shares_its_negative_predicate(self):
        for separator in ("、", "。", "。脈拍72回/分。"):
            for statement in ("体温の訂正、追記はありません。", "体温の訂正, 追記なし。",
                              "体温の撤回、訂正は不要です。", "体温の誤記や訂正はありません。"):
                body = f"体温36.5℃{separator}{statement}"
                with self.subTest(body=body):
                    review, = review_vitals(body, {"bt": 36.5})
                    self.assertEqual(review.decision, "supported")
                    self.assertFalse(review_vitals(body, {}))

        base = "体温36.5℃。脈拍72回/分。"
        for statement in ("体温の訂正。", "体温の撤回。", "先ほどの体温は誤り。",
                          "体温を訂正します、追記はありません。", "体温は誤りでした、脈拍は正しいです。",
                          "体温の訂正、追記はありません。先ほどの体温を撤回します。"):
            with self.subTest(statement=statement):
                result, = review_vitals(base + statement, {"bt": 36.5})
                self.assertEqual(result.decision, "hold")
                self.assertIsNone(result.candidate)
        self.assertFalse(review_vitals("体温36.5℃。訂正、追記はありません。", {}))

    def test_later_named_retraction_holds_only_the_referenced_measurement(self):
        for statement, key, raw, label in (
                ("体温36.5℃", "bt", {"bt": 36.5}, "体温"),
                ("血圧132/80mmHg", "bp", {"sbp": 132, "dbp": 80}, "血圧"),
                ("脈拍72回/分", "hr", {"hr": 72}, "心拍数"),
                ("呼吸数20回/分", "rr", {"rr": 20}, "呼吸数"),
                ("SpO2 96%", "spo2", {"spo2": 96}, "酸素飽和度"),
                ("血糖100mg/dL", "bs", {"bs": 100}, "血糖値")):
            for correction in (f"先ほどの{label}は誤りです。", f"{label}の記載を撤回します。",
                               f"再確認しました。{label}の測定値を取り消しました。"):
                body = f"{statement}。食事を終えました。{correction}"
                with self.subTest(body=body):
                    result, = review_vitals(body, raw)
                    self.assertEqual((result.key, result.decision, result.reason), (key, "hold", "possible_correction"))
                    self.assertIsNone(result.candidate)
        body = "体温36.5℃。脈拍72回/分。先ほどの体温は誤りです。"
        results = review_vitals(body, {"bt": 36.5, "hr": 72})
        self.assertEqual({x.key: x.decision for x in results}, {"bt": "hold", "hr": "supported"})

    def test_distant_generic_or_unrelated_retraction_does_not_cancel_a_reading(self):
        for tail in ("この値は誤りです。", "訂正します。", "先ほどの脈拍は誤りです。", "母の体温は誤りです。",
                     "母は、体温の記載を撤回します。", "昨日の体温は誤記でした。", "体温は誤りではありません。",
                     "体温の記載は訂正しません。", "体温は誤りですか？", "体温は正しいですが、訪問時間は誤りです。"):
            body = "体温36.5℃。脈拍72回/分。" + tail
            with self.subTest(body=body):
                result, = review_vitals(body, {"bt": 36.5})
                self.assertEqual(result.decision, "supported")

    def test_explicit_correction_is_an_alternative_with_original_offsets(self):
        for label, before, after, unit, old, new in (
                ("体温", "３８．５", "３６．５", "℃", {"bt": 38.5}, {"bt": 36.5}),
                ("脈拍", "72", "82", "回/分", {"hr": 72}, {"hr": 82}),
                ("呼吸数", "20", "16", "回／分", {"rr": 20}, {"rr": 16}),
                ("ＳｐＯ２", "93", "96", "％", {"spo2": 93}, {"spo2": 96}),
                ("血糖", "100", "120", "mg/dL", {"bs": 100}, {"bs": 120}),
                ("血圧", "132/80", "120/75", "mmHg", {"sbp": 132, "dbp": 80}, {"sbp": 120, "dbp": 75}),
                ("血圧", "１３２／８０", "１２０／８０", "", {"sbp": 132, "dbp": 80}, {"sbp": 120, "dbp": 80})):
            for link, end in (("ではなく、", "です"), ("は誤り。正しくは", ""), ("から", "に訂正しました"),
                              ("、正しくは" + label, "")):
                body = f"本人の{label}は{before}{unit}{link}{after}{unit}{end}。"
                with self.subTest(body=body):
                    prior = old.copy()
                    review, = review_vitals(body, old)
                    self.assertEqual(review.decision, "correction")
                    self.assertEqual(review.candidate.numbers, tuple(new.values()))
                    self.assertEqual(body[slice(*review.candidate.span)], after)
                    self.assertEqual(body[slice(*review.superseded.span)], before)
                    self.assertEqual(old, prior)
                    self.assertEqual(review_vitals(body, new)[0].decision, "supported")
                    self.assertEqual(review_vitals(body, {})[0].decision, "missing")

    def test_approved_validation_is_still_separate(self):
        body = "訂正します。本人の体温は38.5℃ではなく、36.5℃です。"
        old = {"vitals": {"bt": 38.5}}
        self.assertEqual(extract_validation.validate(old, body)["vitals"], old["vitals"])
        self.assertEqual(review_vitals(body, old["vitals"])[0].candidate.numbers, (36.5,))
        self.assertEqual(old, {"vitals": {"bt": 38.5}})

    def test_wrong_scope_unit_or_ambiguity_never_supplies_a_number(self):
        statement = "体温は38.5℃ではなく、36.5℃。"
        for body in ("家族の" + statement, "昨日の" + statement, "体温計が故障。" + statement,
                     statement + "訂正を取り消します。", statement + "体温は37.5℃。", statement * 2,
                     "体温は38.5℃は誤り。正しくは母の体温36.5℃。", "体温38.5℃。測定値は誤り。",
                     "体温38.5℃から36.5℃に低下。", "体温は38.5mgです。", "体温38.5錠。", "体温38.5℃台。",
                     "体温38.5℃以上。", "体温38.5℃〜39℃。", "体温は38.5℃。体温は37.5℃。",
                     *("体温38.5℃ではなく、" + tail for tail in (
                         "36.5℃なら連絡。", "36.5℃？", "36.5℃の予定です。", "36.5℃かもしれない。",
                         "36.5mg。", "36.5%。", "36.5。", "36.5度。", "脈拍60回/分。", "99℃。", "36.5℃以下。"))):
            with self.subTest(body=body):
                review, = review_vitals(body, {"bt": 38.5})
                self.assertEqual(review.decision, "hold")
                self.assertIsNone(review.candidate)
                self.assertFalse(review_vitals(body, {}))

    def test_pressure_is_atomic_and_no_partial_or_foreign_reading_is_completed(self):
        body = "血圧132/80ではなく120/75です。"
        for raw in ({"sbp": 132}, {"sbp": 132, "dbp": 75}, {"sbp": 120, "dbp": 80},
                    {"sbp": True, "dbp": 75}, {"sbp": 150, "dbp": 70}):
            decision, = review_vitals(body, raw)
            self.assertEqual((decision.decision, decision.candidate), ("hold", None))
        for value in ("20/5", "70/95", "11/12", "120mg", "120", "120/75/60"):
            self.assertFalse(review_vitals(body.replace("120/75", value), {}))

    def test_bounds_signs_and_followup_denials_do_not_prove_an_exact_reading(self):
        for body in (*(f"体温は{sign}36.5℃。" for sign in ("-", "−", "±", "＋", "≧", "＜", "≤", ">= ", "< = ")),
                     *("体温は36.5℃。" + tail for tail in (
                         "これは母の体温です。", "家族の値でした。", "本人ではなく母の間違いです。",
                         "但し本人の数値ではありません。", "測定はしていません。", "実測値ではありません。",
                         "誤りです。", "訂正します。", "撤回します。", "取り消します。", "この値ではありません。",
                         "これは母のものです。", "先ほどの体温は母のものです。", "本人は測定していません。",
                         "先の記載は誤りです。", "測定値は誤。", "\nこれは別の患者の記録です。"))):
            with self.subTest(body=body):
                result, = review_vitals(body, {"bt": 36.5})
                self.assertEqual((result.decision, result.candidate), ("hold", None))
        self.assertEqual(review_vitals("体温=36.5℃。", {"bt": 36.5})[0].decision, "supported")
        self.assertEqual(review_vitals("体温36.5℃。訂正は不要です。", {"bt": 36.5})[0].decision, "supported")

    def test_shared_numbers_require_one_explicit_patient_and_no_unassigned_owner(self):
        for body in ("体温は36.5℃。家族の体温は36.5℃。", "本人の体温は36.5℃。体温は36.5℃。",
                     "本人の体温は36.5℃。本人の体温は36.5℃。", "家族の体温は36.5℃。母の体温は36.5℃。"):
            with self.subTest(body=body):
                self.assertEqual(review_vitals(body, {"bt": 36.5})[0].decision, "hold")
        pair = {"sbp": 132, "dbp": 80}
        body = "母の血圧は132/80mmHg。本人の血圧は132/80mmHg。"
        self.assertEqual(review_vitals(body, pair)[0].decision, "supported")

    def test_independent_measurements_and_time_do_not_cancel_each_other(self):
        for body, expected in (("本人の体温は36.5℃、脈拍は72回/分。", {"bt": 36.5, "hr": 72}),
                               ("本人の体温は36.5℃。昨日の体温は38.5℃。", {"bt": 36.5}),
                               ("本人の体温は36.5℃。家族の体温は38.5℃。", {"bt": 36.5}),
                               ("血圧は132/80mmHg。脈拍は72回/分。", {"sbp": 132, "dbp": 80, "hr": 72})):
            with self.subTest(body=body):
                result = review_vitals(body, expected)
                self.assertEqual({x.decision for x in result}, {"supported"})
                self.assertEqual(len(result), len(expected) - ("sbp" in expected))
