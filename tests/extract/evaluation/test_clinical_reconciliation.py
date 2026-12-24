"""Source-grounded, synthetic counterexamples to independent and paired review."""
from copy import deepcopy
import unittest

from clinical_reconciliation import compare
import extract_quality


def _drug(body, **values):
    return {"name": "合成薬A", "subject": "patient", "status": "current", "negated": False,
            "action": "none", "evidence": body, **values}


def _request(body, **values):
    return {"to": "看護師", "action": "連絡", "condition": "発熱した場合", "kind": "request",
            "evidence": body, **values}


class ClinicalReview(unittest.TestCase):
    def test_daily_amount_is_flagged_only_for_the_drug_it_belongs_to(self):
        body = "本人は合成薬Aを15mg分3で内服しています。"
        claim, = compare(body, {"meds": [_drug(body, dose="15mg")]}).assertions
        self.assertIn("dose", claim.reasons)
        body = "本人は合成薬Aを1回5mg、合成薬Bを15mg分3で内服しています。"
        claim, = compare(body, {"meds": [_drug(body, dose="5mg")]}).assertions
        self.assertNotIn("dose", claim.reasons)

    def test_named_correction_without_a_time_targets_the_last_compatible_occurrence(self):
        past = ("本人は昨日発熱していました。", "patient", "past")
        present = ("本人は現在発熱しています。", "patient", "ongoing")
        family = ("母は昨日発熱していました。", "family", "past")
        earlier = ("本人に発熱があります。", "patient", "ongoing")
        reference = "先ほどの発熱の記載は誤りです。"
        for records, correction, target in (
                ([past], reference, 0), ([past], "発熱の記録を撤回します。", 0),
                ([present, past], reference, 1), ([past, present], reference, 1),
                ([earlier, present], reference, 1), ([present, past], "本日の発熱の記載は誤りです。", 0),
                ([present, past], "本日の本人の発熱の記載は誤りです。", 0),
                ([present, past], "本日の体温は正しいですが、先ほどの発熱の記載は誤りです。", 1),
                ([past, present], "昨日の発熱の記載を訂正します。", 0),
                ([past, family], "本人の発熱の記載を撤回します。", 0), ([past, family], reference, 1),
                ([past], "今日の発熱の記載は誤りです。", None), ([past], "母の発熱の記載は誤りです。", None),
                ([present], "昨日の発熱の記載は誤りです。", None)):
            body = "".join(row[0] for row in records) + correction
            items = [dict(text="発熱", status=status, subject=owner, negated=False, evidence=quote)
                     for quote, owner, status in records]
            with self.subTest(body=body):
                results = compare(body, {"symptoms": items}).assertions
                self.assertEqual(len(results), len(items))
                for index, result in enumerate(results):
                    if index == target:
                        self.assertIn("withdrawal", result.reasons)
                    else:
                        self.assertEqual(result.decision, "supported")

    def test_named_correction_skips_mentions_that_are_not_symptom_records(self):
        first = "本人は発熱しています。"
        item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        correction = "先ほどの発熱の記載は誤りです。"
        conditions = ("発熱したら連絡してください。", "発熱した場合は、看護師に連絡してください。",
                      "本人に発熱があるが咳はない場合は連絡してください。",
                      "発熱がありますが咳がなければ連絡をお願いします。",
                      "本人に発熱があるけれど咳はないときは連絡してください。",
                      "発熱があるが咳はない場合は変化があれば連絡してください。",
                      "もし発熱がありますが変化があれば連絡してください。",
                      "もし発熱がありますが変化があれば電話してください。",
                      "発熱があるが咳はない場合は電話してください。",
                      "発熱があればお電話をお願いします。",
                      "発熱していますか？", "明日発熱の有無を確認予定です。",
                      "発熱したら連絡してください。発熱していますか？",
                      "発熱の有無を確認してください。", "発熱との報告を待っています。",
                      "発熱時のみ連絡してください。", "発熱はありますか。", "発熱の報告待ちです。")
        observations = ("本人は昨日発熱していました。", "本人に発熱がありますので連絡してください。",
                        "本人は発熱が続いていますが変化があれば連絡してください。",
                        "本人は発熱していますが状態に変化があったらご連絡ください。",
                        "本人には発熱がありますが症状が変わった場合は連絡をお願いします。",
                        "本人に発熱があります。発熱したら連絡してください。",
                        "発熱はありますから連絡してください。", "発熱との報告を受けました。", "発熱はありません。")
        for middle in conditions + observations:
            with self.subTest(middle=middle):
                body = first + middle + correction
                result, = (finding for finding in compare(body, {"symptoms": [item]}).assertions
                           if finding.section == "symptoms")
                if middle in conditions:
                    self.assertIn("withdrawal", result.reasons)
                else:
                    self.assertEqual(result.decision, "supported")

    def test_a_question_about_a_later_action_does_not_hide_a_symptom_record(self):
        first = "本人は発熱しています。"
        item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        correction = "先ほどの発熱の記載は誤りです。"
        for later in ("本人は発熱が続いていますが訪問できるかどうかは未定です。",
                      "本人は発熱していますが訪問できますか？",
                      "本人に発熱がありましたが訪問できるかどうかは未定です。",
                      "本人には発熱がありますけれど訪問できるかどうかは未定です。",
                      "本人に発熱がありますので訪問を予定しています。",
                      "本人は発熱が続いていますが変化があれば電話してください。",
                      "本人には発熱がありますが症状が変わったらすぐにお電話ください。",
                      "本人は発熱していますが今後体調が悪化した場合は電話をお願いします。",
                      "本人は発熱が続いていますが変化があれば連絡してください。"):
            with self.subTest(later=later):
                docs = {"symptoms": [item, dict(item, evidence=later)]}
                old, latest = (x for x in compare(first + later + correction, docs).assertions
                               if x.section == "symptoms")
                self.assertEqual(old.decision, "supported")
                self.assertIn("withdrawal", latest.reasons)

        for later in ("発熱が続いていますか？", "発熱が続いているかどうかは未定です。",
                      "発熱が続いている場合は連絡してください。", "本人は発熱を確認する予定です。",
                      "母は発熱が続いていますが訪問できますか？", "本人は昨日発熱していましたが訪問できますか？"):
            with self.subTest(later=later):
                body = first + later + "本日の本人の発熱の記載は誤りです。"
                self.assertIn("withdrawal", compare(body, {"symptoms": [item]}).assertions[0].reasons)

    def test_only_a_new_receipt_switches_the_target_of_a_report_correction(self):
        first = "本人は発熱しています。"
        item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        same = ("変化があれば連絡をお願いします。", "別の報告を待っています。", "連絡があれば教えてください。",
                "別の連絡はありません。", "その報告を確認しました。", "別の連絡を受けましたか？")
        other = ("別の報告も届きました。", "別の連絡を受けました。", "別件の報告あり。",
                 "別の報告が届いている。", "別の連絡を受けている。")
        for link in ("ので、", "。"):
            for middle in same + other:
                body = first + "解熱を確認したとの報告があった" + link + middle + "その報告を撤回します。"
                with self.subTest(body=body):
                    result, = (x for x in compare(body, {"symptoms": [item]}).assertions if x.section == "symptoms")
                    if middle in other:
                        self.assertIn("status", result.reasons)
                    else:
                        self.assertEqual(result.decision, "supported")

    def test_a_reported_withdrawal_needs_its_own_confirmation(self):
        first = "本人は発熱しています。"
        item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        valid = ("その報告を撤回します。", "その報告を撤回したとの連絡がありました。",
                 "その報告を撤回しました、との連絡がありました。", "その報告は誤りでした。",
                 "「その報告を撤回します」との連絡を受けました。", "その報告が誤りだったとの報告を受けました。")
        pending = ("その報告を撤回するとの連絡を待っています。", "その報告を撤回したという報告はありません。",
                   "その報告を撤回します、との連絡を待っています。", "その報告は誤りです、との報告を待っています。",
                   "その報告の撤回について確認中です。", "その報告を撤回したか確認してください。",
                   "その報告を撤回しましたとの連絡は未着です。", "その報告が誤りだったとの報告を待っています。",
                   "その報告を撤回するようお願いしました。", "その報告を撤回しません。",
                   "その報告を撤回したとの連絡がありましたか？", "その報告を撤回してください。")
        for gap in ("", "経過を見ます。"):
            for tail in valid + pending:
                body = first + "解熱を確認したとの報告がありました。" + gap + tail
                with self.subTest(gap=gap, tail=tail):
                    result, = (x for x in compare(body, {"symptoms": [item]}).assertions if x.section == "symptoms")
                    if tail in valid:
                        self.assertEqual(result.decision, "supported")
                    else:
                        self.assertIn("status", result.reasons)

    def test_a_quoted_resolution_requires_an_affirmed_report(self):
        first = "本人は発熱しています。"
        item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        received = ("がありました。", "を受けました。", "が届きました。", "を確認しました。", "あり。",
                    "が先ほど届きました。", "を午前９時３０分に受けました。", "が１４：２０に届きました。",
                    "がありました。その報告は撤回済みではありません。", "がありました。その報告は撤回済みですか？",
                    "がありました。その報告は撤回済みとの連絡を待っています。",
                    "がありましたので、経過観察を続けます。", "を受けたため、経過を見ます。",
                    "があったから、訪問します。", "が届きましたが、咳は続いています。",
                    "がありましたので、経過観察を続けます。来週の訪問を撤回します。",
                    "がありましたが、別の報告も届きました。その報告は誤りです。")
        unconfirmed = ("を待っています。", "待ちです。", "をお願いします。", "を受けていません。",
                       "が先ほど届きました。その報告は撤回済みです。", "がありました。その報告は訂正済です。",
                       "がありました。その報告は撤回済みとの連絡が先ほどありました。",
                       "が先ほど届いたか分かりません。", "が25:80に届きました。",
                       "は未着です。", "がありましたか？", "があったか確認してください。", "があれば連絡してください。",
                       "がありました。その報告を撤回します。", "がありました、これは誤りです。",
                       "があったのでしょうか？", "があったら、経過を確認します。", "を待っているので、連絡してください。",
                       "がありましたけれども、その報告を撤回します。", "がありましたが、この報告は誤りです。",
                       "がありましたが、撤回します。", "がありましたので、経過観察を続けます。その報告を撤回します。",
                       "を受けたため、経過を見ます。先ほどの解熱の記載は誤りです。",
                       "がありましたので、必要ならご連絡ください。その報告を撤回します。")
        for statement in ("解熱を確認したとの報告", "解熱を確認しました、という報告", "解熱したという連絡",
                          "「解熱を確認した」との報告", "『解熱を確認しました』という連絡"):
            for ending in received + unconfirmed:
                body = first + statement + ending
                with self.subTest(body=body):
                    result, = (finding for finding in compare(body, {"symptoms": [item]}).assertions
                               if finding.section == "symptoms")
                    if ending in received:
                        self.assertIn("status", result.reasons)
                    else:
                        self.assertEqual(result.decision, "supported")
        body = first + "解熱を確認しました、訪問したとの報告を待っています。"
        self.assertIn("status", compare(body, {"symptoms": [item]}).assertions[0].reasons)
        for link in ("が、", "。"):
            body = first + "解熱したという連絡がありました" + link + "その連絡を撤回します。"
            self.assertEqual(compare(body, {"symptoms": [item]}).assertions[0].decision, "supported")

    def test_a_dose_cannot_start_inside_a_number_even_when_the_quote_does(self):
        for number in ("1,500mg", "１，５００ｍｇ", "1, 500mg", "1,000,500mg", "1,500.5mg", "1,500錠"):
            suffix = number.split("，" if "，" in number else ",")[-1].strip()
            body = f"本人は{number}の合成薬Aを服用しています。"
            for quote in (body, body[body.index(suffix):]):
                with self.subTest(number=number, quote=quote):
                    item = _drug(quote, dose=suffix)
                    self.assertIn("dose", compare(body, {"meds": [item]}).assertions[0].reasons)
            body = f"本人は合成薬Aを{number}服用しています。"
            with self.subTest(number=number, position="after"):
                self.assertIn("dose", compare(body, {"meds": [_drug(body, dose=suffix)]}).assertions[0].reasons)
        for body, dose in (("本人は,500mgの合成薬Aを服用しています。", "500mg"),
                           ("本人は1,500mgの合成薬Aを1錠服用しています。", "1錠"),
                           ("本人は合成薬Aを各1錠服用しています。", "1回1錠")):
            with self.subTest(body=body):
                self.assertEqual(compare(body, {"meds": [_drug(body, dose=dose)]}).assertions[0].decision, "supported")

    def test_dose_immediately_before_the_name_belongs_to_that_drug_only(self):
        for phrase, value in (("5mgの合成薬A", "5mg"), ("5 mg の合成薬A", "5mg"),
                              ("２．５ｍｇの合成薬A", "2.5mg")):
            body = f"本人は{phrase}を内服しています。"
            with self.subTest(phrase=phrase):
                self.assertEqual(compare(body, {"meds": [_drug(body, dose=value)]}).assertions[0].decision, "supported")
        body = "本人は5mgの合成薬Aを内服し10mgの合成薬Bを内服しています。"
        for name, correct, wrong in (("合成薬A", "5mg", "10mg"), ("合成薬B", "10mg", "5mg")):
            with self.subTest(name=name):
                item = _drug(body, name=name, dose=correct)
                self.assertEqual(compare(body, {"meds": [item]}).assertions[0].decision, "supported")
                self.assertIn("dose", compare(body, {"meds": [dict(item, dose=wrong)]}).assertions[0].reasons)
        for text in ("合成薬B 5mgの合成薬Aを内服", "合成薬Bの5mgの合成薬Aを内服", "合成薬Bは5mgを継続し合成薬Aを内服",
                     "合成薬Aを内服し5mgの合成薬Bを内服", "15mgの合成薬Aを内服",
                     "1日量5mgの合成薬Aを内服", "規格5mgの合成薬Aを内服"):
            body = f"本人は{text}しています。"
            with self.subTest(text=text):
                self.assertIn("dose", compare(body, {"meds": [_drug(body, dose="5mg")]}).assertions[0].reasons)

    def test_attached_dosage_form_does_not_end_the_dose_region(self):
        for form, dose in (("錠剤", "1錠"), ("カプセル", "1カプセル"), ("シロップ", "5mL"), ("OD錠", "1錠")):
            body = f"本人は合成薬Aの{form}を{dose}内服しています。"
            with self.subTest(form=form):
                self.assertEqual(compare(body, {"meds": [_drug(body, dose=dose)]}).assertions[0].decision, "supported")
        for sibling in ("合成薬Bの錠剤", "合成薬B錠剤", "試験錠剤"):
            body = f"本人は合成薬Aを内服し、{sibling}を1錠内服しています。"
            with self.subTest(sibling=sibling):
                self.assertIn("dose", compare(body, {"meds": [_drug(body, dose="1錠")]}).assertions[0].reasons)
        body = "本人は5mgの合成薬Aを1錠内服しています。"
        self.assertEqual(compare(body, {"meds": [_drug(body, dose="1錠")]}).assertions[0].decision, "supported")
        self.assertIn("dose", compare(body, {"meds": [_drug(body, dose="5mg")]}).assertions[0].reasons)

    def test_dose_change_does_not_borrow_another_drugs_amount(self):
        sibling = "合成薬Bは20mgを継続しています"
        for amounts in ("5mgから10mgに", "10mgに", ""):
            change = f"合成薬Aを{amounts}増量しました"
            for text in (change + "が" + sibling, sibling + "が" + change, change + "が合成薬B 20mgを継続しています"):
                body = "本人は" + text + "。"
                for dose in ("10mg", "5mg", "20mg"):
                    with self.subTest(body=body, dose=dose):
                        item = _drug(body, action="increase", dose=dose)
                        claim = compare(body, {"meds": [item]}).assertions[0]
                        if amounts and dose == "10mg":
                            self.assertEqual(claim.decision, "supported")
                        else:
                            self.assertIn("dose", claim.reasons)

        body = "本人は合成薬Aを5mgから10mgに増量しましたが" + sibling + "。"
        first = _drug(body, action="increase", dose="10mg")
        second = _drug(body, name="合成薬B", dose="20mg")
        report = compare(body, {"meds": [first, second]})
        self.assertEqual([x.decision for x in report.assertions], ["supported", "supported"])
        wrong = compare(body, {"meds": [first, dict(second, dose="10mg")]})
        self.assertIn("dose", wrong.assertions[1].reasons)
        for phrase in ("増量しました（10mg）", "増量し10mgにしました", "増量（1回10mg）しました"):
            body = f"本人は合成薬Aを{phrase}。"
            with self.subTest(phrase=phrase):
                self.assertEqual(compare(body, {"meds": [dict(first, evidence=body)]}).assertions[0].decision, "supported")

    def test_later_amount_of_the_same_drug_is_not_truncated_at_the_first_action(self):
        start = "本人は合成薬Aを5mgから10mgに増量しました"
        for tail in ("さらに20mgに増量しました", "その後20mgに変更しました", "同薬が20mgになりました"):
            body = f"{start}が{tail}。"
            for quote in (body, start):
                with self.subTest(tail=tail, cropped=quote == start):
                    item = _drug(quote, action="increase", dose="10mg")
                    self.assertIn("dose", compare(body, {"meds": [item]}).assertions[0].reasons)

    def test_cancellation_needs_a_matching_object_or_an_implicit_reference(self):
        first = "本人に発熱があります。"
        symptom = dict(text="発熱", subject="patient", status="ongoing", negated=False, evidence=first)
        doc = {"symptoms": [symptom]}
        for tail in ("来週の訪問を取り消しました。", "発熱のため訪問を取り消しました。",
                     "先程の訪問予定を撤回しました。", "咳の記載は誤記でした。",
                     "発熱の記載は撤回しません。", "その記載は誤りではありません。",
                     "その記載は誤りですか。", "発熱を理由に受診を取りやめました。",
                     "訂正、血圧は120/80です。", "それは誤り？", "発熱の記載を取り消す予定です。",
                     "訂正、母の発熱はありません。", "訂正、発熱のため訪問を取り消します。",
                     "発熱の記載を訂正する予定です。"):
            with self.subTest(tail=tail):
                self.assertEqual(compare(first + tail, doc).assertions[0].decision, "supported")
        for tail in ("発熱の記載を撤回しました。", "訂正、発熱なしです。", "それは誤りです。",
                     "発熱ありとの記載は誤りです。", "先ほどの記載は誤りです。", "撤回します。",
                     "発熱の記載に誤りがあります。"):
            with self.subTest(tail=tail):
                self.assertIn("withdrawal", compare(first + tail, doc).assertions[0].reasons)

        family = "母に発熱があります。"
        item = dict(symptom, subject="family", evidence=family)
        result = compare(family + "本人の発熱は誤りです。", {"symptoms": [item]})
        self.assertEqual(result.assertions[0].decision, "supported")

        request = "発熱した場合は、看護師に連絡してください。"
        for other in ("別の依頼を取り消しました。", "その依頼を取り消しません。", "その依頼を取り消しましたか。"):
            with self.subTest(other=other):
                result = compare(request + other, {"requests": [_request(request)]})
                self.assertEqual(result.assertions[0].decision, "supported")

    def test_an_emphatic_adverb_or_a_seal_is_not_a_correction(self):
        first = "本人は合成薬Aを内服しています。"
        doc = {"meds": [_drug(first)]}
        for tail, decision in (("内服は間違いなくできています。", "supported"), ("それは間違いなく本人の記録です。", "supported"),
                               ("処方は間違いでした。", "hold"), ("処方は間違っていました。", "hold"),
                               ("処方は間違いなく誤記です。", "hold"), ("それは間違いです。", "hold"),
                               ("処方の訂正印をもらいました。", "supported"),
                               ("処方の訂正をしました。", "hold"), ("処方を訂正しました。", "hold")):
            with self.subTest(tail=tail):
                self.assertEqual(compare(first + tail, doc).assertions[0].decision, decision)

    def test_an_emphatic_adverb_or_a_seal_does_not_hide_the_corrected_object(self):
        drug = "本人は合成薬Aを内服しています。"
        fever = "本人に発熱があります。"
        symptom = dict(text="発熱", subject="patient", status="ongoing", negated=False, evidence=fever)
        for first, doc, tails in (
                (drug, {"meds": [_drug(drug)]}, ("合成薬Aは間違いなく、誤記です。", "合成薬Aは 間違いなく 誤記です。",
                                                 "合成薬Aの処方は訂正印のうえ訂正しました。")),
                (fever, {"symptoms": [symptom]}, ("発熱は間違いなく、誤りでした。", "発熱は訂正印を押して訂正しました。"))):
            for tail in tails:
                with self.subTest(tail=tail):
                    self.assertIn("withdrawal", compare(first + tail, doc).assertions[0].reasons)
        for tail in ("発熱は間違いなくありました。", "発熱の記載に訂正印を押しました。", "咳は間違いなく誤りでした。"):
            with self.subTest(tail=tail):
                self.assertEqual(compare(fever + tail, {"symptoms": [symptom]}).assertions[0].decision, "supported")

    def test_denied_resolution_is_consistent_with_an_ongoing_symptom(self):
        for label, verbs in (("咳", (("治まりました", "治まっていません"), ("消失しました", "消失していません"),
                                  ("治まった", "治まりません"), ("消えました", "消えていません"))),
                             ("発熱", (("続いていましたが、解熱しました", "続いており、解熱していません"),))):
            for positive, negative in verbs:
                for phrase, expected in ((positive, "hold"), (negative, "supported")):
                    body = f"本人の{label}は{phrase}。"
                    with self.subTest(body=body):
                        item = dict(text=label, subject="patient", status="ongoing", negated=False, evidence=body)
                        result = compare(body, {"symptoms": [item]}).assertions[0]
                        self.assertEqual(result.decision, expected)

    def test_confirmed_fever_resolution_is_distinct_from_a_check_or_a_plan(self):
        first = "本人は発熱していましたが"
        confirmed = ("解熱を確認しました。", "解熱を確認した。", "解熱を確認できました。",
                     "解熱を確認したため、経過観察を続けます。")
        controls = ("解熱を確認していません。", "解熱を確認できていません。", "解熱を確認しましたか？",
                    "解熱を確認する予定です。", "解熱を確認したら連絡してください。", "母の解熱を確認しました。",
                    "解熱剤を確認しました。", "昨日は解熱を確認しました。", "解熱しましたという報告はありません。",
                    "解熱を確認したのでしょうか？")
        for tail in confirmed + controls:
            body = first + "、" + tail
            for quote in (first, body):
                with self.subTest(tail=tail, cropped=quote == first):
                    item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=quote)
                    result = compare(body, {"symptoms": [item]}).assertions[0]
                    if tail in confirmed:
                        self.assertIn("status", result.reasons)
                    else:
                        self.assertEqual(result.decision, "supported")

    def test_inline_retraction_targets_the_immediately_preceding_statement(self):
        first = "本人に発熱がありますが"
        fever = dict(text="発熱", status="ongoing", subject="patient", negated=False)
        for ending in ("これは誤記です。", "それは誤りでした。", "この記載を撤回します。"):
            body = first + "、" + ending
            for quote in (first, body):
                with self.subTest(ending=ending, cropped=quote == first):
                    self.assertIn("withdrawal", compare(body, {"symptoms": [dict(fever, evidence=quote)]}).assertions[0].reasons)
        for ending in ("これは誤記ではありません。", "これは誤記ですか？", "これは誤記かもしれません。",
                       "訪問の予定は誤記です。", "来週は訪問予定で、これは誤記です。"):
            body = first + "、" + ending
            with self.subTest(ending=ending):
                self.assertEqual(compare(body, {"symptoms": [dict(fever, evidence=body)]}).assertions[0].decision, "supported")
        for text, subject in (("本人に発熱がありますが、咳もありますが", "patient"),
                              ("本人に発熱があり母は咳がありますが", "family")):
            body = text + "、これは誤記です。"
            items = [dict(fever, evidence=body), dict(fever, evidence=body, text="咳", subject=subject)]
            with self.subTest(subject=subject):
                earlier, latest = compare(body, {"symptoms": items}).assertions
                self.assertEqual(earlier.decision, "supported")
                self.assertIn("withdrawal", latest.reasons)

    def test_inline_correction_belongs_to_its_source_occurrence(self):
        first = "本人に発熱があります"
        fever = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        for other, owner, status in (("母は、発熱がありますが", "family", "ongoing"),
                                     ("昨日は発熱していましたが", "patient", "past"),
                                     ("本日も発熱がありますが", "patient", "ongoing")):
            for punctuation in ("。", "、"):
                tail = other + "、これは誤記です。"
                body = first + punctuation + tail
                items = [fever, dict(fever, subject=owner, status=status, evidence=tail)]
                with self.subTest(body=body):
                    current, corrected = compare(body, {"symptoms": items}).assertions
                    self.assertEqual(current.decision, "supported")
                    self.assertIn("withdrawal", corrected.reasons)
        for other in ("昨日の発熱の記載は誤りです。", "母は、発熱の記載が誤りです。",
                      "発熱はありませんが、これは誤記です。"):
            with self.subTest(other=other):
                current, = compare(first + "。" + other, {"symptoms": [fever]}).assertions
                self.assertEqual(current.decision, "supported")

    def test_a_retracted_report_does_not_confirm_a_later_resolution(self):
        first = "本人は発熱しています。"
        item = dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=first)
        retracted = ("、との報告は誤りでした。", "、という記録を撤回します。", "、との報告はありません。",
                     "、これは誤記です。", "、この記載を撤回します。", "。その報告は誤りです。",
                     "。これは誤記です。", "。先程の解熱の記載は誤りです。", "。 \n撤回します。")
        confirmed = ("。", "、との報告は誤りではありません。", "、との報告は誤りですか？",
                     "との報告は誤りではありません。", "が、咳は続いています。", "。母の解熱の記録は誤りです。",
                     "、別の報告は誤りです。", "、来週の訪問を取り消しました。", "、咳が出たとの報告はありません。")
        for ending in retracted + confirmed:
            body = first + "解熱を確認しました" + ending
            with self.subTest(ending=ending):
                current, = compare(body, {"symptoms": [item]}).assertions
                if ending in retracted:
                    self.assertEqual(current.decision, "supported")
                else:
                    self.assertIn("status", current.reasons)

    def test_dose_must_be_the_target_with_consistent_units_and_direction(self):
        for old, new, word, dose, expected in (
                ("5mg", "10mg", "増量", "10mg", ()), ("5mg", "10mg", "増量", "5mg", ("dose",)),
                ("10mg", "5mg", "減量", "5mg", ()), ("10mg", "5mg", "増量", "5mg", ("direction",)),
                ("10μg", "5mg", "減量", "5mg", ("dose",)), ("5mg", "10mg", "減量", "10mg", ("direction",))):
            body = f"本人は合成薬Aを{old}から{new}に{word}しました。"
            with self.subTest(body=body, dose=dose):
                item = _drug(body, action="increase" if word == "増量" else "decrease", dose=dose)
                result, = compare(body, {"meds": [item]}).assertions
                self.assertEqual(result.reasons, expected)

    def test_denial_withdrawal_future_and_active_medication_are_different(self):
        for phrase, status, expected in (
                ("中止しました。", "past", "supported"), ("中止しました。", "current", "hold"),
                ("中止しません。", "past", "hold"), ("中止を撤回しました。", "past", "hold"),
                ("中止しました。中止を撤回します。", "past", "hold"), ("継続しています。", "past", "hold"),
                ("明日から中止予定です。", "planned", "supported"), ("明日から中止予定です。", "current", "hold")):
            body = "本人は合成薬Aを" + phrase
            item = _drug(body, action="stop", status=status)
            with self.subTest(body=body, status=status):
                self.assertEqual(compare(body, {"meds": [item]}).assertions[0].decision, expected)
        body = "合成薬Aを継続。合成薬Bを中止しました。"
        item = _drug("合成薬Aを継続。", action="stop", status="past")
        self.assertIn("action", compare(body, {"meds": [item]}).assertions[0].reasons)
        for correction, decision in (("実際には継続しています。", "hold"), ("血圧の訂正です。", "supported")):
            statement = "本人は合成薬Aを中止しました。"
            item = _drug(statement, action="stop", status="past")
            self.assertEqual(compare(statement + correction, {"meds": [item]}).assertions[0].decision, decision)
        malformed = _drug(statement, action=["stop"], status="past")
        self.assertEqual(compare(statement, {"meds": [malformed]}).assertions[0].decision, "hold")

    def test_conditional_request_never_becomes_an_unconditional_request(self):
        body = "発熱した場合は、看護師に連絡してください。"
        old = {"requests": [_request(body)]}
        self.assertEqual(extract_quality.protected_lost(old, {}, body), {})
        self.assertEqual(compare(body, old).assertions[0].decision, "supported")
        for condition in (None, "発熱", "痛む場合"):
            new = {"requests": [_request(body, condition=condition)]}
            result = compare(body, new, prior=old)
            self.assertIn("condition", result.assertions[0].reasons)
            self.assertEqual(result.differences[0].reasons, ("condition",))
        result = compare(body, {}, prior=old)
        self.assertEqual(result.differences[0].decision, "missing")
        self.assertEqual(result.assertions[0].decision, "gap")
        self.assertIn("withdrawal", compare(body + "連絡を取り消します。", old).assertions[0].reasons)

    def test_symptom_axes_do_not_leak_between_people_or_episodes(self):
        for body, expected in (
                ("家族に発熱があります。", "subject"), ("昨日は発熱がありました。", "status"),
                ("本人に発熱はありません。", "negated"), ("本人は発熱していましたが、解熱しました。", "status"),
                ("本人に発熱があります。咳は消失。", None), ("本人は発熱し解熱剤を内服。", None)):
            with self.subTest(body=body):
                item = dict(text="発熱", subject="patient", status="ongoing", negated=False, evidence=body)
                doc = {"symptoms": [item]}
                review = compare(body, doc, prior=doc)
                self.assertEqual(review.differences, ())
                if expected:
                    self.assertIn(expected, review.assertions[0].reasons)
                else:
                    self.assertEqual(review.assertions[0].decision, "supported")

    def test_cropped_evidence_cannot_hide_a_later_correction_or_current_conflict(self):
        drug = "本人は合成薬Aを1回5mg、1日2回内服しています。"
        symptom = "本人は発熱があります。"
        cases = [
            ("meds", _drug(drug, dose="5mg", freq="1日2回"),
             ("訂正、内服していません。", "先程の合成薬Aの用量は誤りです。", "合成薬Aは中止しました。",
              "合成薬Aは内服していません。"),
             ("血圧の訂正です。", "合成薬Aは明日から中止予定です。", "昨日は合成薬Aを中止。",
              "母の合成薬Aを中止しました。", "母の合成薬Aは誤記です。", "合成薬Bを中止しました。")),
            ("symptoms", dict(text="発熱", status="ongoing", subject="patient", negated=False, evidence=symptom),
             ("訂正、発熱なしです。", "発熱の記載は誤りです。", "今は解熱しました。", "それは母の話です。",
              "発熱は消失しました。", "今は発熱なし。"),
             ("母の発熱は誤りです。", "母はいま解熱しました。", "昨日は発熱なし。", "解熱剤を服用。",
              "発熱なしの場合は経過観察。", "解熱していません。", "咳は消失。", "血圧の訂正です。")),
        ]
        for section, item, contradictions, controls in cases:
            for expected, tails in (("hold", contradictions), ("supported", controls)):
                for tail in tails:
                    with self.subTest(section=section, tail=tail):
                        report = compare(item["evidence"] + tail, {section: [item]})
                        finding = report.assertions[0]
                        self.assertEqual((finding.index, finding.decision), (0, expected))

    def test_old_unverified_information_is_trackable_but_never_confirmed(self):
        body = "本人は合成薬Aにアレルギーがあります。"
        item = dict(kind="allergy", allergen="合成薬A", subject="patient", status="current",
                    negated=False, certainty="confirmed", evidence=body, unverified=True)
        doc = {"allergies": [item]}
        self.assertIn("unverified", compare(body, doc).assertions[0].reasons)
        self.assertEqual(compare(body, {}, prior=doc).differences[0].decision, "missing")
        self.assertEqual(compare(body * 2, {}, prior=doc).differences[0].decision, "unbound")
        self.assertNotIn("合成薬", repr(compare(body, doc)))

    def test_plans_and_lab_details_remain_bound_to_their_own_quote(self):
        lab = "本人の昨日のCRP 3.5 mg/dL。"
        event = "本人は明日入院予定です。"
        old = {"labs": [dict(name="CRP", value="3.5", unit="mg/dL", subject="patient",
                             status="past", evidence=lab)],
               "event_records": [dict(kind="admission", subject="patient", negated=False, status="planned",
                                      evidence=event)]}
        new = deepcopy(old)
        new["labs"][0].update(unit="mg/L", status="current")
        new["event_records"][0].update(status="current")
        before = deepcopy([old, new])
        result = compare(lab + event, new, prior=old)
        self.assertEqual([x.decision for x in result.assertions], ["hold", "hold"])
        self.assertEqual({x.section: set(x.reasons) for x in result.differences},
                         {"labs": {"status", "unit"}, "event_records": {"status"}})
        self.assertEqual([old, new], before)

    def test_pairing_preserves_distinct_occurrences_and_dose_qualifiers(self):
        first = "本人は合成薬Aを1回5mg、1日2回内服しています。"
        second = "本日合成薬Aを中止しました。"
        old = {"meds": [_drug(first, dose="5mg", freq="1日2回"), _drug(second, action="stop", status="past")]}
        changed = {"meds": [_drug(first, dose="5mg")]}
        result = compare(first + second, changed, prior=old)
        self.assertEqual({x.prior_index: (x.decision, x.reasons) for x in result.differences},
                         {0: ("changed", ("freq",)), 1: ("missing", ())})
        self.assertIn("gap", [x.decision for x in result.assertions])
        self.assertEqual(compare(first + second, {"meds": old["meds"][::-1]}, prior=old).differences, ())
        duplicate = {"meds": [old["meds"][0], _drug(first, dose="5mg")]}
        diff, = compare(first, {"meds": old["meds"][:1]}, prior=duplicate).differences
        self.assertEqual((diff.prior_index, diff.decision), (1, "missing"))

    def test_missing_scope_is_not_an_empty_success(self):
        self.assertIsNone(compare("合成文。", {}).differences)
        for body, bad in (("", {}), ("合成文。", {"meds": "bad"}), ("合成文。", {"labs": [None]}),
                          ("合成文。", {"requests": [{}] * 129}), ("合成文。" * 2000, {})):
            with self.assertRaises(ValueError):
                compare(body, bad)
