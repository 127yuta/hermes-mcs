"""Resolve source person and period scope with bounded, process-local parse caches."""
import bisect
import functools
import re
from typing import NamedTuple

from mcs_util import locate_quote_span

REPORTED_ABSENCE = r'(?:という|との)(?:報告|記録|記載|連絡)(?:は|が|も)?(?:ない|ありません|なし|未確認)'

FAMILY_PERSON = (r"ご家族|家族|ご主人|主人|旦那(?:さん|様)?|奥(?:さん|様)|お?嫁(?:さん)?|配偶者|"
                 r"お母(?:さん|様)|お父(?:さん|様)|母親|父親|祖母|祖父|義母|義父|(?<!分)母|父|"
                 r"(?:長男|長女|次男|次女)(?:さん|様)?|娘(?:さん|様)?|息子(?:さん|様)?|(?<![丈工])夫|妻|"
                 r"お?兄(?:さん|様)?|お?姉(?:さん|様)?|(?:弟|妹|孫)(?:さん|様)?|同居者")

CARE_WORKER = r"(?:ヘルパー|介護士|介護職員?)(?:さん|様)?"

STAFF_PERSON = r"(?:職員|スタッフ|看護師|医師|薬剤師|ケアマネ|ヘルパー|介護士|介護職員?)(?:さん|様)?"

OTHER_PERSON = rf"本人以外|他者|他人|第三者|他の(?:患者|利用者)|他患者|別の(?:患者|利用者)|別患者|{STAFF_PERSON}"

PAST_MARK = r"昨日|前回|先日|入院中|入院時"

SYMPTOMS = ("発熱", "お熱", "高熱", "血尿", "疼痛", "痛み", "嘔気", "吐き気",
             "嘔吐", "下痢", "便秘", "発疹", "めまい", "転倒", "むくみ", "浮腫",
             "咳", "痰", "喘鳴", "息苦し", "呼吸困難", "呼吸停止",
             "意識消失", "意識障害", "意識低下", "意識がない", "意識なし",
             "意識不明", "反応がない", "食欲低下", "食欲不振", "不眠", "せん妄",
             # 嚥下/皮膚 alone are a function and a site (嚥下良好・皮膚状態良好), not symptoms
             "誤嚥", "嚥下困難", "嚥下障害", "出血", "褥瘡", "倦怠", "疲労", "脱水",
             "低血糖",
             # care/nursing wording: excretion, swallowing, skin, behaviour, incidents
             "失禁", "尿閉", "頻尿", "血便", "下血", "むせ", "口腔乾燥", "口内炎", "しびれ", "麻痺",
             "振戦", "ふらつき", "傾眠", "意欲低下", "不安", "抑うつ", "不穏", "興奮", "幻覚", "妄想",
             "徘徊", "帰宅願望", "介護抵抗", "拒薬", "拒食", "掻痒", "かゆみ", "発赤", "発汗", "冷汗",
             "チアノーゼ", "頻脈", "徐脈", "不整脈", "体重減少", "転落", "誤薬")

URGENT_REQUEST = re.compile(r"ください|下さい|お願い|ほしい|欲しい|願います")

_SELF_PERSON = r"(?:ご本人|患者本人|本人|患者(?:さん|様)?|利用者(?:さん|様)?)(?:自身)?"


_CLINICAL_OWNER = (r"症状|状態|体調|意識|呼吸|体温|血圧|収縮期|拡張期|容態|病歴|入院|退院|搬送|死亡|脈拍|酸素|薬|服薬|Cr|eGFR|AST|ALT|BUN|HbA1c|Hb|Na|K|血糖|採血|検査|BP|SpO2|熱|体重|身長|weight|height|BS|Glu|glucose|BNP|INR|CRP|Alb|[胸腹頭背腰]痛|"
                   + "|".join(map(re.escape, SYMPTOMS)))

NAMED_PERSON = r"[ぁ-んァ-ヶ一-龥A-Za-z0-9]{1,16}(?:さん|様)"

_COMPOUND_PERSON = rf"(?:{FAMILY_PERSON}|{OTHER_PERSON}|{NAMED_PERSON})(?:(?:ご本人|本人)(?:自身)?|自身)"

_OWNER_MODIFIER = r"(?:(?:現在|以前|過去|本日)の|強い|弱い|激しい|軽い)*"

_VITAL_OWNER = (r"(?:体温|BT|KT|脈拍?|心拍|HR|(?<![A-Za-z])P(?![A-Za-z])|呼吸|RR|血圧|BP|"
                r"SpO2|SPO2|Spo2|酸素|血糖|BS|Glu)")

_READING_OWNER = r"[0-9０-９]+(?:[.．][0-9０-９]+)?(?![0-9０-９.．]|[ \t　]*(?:名|人|歳|才|か?月|ヶ月|年|日|時|分|回目|件|階|号|番|代))"

_PERSON = re.compile(
    rf"(?P<person>{_COMPOUND_PERSON}|{_SELF_PERSON}|{FAMILY_PERSON}|{OTHER_PERSON}|私|自分|{NAMED_PERSON})"
    rf"(?P<link>について|の{_OWNER_MODIFIER}(?:{_CLINICAL_OWNER}|{_VITAL_OWNER})|[ \t　]+(?={_CLINICAL_OWNER})"
    rf"|に対して|に対し|への|には|に(?={_CLINICAL_OWNER})|は|が|も|を|から|より|[:：])", re.I)

_BARE_OWNER = re.compile(
    rf"(?P<person>{_COMPOUND_PERSON}|{_SELF_PERSON}|{FAMILY_PERSON}|{OTHER_PERSON}|{NAMED_PERSON})"
    rf"[ \t　]*(?={_VITAL_OWNER}|{_READING_OWNER})", re.I)

_DIRECT_OWNER = re.compile(rf"(?P<person>{_COMPOUND_PERSON}|{_SELF_PERSON}|{FAMILY_PERSON}|{OTHER_PERSON}|{NAMED_PERSON})の{_OWNER_MODIFIER}[ \t　]*$")

MEASUREMENT_LINK = r"(?:測定|検査|採血)(?:で|の結果|結果|時|に|は|：|:|\s)"
DATED_MEASUREMENT = re.compile(
    r"(?<!\d)(\d{4}[-/－／年]\d{1,2}[-/－／月]\d{1,2}日?)(?!\d)\s*"
    rf"(?:に|の)?\s*{MEASUREMENT_LINK}"
)

_CLINICAL_ACTOR = re.compile(r"(?:が|は)[、,\s]*[^。！？!?;；\n、,]*?を(?:開始|中止|増量|減量|変更|処方|投与|測定)")

_CLINICAL_RECIPIENT = re.compile(rf"(?:{_COMPOUND_PERSON}|{_SELF_PERSON}|{FAMILY_PERSON}|{OTHER_PERSON}|{NAMED_PERSON})(?:に対して|に対し|への)")

_CARE_ACTOR = re.compile(
    r"(?:が|は)[ \t　]*(?:(?:入浴|排泄|食事|更衣|移乗|歩行)?介助|訪問"
    r"|(?:体温|血圧|脈拍|SpO2)(?:を)?(?:測定|測っ|測り|計測)|検温)"
    r"(?:しました|した|しています|している|た|ました)?[ \t　]*(?=$|[。！？!?;；\n])", re.I)

_SCOPE_HEADING = re.compile(
    rf"(?m)^[ \t　]*(?:[【［\[](.*?)[】］\]]|([^\n:：]{{1,24}})[:：]|"
    rf"({_COMPOUND_PERSON}|{_SELF_PERSON}|{FAMILY_PERSON}|{OTHER_PERSON}|過去|既往|現在|予定|目標|参考|基準)[ \t　]*$)[ \t　]*")

_REPORTING = re.compile(r"(?:より|から|が(?:報告|連絡|説明|相談|話)|は(?:報告|連絡|説明|相談|話))")

NOW_MARK = r"現在|今も|今は|本日|今日"
CURRENT_MARK = re.compile(rf"{NOW_MARK}|(?<!に)(?<!に引き)続いて|持続|(?:昨日|先週|先月)から|(?:昨日|先週|先月)より")
_CONTINUING = re.compile(r"持続|続いて|残って")
# Closed forms of the target's own predicate: a time word right before it, or right after it a
# time word and/or an affirmative presence/continuation that ends the predicate. Another noun or
# predicate in between never lends its time, and any other ending (はいません, おりません) is unknown.
_LEADING_CURRENT = re.compile(rf"(?:{CURRENT_MARK.pattern})(?:は|も|に|の)?[、,\s　]*$")
_PRESENT_FINDING = (
    rf"(?:(?P<cont>(?:{_CONTINUING.pattern})(?:して)?(?:いる|います|おり(?:ます)?)?)"
    r"|あり(?:ます)?|ある|(?:みられ|見られ)(?:る|ます)?)")
_TARGET_PREDICATE = re.compile(
    rf"(?:は|が|も)?[\s　]*(?:(?:いたしました|しました|した|して|し)(?:が|けど|けれど(?:も)?)?[、,\s　]*)?"
    rf"(?P<now>{CURRENT_MARK.pattern})?(?:は|も)?[\s　]*"
    rf"{_PRESENT_FINDING}"
    rf"(?=[。！？!?;；\n、,]|$|が|けど|けれど)")

HISTORICAL_MARK = r"過去|既往|以前(?!から|より)|先月(?!から|より)|先週(?!から|より)|昨年|一昨年"
_NONCURRENT_MARK = re.compile(HISTORICAL_MARK)

_MEASURED_PAST_MARK = re.compile(rf"(?:{PAST_MARK})(?!から|より)")

_SENTENCE_PAST_LEAD = re.compile(rf"[ \t　]*(?:{PAST_MARK})(?!から|より)(?:は|に|の|も)?[、,]")

CONDITION_TIME = (r"(?:場合|とき|(?<![0-9０-９一二三四五六七八九十])"
                  r"(?<!採血)(?<!測定)(?<!検査)(?<!服用)(?<!投与)(?<!訪問)(?<!往診)時)")
CONDITION_LINK = r"なら(?!ない|なく|なかった|れ|ず|ぬ)|たら(?!しい)|れば"
_CONDITIONAL_MARK = re.compile(
    r"もし(?!ま(?:した|す|せん|しょう)|"
    r"て(?:いる|います|いない|いません|いた|いました|おり|おら|もら|下さい|ください|頂|いただ|ほしい|欲しい|くれ|しま|(?=$|[。！？!?、,\s]))|"
    r"た(?:い|が|こと|ため|為|ので|後|と(?:報告|連絡|記載)|(?=$|[。！？!?、,\s]))|"
    r"ない|なく(?!ても)|なかった|よう|ろ|もら(?:う|い|った)|らせ|らべ|っかり)|"
    rf"万一|万が一|{CONDITION_TIME}(?:は|には|に)|{CONDITION_LINK}")

# A standing order's comparator on a number (SpO2 90%以下で酸素開始) is a threshold, not a reading;
# 以下で推移/経過/安定 still reports the patient's own course. It conditions only its own clause
# (no break between it and the span), never a later measured value or request after a 、.
CONDITION_AFTER_READING = (
    r"[ \t　]*(?:(?:以上|以下|未満|超)"
    r"(?:で(?!推移|経過|安定|維持|続|変動|あ|し|す)|は|なら|の?(?:場合|時|とき))"
    r"|(?:を超え|を下回|を切)(?:る|た|った)?(?:と(?!の|こ)|なら|場合|時|とき))")
CONDITION_THRESHOLD = r"(?<=[0-9０-９%％℃度台LgＬ分回])" + CONDITION_AFTER_READING
_THRESHOLD_MARK = re.compile(CONDITION_THRESHOLD)

_UNCERTAIN_ADDITIVE = re.compile(
    r"もし(?:て(?:下さい|ください|頂|いただ|ほしい|欲しい|くれ)|たい|たこと|"
    r"なくては(?:ならない|いけない|だめ|ダメ|駄目)|ないと(?:ならない|いけない|だめ|ダメ|駄目)|"
    r"ま(?:した|す|せん(?:でした)?)(?:か|でしょうか))")

# Generation 13 reads more forms that keep a model's claim from standing as the patient's own
# present fact. Each is bound to the target: an owner or a time right before it, or its own
# predicate right after it. The same word elsewhere in the sentence tells of something else
# (咳が続いているので受診できますか asks about the visit, 3年前に転倒し、腰痛が… dates the fall).
# The target's own predicate, asked: at most one short word stands between the target and the asking ending.
_AXIS13_QUESTION = re.compile(r"(?:等|など)?(?:は|が|も|を)?[、,]?(?:[一-龥々]{1,2})?[ぁ-ん]{0,8}?"
                              r"(?:ます|ません|ました|です|でした|でしょう|ない|ある|いる|た)(?:でしょう)?か(?![らもど]|な[いく])")
_AXIS13_COUNT = r"(?:お?[0-9０-９一二三四五六七八九十数]+(?:名|人))"
_AXIS13_NEIGHBOUR = r"(?:方|人|患者|入居者|利用者|(?:男|女)性(?:入居者|利用者)?)"
_AXIS13_OTHER = (rf"(?:(?:別|他|ほか|同室|隣室)の{_AXIS13_NEIGHBOUR}|他(?:利用者|入居者|患者)|同室者"
                 rf"|(?:隣|向かい)の(?:お?部屋|居室|ベッド|席)の{_AXIS13_NEIGHBOUR}"
                 rf"|隣に(?:座る|いる){_AXIS13_NEIGHBOUR})(?:さん|様|さま)?")
_AXIS13_RESIDENT = rf"(?:{_AXIS13_OTHER}(?:{_AXIS13_COUNT})?|(?:利用者|入居者)(?:さん|様)?{_AXIS13_COUNT})"
_AXIS13_WORKER = rf"(?:担当者|担当職員|(?:夜勤|日勤)者{_AXIS13_COUNT}?|{STAFF_PERSON}[A-Za-zＡ-Ｚａ-ｚ]{{1,3}}(?:さん|様)?)"
# These owners hold for their own sentence only, unlike a named person, who owns what follows.
_AXIS13_OWNER = re.compile(
    rf"(?P<other>{_AXIS13_RESIDENT}(?:は|が|も|に|の)"
    rf"|{_AXIS13_WORKER}(?:は|が|も|の|ですが[、,]|[、, \t　])|{STAFF_PERSON}[、,])"
    rf"|(?P<family>(?:{FAMILY_PERSON})(?:さん|様|さま)?(?:[、, \t　]|の(?=[一-龥々]{{1,4}}(?:に|が|の))))"
    rf"|(?P<interview>(?:{FAMILY_PERSON})(?:さん|様|さま)?と(?:お話し?|面談|会話)したところ[、,])"
    r"|(?P<writer>(?:私|わたし|自分)(?:の(?:ほう|方))?(?:が|も)|(?:私|わたし|自分|当方)自身(?:は|が|も)?|当方(?:が|も)?)")
# What may stand between such an owner and what it owns: a time, a place, a part, a strength. A
# predicate of its own (他の方に迷惑がかかるほど, 私が訪問した際) gives the rest to someone else.
_AXIS13_BETWEEN = re.compile(r"[、,]?(?:\s*(?:[一-龥々ァ-ヶーA-Za-z0-9０-９]{1,8}(?:には|にも|に|は|も|から|より|で|の|まで)"
                             r"|強い|弱い|激しい|軽い|ひどい|少し))*\s*")
# An explicit recipient is more specific than the actor administering a drug.
# Include compound subjects so that 母本人 is not read as 本人.
_AXIS13_RECIPIENT = re.compile(
    rf"(?:(?P<other>{_AXIS13_OTHER})|(?P<person>{_COMPOUND_PERSON}|{OTHER_PERSON}|{FAMILY_PERSON}|{_SELF_PERSON}))"
    r"(?:に(?:対して?|は|も)?|へ)[ \t　]*$")
_AXIS13_ADMINISTRATION = re.compile(r"(?:を|は|も)?(?:投与|処方|与薬|注射|点滴|塗布|貼付)")
# A time before the present, told of the target that follows it at once (退院前は食欲不振が…,
# 数年前に合成薬Pを…). A since-form (入院前から) and a word for these days (この頃は, 日頃は) tell of now.
_AXIS13_PAST = re.compile(
    r"(?:(?:(?:退院|入院|手術)(?:前|直後|当初)|[0-9０-９一二三四五六七八九十数]{1,4}(?:年|か月|ヶ月|カ月)(?:ほど|くらい|ぐらい)?前)"
    r"(?:には|は|に|の|も)?|(?<!この)(?<!近)(?<!日)(?<!今)(?:頃|ころ)は"
    r"|(?:昨年|去年|一昨年)(?:の[春夏秋冬])?に|(?:若い時分|若い頃)に|[0-9０-９]{1,2}代の頃(?:は|に|、)"
    r"|(?:術後|退院後|入院後)しばらくは)[、,\s　]*(?:[み見]られた|認めた|出ていた|強い|激しい|軽い)?$")

# A denial follows what it denies, so a clause with none of these after the target cannot deny it.
_AXIS13_DENIAL = re.compile(
    r"(?<![少危])な[いく]|無[いく]|(?<![のおは])なし|(?<=[はもがを])なし|無し|な(?:かっ|ければ)|無かっ|ませ[んぬ]"
    r"|(?<=[かがさざただなばらわえけげせぜてでねべめれいきぎしじちにびみり])ず(?![かつっれ])|(?<=[一-龥]ま)ず"
    r"|ぬ(?=[、,。 ]|$)|ゼロ|否定|陰性|消失|消退|見当たら|[(（][-−－ー―‐][)）]")
# A denied recovery, a denied omission or "no problem" is not a denial of the target itself.
_AXIS13_NOT_DENIAL = re.compile(
    r"(?:おさま|治ま|収ま|改善(?:し|しき|され)?|軽快(?:し)?|消失(?:し)?|消え|治|止ま|取れ|引か|引け|抜け|下が|さが|やま"
    r"|[な無]くな|[良よ]くな|変わ|減|落ち着か)(?:ら|り|き|せ|れ|え)?(?:ず|な[いく]|ませ[んぬ]|なかっ)"
    r"|(?:忘れ|残し|漏れ|問題|支障|変わり|変化)(?:は|も|が)?(?:なし|無し|な[いく]|ありませ[んぬ]|ございませ[んぬ])")
# What makes the target something guarded against or only possible, bound to it: care that names
# it (脱水に注意, 褥瘡の予防) or a risk it may come to through one verb (ふらつきが出るおそれ).
_AXIS13_RISK_TARGET = re.compile(
    r"^(?:等|など)?(?:に|には|へ|への|の)?(?:十分|充分|引き続き|特に|も|くれぐれも)?(?:ご?注意|気を[つ付]け|留意|警戒|用心|備え)"
    r"|^(?:等|など)?(?:の)?(?:予防|防止|対策|リスク|危険性?|おそれ|恐れ|可能性|懸念)"
    r"|^(?:が|も|を|に|と)[一-龥々ぁ-ん]{1,6}?(?:る|す|く|い)(?:おそれ|恐れ|可能性|リスク|危険性?)"
    r"|^(?:が|も|は)(?:心配|懸念|不安)|^(?:が|も|は|に|を)?(?:出|起き|起こり|なり|つながり|生じ|招き)(?:やす|かね|うる|得る)"
    r"|^(?:に|へ)つなが|^を(?:防|避け)|^にならないよう|^が(?:出てきた|出た|起きた)際(?:は|に)"
    r"|^(?P<occasional>(?:る|が出る)?ことがあ(?:る|ります))")
_AXIS13_RISK_TITLE = r"(?:注意(?:事項|点)?|リスク|予防)"
_AXIS13_RISK_HEADING = re.compile(rf"(?:{_AXIS13_RISK_TITLE}|[【［\[]{_AXIS13_RISK_TITLE}[】］\]])[ \t　]*[:：]?")
_AXIS13_RISK_LEAD = re.compile(
    r"今後|これから|一般(?:的)?に|場合によっては|可能性|おそれ|恐れ|"
    rf"{_AXIS13_RISK_TITLE}[ \t　]*[:：】］\]]")
_AXIS13_REPORT_END = re.compile(r"[ \t　]*+(?:[。．.!！;；\n]|(?:が|けど|けれども?)[、,，]|$)")
# One listed finding: a noun with at most a short kana ending (痛み, 吐き気), a common kana-only one,
# or either after a short kana word and の (のどの痛み).
_AXIS13_ITEM = (r"(?:[一-龥々ァ-ヶーA-Za-z0-9]++(?:[ぁ-ゖ]{1,2}[一-龥々ァ-ヶーA-Za-z0-9]++){0,2}[ぁ-ゖ]{0,2}"
                r"|しびれ|むくみ|めまい|ふらつき|かゆみ|だるさ|ほてり|のぼせ|むせ(?:込み)?"
                r"|せき|たん|げっぷ|しゃっくり|ただれ|かぶれ|あざ|はれ|ふるえ|けいれん|くしゃみ|はきけ|むかつき|しこり|やけど)")
_AXIS13_LISTED = rf"(?:[ぁ-ゖ]{{1,4}}の)?{_AXIS13_ITEM}"
_AXIS13_SEPARATOR = r"(?:[、，,・/／]|や|と|及び|および)"
_AXIS13_FIELD_DENIAL = re.compile(r"[:：][ \t　]*(?:無|[-−－―])(?=[\s。！？!?;；、，,]|$)")
# A denial whose subject is the target: through listed neighbours and a report noun, with nothing else between.
# Commit each complete neighbour once. Only the last noun can share kana with the predicate.
_AXIS13_BOUND_DENIAL = re.compile(
    rf"(?:{_AXIS13_SEPARATOR}\s*{_AXIS13_LISTED}(?={_AXIS13_SEPARATOR}))*+(?:{_AXIS13_SEPARATOR}\s*{_AXIS13_LISTED})?"
    rf"(?:も{_AXIS13_LISTED}(?=も))?"
    r"(?:等|など)?(?:の(?:訴え|自覚|症状|所見|出現|徴候|兆候|様子|有無|異常|問題))?"
    r"\s*(?:[:：]\s*|については[「『]?|なんて(?:全然|全く)?し"
    r"|(?:(?:は|が|も|を)[、,]?|とも|共に|ともに|いずれも|どちらも)?"
    r"(?:特に|とくに|全く|まったく|一切|一度も|少しも|現在|今のところ|いまのところ"
    r"|(?:本日|今日|今朝)の(?:全身)?(?:確認|診察|観察|検査)では)?)"
    r"(?:なし|無し|な[いく](?!な[りっる])|無[いく](?!な[りっる])|なかっ|無かっ|ありませ|ございませ|認め(?:ず|な[いく]|ませ|られ(?:ず|ませ|な))"
    r"|(?:[見み]られ|聞かれ|確認(?:され|でき))(?:ず|ませ|な|て(?:い|お[りら])?(?:ませ|な[いく]|ず))|見当た(?:らず|らな|りませ)"
    r"|訴え(?:ず|なし|ませ|な[いく]|て(?:い|お[りら])?(?:ませ|な[いく]|ず)|られ(?:ず|な|ませ))"
    r"|出て(?:い|お[りら](?:れ)?)?(?:ませ|な[いく]|ず)|[(（][-−－ー―‐][)）]|否定|陰性|ゼロ)")
# A function that should be there: its absence (食欲がない) is the finding itself, not a denial of one.
# The label is that word and nothing else: with any other word (血尿, 黒い便, 痛みの表情, 副反応) it
# names a finding and is read as any other label is.
_AXIS13_FUNCTION = re.compile(r"食欲|便|尿|排便|排尿|便意|尿意|自尿|睡眠|意識|呼名反応|反応|元気|活気|発語|会話|返事"
                              r"|応答|体動|意欲|気力|体力|水分|食事|(?:(?:水分|食事|経口)(?:の)?)?摂取|嚥下|開眼|追視|表情|笑顔|飲水")
# 発熱なし copied whole as the finding's name carries its own denial; a verb's negative (眠れない) is a finding.
_AXIS13_LABEL_DENIED = re.compile(r"(?:なし|無し|(?:は|が|も)(?:な[いく]|無[いく]|ありませ[んぬ]?|ございませ[んぬ]?)|[(（][-−－ー―‐][)）])$")
# The one a relayed 自分/ご自身 points back to: the person the sentence names as its source.
_AXIS13_SOURCE = re.compile(
    rf"(?P<person>{FAMILY_PERSON}|{STAFF_PERSON})(?:さん|様|さま)?(?:から|より|いわく|曰く|によると|によれば|の話では|の話だと)")
_AXIS13_SELF = re.compile(r"(?:ご自身|自分|自身)(?:の|が|は|も)")
_PLANNED = re.compile(r"予定|計画|検討中|見込み")
_AXIS13_PLANNED = re.compile(
    rf"{_PLANNED.pattern}|検討(?:し|を)|方向で(?:調整|検討|進め|考え)|調整中|(?:導入|追加)(?:を|する)?(?:予定|方向)")
_AXIS13_REASON = re.compile(
    # あるから closes a report, while 昨日から belongs to its duration.
    r"ので(?!は|す|し)|の?(?:ため|為)(?!か)|(?<=[るすい])から(?!か)|けれど(?:も)?|けど|(?<=[るす])が"
    r"|(?<=おり)|(?<=あり)(?=[一-龥ァ-ヶ])(?!得)|(?<=て)いて(?=[一-龥ァ-ヶ])")
_AXIS13_RESUMED_REPORT = re.compile(
    r"(?:です|でした|だった|だ|てい(?:ます|ました|る|た))(?:が|けれど(?:も)?|けど)[ \t　]*(?=現在|本日|今日|今朝)")
_AXIS13_REPORTED_FINDING = re.compile(
    rf"(?:は|が|も|を)?(?:{CURRENT_MARK.pattern})?(?:は|も)?"
    # Keep the modifier tied to an affirmative predicate. An intervening
    # question, condition or second subject cannot complete the report.
    r"(?:(?:やや|かなり|とても|少し|時々|頻繁に)?(?:強く|弱く|激しく|ひどく|軽く)?"
    rf"(?:{_PRESENT_FINDING}|出て(?:いる|います|おり(?:ます)?)|認め(?:る|ます|られる|られます))"
    r"|ない|ありません|認めません)")
_CLAUSE_PUNCTUATION = re.compile(r"[。！？!?;；\n、，,]")
_AXIS13_BARE_DENIAL = re.compile(r"\s*(?:は|も)?\s*(?:なし|無し|不要)")
_AXIS13_USE_DENIED = re.compile(
    r"(?:使った|飲んだ|(?:内服|服用|使用|投与)した)こと(?:が|は|も)(?:ない|ありません|ございません)"
    r"|(?:服用|内服|服薬|使用|投与|投薬|与薬|貼付|貼用|塗布|点眼|点鼻|吸入|注射|点滴|継続|頓用|頓服|屯用"
    r"|(?P<order>処方|再開|追加|開始|導入))(?:は|を|も)?"
    r"(?:(?:して|されて|できて)(?:い|お[りら])?(?:な[いく]|ません|ず)|せず|しな[いく]|しません|されず|されな[いく]|されません|でき(?:ず|な[いく]|ません)"
    r"|なし|無し|な[くい](?!な[りっる])|無[くい](?!な[りっる]))"
    r"|飲(?:んで(?:い|お[りら])?(?:な[いく]|ません|ず)|まず|まな[いく]|みません|めて(?:い|お[りら])?(?:な[いく]|ません|ず)|めず|めな[いく]|めません)"
    r"|使(?:わず|わな[いく]|いません|って(?:い|お[りら])?(?:な[いく]|ません|ず)|えて(?:い|お[りら])?(?:な[いく]|ません|ず)|えず|えな[いく])"
    r"|(?:貼|塗)(?:らず|らな[いく]|りません|って(?:い|お[りら])?(?:な[いく]|ません|ず))")
MEDICATION_REFERENCE = re.compile(r"同薬|同剤|当該薬|この薬|その薬")
_REPEATED_DRUG = re.compile(r"([^。！？!?;；\n、，,]{1,60}?)(?:は|も|を|が)[ \t　]*[、,，]?[ \t　]*")
# A list can be closed after the second day instead of joined after the first.
_BOTH_DAYS = re.compile(
    r"[ \t　]*+(?:[、,，][ \t　]*+)?(?:(?:の)?両日(?:ともに?|共に)?|ともに?|共に|いずれも|どちらも)")
_AXIS13_CONTINUATION_LEAD = re.compile(
    rf"[ \t　]*(?:(?<!\n)\r?\n[ \t　]*)?(?:(?:(?P<drug>{MEDICATION_REFERENCE.pattern})|(?P<patient>{_SELF_PERSON})"
    r"|(?:(?P<now>現在|本日|今日|今朝|今|昨日(?:から|より))|(?P<past>昨日))"
    rf"(?:{_BOTH_DAYS.pattern}|と|・|まで)?|まだ|全く)"
    r"(?:から|より|は|も|を|が)?[ \t　]*(?:[、,，][ \t　]*)?)*")
# Only a question or condition attached to this predicate can make it
# hypothetical. ませんから is causal; a later question may ask about next steps.
_AXIS13_DENIAL_NONREPORT = re.compile(
    r"[ \t　]*+(?:(?:の|ん)(?:では|じゃ)|(?:こと|わけ|訳)はない|"
    r"(?:とのこと|そう|よう|状態|の|ん)?(?:(?:です|でした|でしょう|だった|だ)?[ \t　]*(?:(?:よね|ね)?[？?]|か(?!ら))"
    rf"|{CONDITION_TIME}|{CONDITION_LINK}|際|であれば|でしたら|だったら))")
# A denial may name its subject after the predicate (服用していないのは合成薬Bです).
# Check this even when the other medicine was omitted from the model's answer.
_AXIS13_DENIAL_FOCUS = re.compile(
    rf"の(?:は|が|も)[ \t　]*(?P<focus>{MEDICATION_REFERENCE.pattern}|{_SELF_PERSON}|{_AXIS13_RESIDENT}|{_AXIS13_WORKER}|"
    rf"{_COMPOUND_PERSON}|{FAMILY_PERSON}|{OTHER_PERSON}|{NAMED_PERSON}|"
    r"[一-龥々ァ-ヶーA-Za-zＡ-Ｚａ-ｚ0-9０-９]{0,20}(?:薬|剤|錠|カプセル)[一-龥々ァ-ヶーA-Za-zＡ-Ｚａ-ｚ0-9０-９]{0,12}|"
    rf"[ァ-ヶーA-Za-zＡ-Ｚａ-ｚ0-9０-９]{{3,24}})(?=です|でした|だ|[。！？!?;；\n]|$|{_AXIS13_DENIAL_NONREPORT.pattern})")


def target_clause(body, target_end):
    """The words after a target that can state its predicate: its own 、-clause, through a comma
    right after its particle (発熱は、ありません) and through the predicate a bare list of
    findings shares (咳、痰、呼吸困難いずれも認めず)."""
    start = target_end
    for mark in _CLAUSE_PUNCTUATION.finditer(body, target_end):
        if mark[0] not in "、，,":
            return body[target_end:mark.start()]
        last = body[start:mark.start()]
        if not (start == target_end and re.fullmatch(r"\s*(?:は|が|も)\s*", last)
                or len(last) <= 14 and re.search(rf"{_AXIS13_ITEM}[）)]?$", body[max(0, target_end - 16):target_end])
                and re.fullmatch(rf"\s*(?:{_AXIS13_SEPARATOR}?{_AXIS13_LISTED})?\s*", last)):
            return body[target_end:mark.start()]
        start = mark.end()
    return body[target_end:]


def _label_denied(label):
    written = _AXIS13_LABEL_DENIED.search(label)
    return written is not None and not _AXIS13_FUNCTION.fullmatch(label[:written.start()])


def denial_after(body, target_start, target_end):
    """Whether the target's own wording or its predicate region holds a denial that could apply to it."""
    if _label_denied(body[target_start:target_end]) or _AXIS13_FIELD_DENIAL.match(body, target_end):
        return True
    clause = target_clause(body, target_end)
    # A following predicate can deny a different fact (咳が強まり会話もできません).
    if re.match(r"(?:が|は|も)?(?:強まり|悪化し|増え|ひどくなり|続き|あり|して)[一-龥々ァ-ヶー]", clause):
        return False
    return _AXIS13_DENIAL.search(_AXIS13_NOT_DENIAL.sub("", clause)) is not None


def denial_bound(body, target_start, target_end):
    """Whether the label or words right after it deny this finding (軟便なし／痛みの訴えはありません)."""
    return (_label_denied(body[target_start:target_end]) or _AXIS13_FIELD_DENIAL.match(body, target_end) is not None
            or _AXIS13_BOUND_DENIAL.match(body, target_end) is not None)


def _same_drug(target, name):
    return bool(MEDICATION_REFERENCE.fullmatch(target)
                or locate_quote_span(target, name, dashes=True) == (0, len(target)))


def _denial_after(body, pos, name, subject):
    """A continuation may restate the medicine between its owner and time."""
    past_end = current_end = -1
    patient = False
    for named in (False, True):
        lead = _AXIS13_CONTINUATION_LEAD.match(body, pos)
        if not lead or (lead["patient"] and subject != "patient"):
            break
        past_end = max(past_end, lead.end("past"))
        current_end = max(current_end, lead.end("now"))
        patient |= bool(lead["patient"])
        denial = _AXIS13_USE_DENIED.match(body, lead.end())
        if denial:
            # The nearest day dates the dose (本日、昨日は…と判明).
            if past_end > current_end:
                if current_end < 0 or not (
                    body.startswith(("と", "・"), current_end)
                    or body.startswith("も", current_end) and body.startswith("も", past_end)
                    or _BOTH_DAYS.match(body, past_end)
                ):
                    break
            return denial, named or bool(lead["drug"]), current_end >= 0 or patient
        if named:
            break
        repeated = _REPEATED_DRUG.match(body, lead.end())
        if not repeated or not _same_drug(repeated[1], name):
            break
        pos = repeated.end()
    return None


def use_denied(body, start, end, *, name, subject, action, affirmed):
    """Check this drug's denial, including an explicit correction next to a shortened quote."""
    # Attribute evidence may span several sentences. Only an immediate continuation
    # without another subject can supply a denial after the first clause.
    stop = _CLAUSE_PUNCTUATION.search(body, start, end)
    if not affirmed and (_AXIS13_BARE_DENIAL.match(body, start, end)
            or _AXIS13_USE_DENIED.search(body, start, stop.start() if stop else end)):
        return True
    if stop is None:
        # A short quote can end just before the punctuation. Do not skip
        # intervening words: they may name a different drug or person.
        stop = _CLAUSE_PUNCTUATION.match(body, end)
        if stop is None:
            return False
    if affirmed and stop[0] in "、，,":
        # A count after a report of use still belongs to this medicine.
        after = _CLAUSE_PUNCTUATION.search(body, stop.end(), end)
        if after and medication_stock_only(body[stop.end():after.start()]):
            stop = after
    following = _denial_after(body, stop.end(), name, subject)
    if not following:
        return False
    denial, same_drug, correction = following
    # Denying a new order does not deny an existing regimen. A claimed
    # start or a record without its own use predicate still needs the check.
    if denial["order"] and action != "start" and (affirmed or _reported_medication_use(body[start:stop.start()])):
        return False
    # Read the ending on the original. Outside the evidence only an explicit
    # same-drug correction can withhold a claim, never add a fact or a dose.
    focus = _AXIS13_DENIAL_FOCUS.match(body, denial.end())
    if (_AXIS13_DENIAL_NONREPORT.match(body, focus.end() if focus else denial.end())
            or _PAST_DENIAL_NOW_TAKEN.match(body, denial.end())):
        # Neither a question nor an explicitly superseded past denial
        # disproves a separately supported current-use report.
        return denial.end() <= end and not affirmed and not _reported_medication_use(body[start:stop.start()])
    if focus:
        target = focus["focus"]
        if re.fullmatch(_SELF_PERSON, target):
            return subject == "patient" and (same_drug or denial.end() <= end)
        return _same_drug(target, name)
    # A direct affirmative requires an explicit current correction or a reference.
    return same_drug or (denial.end() <= end and (not affirmed or correction))


def _under_risk_heading(body, target_end):
    """A standalone caution heading covers the following statement, never a new field or report."""
    line = body.rfind("\n", 0, target_end)
    if line < 0:
        return False
    heading = body[body.rfind("\n", 0, line) + 1:line].strip()
    if not _AXIS13_RISK_HEADING.fullmatch(heading):
        return False
    return not (_SCOPE_HEADING.match(body, line + 1, target_end)
                or re.search(r"[。！？!?;；]", body[line + 1:target_end]))


def risk_target(body, target_end, *, before=""):
    """Whether the words right after the target make it a risk or something guarded against (脱水に注意)."""
    tail = body[target_end:target_end + 32]
    risk = _AXIS13_RISK_TARGET.match(tail)
    if not risk:
        return False
    # A complete intermittent report needs no explicit 本日も. A warning,
    # a question or an open predicate (…ので注意) cannot establish it.
    return not (risk["occasional"] and not _AXIS13_RISK_LEAD.search(before)
                and not _under_risk_heading(body, target_end)
                and _AXIS13_REPORT_END.match(body, target_end + risk.end()))


def _axis13_owner(body, start, end, medication):
    """The owner the target's own sentence names for it, as (position, subject), or None."""
    left = max(body.rfind(mark, 0, start) for mark in "。！？!?;；\n") + 1
    found = None
    for match in _AXIS13_OWNER.finditer(body, left, start):
        between = body[match.end():start]
        if not _AXIS13_BETWEEN.fullmatch(between):
            continue
        # The writer owns a medicine only when said so (私も, 私自身が): as the one who set or
        # handed the drug they are no owner. This holds for the forms generation 13 adds: 私が
        # and 自分が were owners before it through _PERSON, whatever follows them.
        if match["writer"] and (medication and not re.search(r"(?:も|自身(?:は|が|も)?)$", match[0])
                                or match[0] == "当方" and between.strip()):
            continue
        # A report after speaking with a relative can concern either the relative or the patient.
        found = (match.start(), "other" if match["other"] else "family" if match["family"] else "unknown")
    own = max(_AXIS13_SELF.finditer(body, left, start), key=lambda m: m.start(), default=None)
    if own is not None and (found is None or own.start() > found[0]) and _AXIS13_BETWEEN.fullmatch(body, own.end(), start):
        source = max(_AXIS13_SOURCE.finditer(body, left, own.start()), key=lambda m: m.start(), default=None)
        if source is not None:
            found = (own.start(), person_scope(source["person"], None))
    if re.match(rf"の(?:出ている|ある)?(?:方|人|者)(?:が|は|も)?(?:{_AXIS13_COUNT}|出|い(?:る|ます|て)|お(?:り|られ))", body[end:]):
        return end, "other"
    if medication and re.match(rf"(?:は|も)?(?:{FAMILY_PERSON})(?:さん|様|さま)?の(?:もの|物|薬|お薬|分)", body[end:]):
        return end, "family"
    if medication and _AXIS13_ADMINISTRATION.match(body, end):
        recipient = _AXIS13_RECIPIENT.search(body, left, start)
        if recipient:
            return recipient.start(), "other" if recipient["other"] else person_scope(recipient["person"], None)
    return found



# Causal から is not a question; indirect questions (したか確認) still are.
_QUESTION = re.compile(r"(?:しました|した|します|していました|している|しています|しません|しませんでした|です|でした)"
                       r"(?:か|でしょうか)(?!ら)|かどうか")

# A bare もし stays conditional unless it is visibly additive も＋し after a noun
# (清拭もし、 / 採血もしておき / もしくは) with no consequent anywhere later in the sentence.
_ADDITIVE_MOSHI = re.compile(r"(?<=[一-龥々ァ-ヶーA-Za-z0-9])もし(?=[、,]|て|た|ま|くは|ながら|つつ)")
_CONSEQUENT = re.compile(r"[^。！？!?\n]*?(?:れば|ければ|たら|なら|ても|場合|とき|際)")
_MEASURED_CONDITION = r"(?:体温|血圧|脈拍|呼吸数|血糖値?|SpO[2₂]|酸素飽和度)"
_CONDITION_MEASUREMENT = re.compile(rf"{_MEASURED_CONDITION}(?:が|は)?\s*$", re.I)
_CONDITION_PATIENT = re.compile(rf"{_SELF_PERSON}(?P<link>の|に|が|は)[、，,\s]*+(?:もし\s*)?$")
_PATIENT_FINDING = re.compile(
    rf"(?:{_MEASURED_CONDITION}|{'|'.join(map(re.escape, SYMPTOMS))}|[胸腹頭背腰]痛|熱)"
    r"(?=(?:が|は|も|を)?(?:あ|な|出|起|生じ|続|見られ|みられ|認め|強|増|し|の?場合|の?とき|時|なら|\d)|$)", re.I)


def condition_prefix(lead, condition):
    """Leave any omitted digits, decimal point, negation or earlier condition for the caller to reject."""
    measurement = _CONDITION_MEASUREMENT.search(lead) if re.match(r"\d", condition) else None
    if measurement:
        lead = lead[:measurement.start()]
    owner = _CONDITION_PATIENT.search(lead)
    # 本人に発熱があれば names the patient. 本人に電話があれば restricts
    # the recipient, which must remain in the reported condition.
    if not owner or (owner["link"] in ("に", "の") and not measurement and not _PATIENT_FINDING.match(condition)):
        return lead
    return lead[:owner.start()]


def _has_condition(body, start, end, span=None, *, dated_vital=False):
    for match in _CONDITIONAL_MARK.finditer(body, start, end):
        # 「SpO2 88%ならびに血圧…」 lists observations. Keep the old
        # conditional reading for historical extraction proofs.
        if dated_vital and body.startswith("ならびに", match.start()):
            continue
        if (not match.group().startswith("もし") or not _ADDITIVE_MOSHI.match(body, match.start())
                or _CONSEQUENT.match(body, match.end())):
            return True
    for match in _THRESHOLD_MARK.finditer(body, start, end):
        if span is None:
            return True
        gap = body[span:match.start()] if match.start() >= span else body[match.end():span]
        if _SCOPE_BREAK.search(gap) is None:
            return True
    return False


# A period ends a clause only when it closes a value, so 120/80. ends its
# sentence while 80.5, a.m. and ... stay inside the clause they belong to.
# 「昨日、1. 体温38.5℃」's 1. is a list number, not a value end: a period does
# not break when its 1-2 digit run opens right after a hard separator (with
# optional spacing) — but 「血圧 80.」's space before a value is ordinary
# spacing. Widths are enumerated because look-behind must be fixed width.
_PERIOD_BREAK = (
    r"(?<=\d)"
    r"(?<![、,。:：;；！？!?\n]\d)(?<![、,。:：;；！？!?\n][\s　]\d)"
    r"(?<![、,。:：;；！？!?\n][\s　][\s　]\d)"
    r"(?<![、,。:：;；！？!?\n]\d\d)(?<![、,。:：;；！？!?\n][\s　]\d\d)"
    r"(?<![、,。:：;；！？!?\n][\s　][\s　]\d\d)"
    r"[.．](?!\d)"
)
_SCOPE_BREAK = re.compile(rf"[。！？!?;；\n、,]|{_PERIOD_BREAK}|しかし|ただし|だが|けれど(?:も)?|(?<![一-龥ぁ-んァ-ヶ])一方(?:で)?(?=$|[、, \t　])")

# The one width normalization every vital reading uses. Full-width ASCII (U+FF01-FF5E) and the ideographic
# space become their half-width forms one character for one, so a position in the folded text is the same
# position in the original and a quote is cut from the original there. Circled, superscript and subscript
# digits (①, ², ₂) stay as written: they are no part of a reading.
_WIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)} | {0x3000: 0x20}


def fold_width(text):
    """Text with full-width ASCII and the ideographic space in half width, character for character."""
    return text.translate(_WIDTH) if isinstance(text, str) else text


CLINICAL_CUE = (r"搬送|急変|意識|反応|呼吸|SpO[2₂]|血圧|体温|発熱|高熱|疼痛|痛み|[胸腹頭背腰]痛|苦し|"
                r"出血|転倒|死亡|逝去|心肺|酸素|けいれん|痙攣|脱水|嘔吐|吐血|血尿|冷汗|(?:BP|BS|Glu)\s*\d")
_REASON_CUE = re.compile(r"至急|緊急|救急|" + CLINICAL_CUE, re.I)
URGENCY_LABEL = re.compile(rf"(?:{_VITAL_OWNER}|SpO₂)(?:数|値|飽和度)?", re.I)
URGENCY_READING = re.compile(
    rf"{URGENCY_LABEL.pattern}[ \t　]*+(?:[はが:=][ \t　]*+)?(?:[、,][ \t　]*+)?(?=(?P<number>\d+(?:\.\d+)?))", re.I)


def person_scope(person, patient_name):
    # 「同居の娘さん」: _NAMED_PERSON also takes の, so read its relation tail, not the whole as a name.
    if re.fullmatch(rf"(?:.+の)?(?:{FAMILY_PERSON})(?:ご本人|本人)?(?:自身)?", person):
        return "family"
    if re.fullmatch(rf"(?:{OTHER_PERSON})(?:ご本人|本人)?(?:自身)?", person):
        return "other"
    alias = person.removesuffix("自身").removesuffix("ご本人").removesuffix("本人").removesuffix("さん").removesuffix("様")
    alias = re.sub(r"\s+", "", alias)
    name = re.sub(r"\s+", "", patient_name) if isinstance(patient_name, str) else ""
    # Strip an explicit time modifier, never a の inside another person's name.
    known_name = bool(name) and (alias == name or re.fullmatch(
        rf"(?:{CURRENT_MARK.pattern})の{re.escape(name)}", alias) is not None)
    return "patient" if re.fullmatch(_SELF_PERSON, person) or known_name else "unknown"

class _Boundaries(NamedTuple):
    clauses: tuple[int, ...]
    sentences: tuple[int, ...]
    measurements: tuple[int, ...]
    dated_owners: tuple[tuple[int, int, int], ...]


@functools.lru_cache(maxsize=32)
def _scope_puncts(body):
    """Index breaks and the original offsets of people explicitly owning dated measurements."""
    clauses = tuple(m.start() for m in re.finditer(rf"[。！？!?;；、,\n]|{_PERIOD_BREAK}", body))
    sentences = tuple(i for i in clauses if body[i] not in "、,")
    dated = []
    if "測定" in body or "検査" in body or "採血" in body:
        previous = 0
        for marker in DATED_MEASUREMENT.finditer(body):
            left = max(previous, _sentence_start(body, marker.start(), clauses))
            owner = _DIRECT_OWNER.search(body, left, marker.start())
            if owner:
                dated.append((marker.end(), *owner.span("person")))
            previous = marker.end()
    return _Boundaries(clauses, sentences, tuple(i for i in sentences if body[i] not in ";；"), tuple(dated))


def _sentence_start(body, start, stops):
    """Match the original prefix scan even if the target starts inside a decimal.

    A period right before the target has no following digit in the prefix. The
    whole-body index can omit it, so evaluate just that one boundary again.
    """
    if start and body[start - 1] in ".．" and re.compile(_PERIOD_BREAK).match(body, start - 1, start):
        return start
    index = bisect.bisect_left(stops, start)
    return stops[index - 1] + 1 if index else 0

def _axis12_invalid_colon_label(label, after):
    """Numeric time/ratio and URL colons are not conservative field labels."""
    return bool(re.search(r"(?:^|[\s　])[0-9０-９]+(?:[./-][0-9０-９]+)*$", label.strip())
                or label.strip().casefold() in ("http", "https") or after.lstrip().startswith("//"))


def _axis12_colon_heading(body, match):
    """(valid, has_inline_value) for a gen12 colon heading candidate."""
    if match[2] is None:
        return True, False
    colon = re.search(r"[:：]", body[match.start():match.end()])
    if colon is None:
        return True, False
    label = match[2].strip()
    colon_end = match.start() + colon.end()
    line_end = body.find("\n", colon_end)
    if line_end < 0:
        line_end = len(body)
    value = body[colon_end:line_end]
    if _axis12_invalid_colon_label(label, value):
        return False, bool(value.strip())
    return True, bool(value.strip())



_AXIS12_FIELD_LABEL = re.compile(r"([^\n、,。:：]{1,24})[:：]")
_AXIS12_MEASUREMENT_START = re.compile(rf"(?:{_VITAL_OWNER})\s*(?:は|が|[0-9０-９])", re.I)
_AXIS12_LIST_START = re.compile(r"(?:[・●◦◆◇*-]|[①-⑳]|\(?\d{1,2}\)|\d{1,2}[.)])")


def _axis12_field_label_at(body, pos):
    """Whether pos starts a conservative field label followed by a colon."""
    match = _AXIS12_FIELD_LABEL.match(body, pos)
    if match is None:
        return False
    label = match[1]
    after = body[pos + match.end():]
    return not _axis12_invalid_colon_label(label, after)


def _axis12_measurement_at(body, pos):
    return _AXIS12_MEASUREMENT_START.match(body, pos) is not None


def _axis12_continuation_line(line):
    stripped = line.lstrip(" \t　")
    return bool(stripped) and (len(stripped) != len(line)
                               or _AXIS12_LIST_START.match(stripped) is not None)


def _axis12_planned_field_end(body, match):
    """End of a gen12 planned field with an inline value; commas enumerate inside the field."""
    colon = re.search(r"[:：]", body[match.start():match.end()])
    if colon is None:
        return match.end()
    content = match.start() + colon.end()
    line_end = body.find("\n", content)
    if line_end < 0:
        line_end = len(body)
    for delimiter in re.finditer(r"[、,]", body[content:line_end]):
        pos = content + delimiter.end()
        while pos < line_end and body[pos] in " \t　":
            pos += 1
        if _axis12_field_label_at(body, pos) or _axis12_measurement_at(body, pos):
            return pos
    pos = line_end
    while pos < len(body):
        next_start = pos + 1
        next_end = body.find("\n", next_start)
        if next_end < 0:
            next_end = len(body)
        if not _axis12_continuation_line(body[next_start:next_end]):
            return next_start
        pos = next_end
    return len(body)


@functools.lru_cache(maxsize=32)
def _axis12_planned_ranges(body):
    """(start, end) spans covered by gen12 planned fields with inline values."""
    ranges = []
    for match in _SCOPE_HEADING.finditer(body):
        label = (match[1] or match[2] or match[3] or "").strip()
        valid, inline_value = _axis12_colon_heading(body, match)
        if valid and inline_value and re.search(r"予定|目標|参考|基準", label):
            ranges.append((match.start(), _axis12_planned_field_end(body, match)))
    return tuple(ranges)


def _axis12_planned_time_applies(body, mark_start, target_start):
    """Whether a planned word in a gen12 value-carrying field still covers target_start."""
    containing = next((span for span in _axis12_planned_ranges(body) if span[0] <= mark_start < span[1]), None)
    return containing is None or containing[0] <= target_start < containing[1]


_STAFF_LINE = "staff-line"  # event subject: a provider field's own line; its phase slot holds the line's end


@functools.lru_cache(maxsize=4)
def _owner_spans(body):
    """Reuse only the person offsets across readers of this post, never a reader's verdict."""
    return (tuple(match.span("person") for match in _PERSON.finditer(body)),
            tuple(match.span("person") for match in _BARE_OWNER.finditer(body)))


@functools.lru_cache(maxsize=32)
def _scope_events(body, patient_name, provider_fields, axis_version=11):
    """Collect span-independent person/period events once per body, sorted by position, for patient_source_scope."""
    events, assignments = [], []
    # _REPORTING/_CLINICAL_ACTOR are matched in place (pos), never on a copied tail.
    stops = _scope_puncts(body).sentences
    for match in _SCOPE_HEADING.finditer(body):
        label = (match[1] or match[2] or match[3] or "").strip()
        valid_heading, inline_value = _axis12_colon_heading(body, match) if axis_version >= 12 else (True, False)
        if not valid_heading:
            continue
        if (provider_fields and (
                re.fullmatch(r"(?:.*(?:担当(?:医師|看護師|薬剤師|ケアマネ|スタッフ|職員)|主治医|診療医)(?:名|氏名|名前)?"
                             r"|(?:医師|看護師|薬剤師|ケアマネ)(?:名|氏名|名前))", label)
                or (match[2] is not None and re.fullmatch(r".+(?:医師|看護師|薬剤師|ケアマネ)", label)))
                and not re.search(rf"{FAMILY_PERSON}|本人|自身|自分|症状|状態|体調|既往|病歴|受診|入院|退院|体温|血圧|服薬", label)):
            assignments.append(match.span())
            if axis_version >= 13:
                # What the field's own line goes on to tell is told of the one it names (担当看護師：発熱のため欠勤).
                line = body.find("\n", match.end())
                events.append((match.start(), _STAFF_LINE, len(body) if line < 0 else line))
            continue  # Provider assignment/signature fields do not own the patient's schedule.
        # A report-source heading is not the clinical subject below it.
        if re.fullmatch(rf"(?:{FAMILY_PERSON}|{OTHER_PERSON}|{NAMED_PERSON})(?:から|より)", label):
            continue
        # 【ヘルパー報告】: a staff report heading names its writer, not the subject.
        if re.fullmatch(rf"(?:{STAFF_PERSON})(?:から|より)?の?(?:報告|記録|連絡|申し送り)", label):
            continue
        if re.fullmatch(rf"{_COMPOUND_PERSON}|{NAMED_PERSON}", label):
            events.append((match.start(), person_scope(label, patient_name), None))
        elif re.search(OTHER_PERSON, label):
            events.append((match.start(), "other", None))
        elif re.search(FAMILY_PERSON, label):
            events.append((match.start(), "family", None))
        elif re.search(_SELF_PERSON, label):
            events.append((match.start(), "patient", None))
        if re.search(r"過去|既往|以前", label):
            events.append((match.start(), None, "past"))
        elif re.search(r"予定|目標|参考|基準", label):
            if not (axis_version >= 12 and match[2] is not None and inline_value):
                events.append((match.start(), None, "planned"))
        elif re.search(r"現在|現状|本日|本人|患者", label):
            events.append((match.start(), None, "current"))
    persons, bare = _owner_spans(body)
    for position, tail in persons:
        if any(left <= position < right for left, right in assignments):
            continue
        person = body[position:tail]
        if _REPORTING.match(body, tail) and not re.fullmatch(_SELF_PERSON, person) and not re.fullmatch(_COMPOUND_PERSON, person):
            continue
        if (re.fullmatch(STAFF_PERSON, person)
                and _CLINICAL_ACTOR.match(body, tail)):
            k = bisect.bisect_left(stops, position)
            before = body[stops[k - 1] + 1 if k else 0:position]
            k = bisect.bisect_left(stops, tail)
            after = body[tail:stops[k] if k < len(stops) else len(body)]
            if _CLINICAL_RECIPIENT.search(before) and not re.search(r"自身|自分", after):
                continue  # A prescribing/measuring clinician is the actor, not the recipient.
        # Only a complete care/measurement action names the actor rather than the owner.
        # Self-measurement, illness and modified/ambiguous clauses keep the staff owner.
        if re.fullmatch(CARE_WORKER, person) and _CARE_ACTOR.match(body, tail):
            continue
        subject = person_scope(person, patient_name)
        events.append((position, subject, None))
    for position, tail in bare:
        if not any(left <= position < right for left, right in assignments):
            events.append((position, person_scope(body[position:tail], patient_name), None))
    events.sort(key=lambda event: event[0])
    owners = tuple(event for event in events if event[1] is not None)
    periods = tuple((at, phase) for at, subject, phase in events if subject is None)
    return owners, periods

def _source_scope_axes(body, start, end, *, patient_name=None, default="patient", provider_fields=False,
                         measurement=False, axis_version=11, medication=False, label=None, dated_vital=False):
    """Parse the existing person and period axes without collapsing either one."""
    if not isinstance(body, str) or not 0 <= start < end <= len(body):
        return "unknown", "unknown"
    # Non-str names never match (_person_scope), so None keeps the cache key hashable.
    owners, periods = _scope_events(body, patient_name if isinstance(patient_name, str) else None,
                                    bool(provider_fields), axis_version)
    # Owner phrases and break words never span these marks, so only the span's own clause is scanned.
    boundaries = _scope_puncts(body)
    puncts = boundaries.clauses
    marks = bisect.bisect_left(puncts, start - 1)  # `$` may sit before a trailing newline at start-1
    owner = _DIRECT_OWNER.search(body, puncts[marks - 1] + 1 if marks else 0, start)
    # Each axis takes the last applicable event, including the last one at an equal
    # position. A signature stops owning the text at the end of its own line.
    index = bisect.bisect_right(periods, start, key=lambda event: event[0])
    period = periods[index - 1][1] if index else "current"
    scope, named = default, -1
    index = bisect.bisect_right(owners, start, key=lambda event: event[0])
    for i in range(index - 1, -1, -1):
        position, subject, line_end = owners[i]
        if subject == _STAFF_LINE and start >= line_end:
            continue
        scope, named = ("other" if subject == _STAFF_LINE else subject), position
        break
    if owner is not None and owner.start() >= named:
        scope, named = person_scope(owner["person"], patient_name), owner.start()
    if dated_vital and boundaries.dated_owners:
        # In 妻の2026-09-19測定で体温…, the date is the immediate object
        # of の. Never carry it to another sentence or past a newer owner.
        index = bisect.bisect_right(boundaries.dated_owners, start, key=lambda event: event[0])
        if index:
            _, position, tail = boundaries.dated_owners[index - 1]
            if position >= max(named, _sentence_start(body, start, boundaries.sentences)):
                scope, named = person_scope(body[position:tail], patient_name), position
    if axis_version >= 13:
        own_start, own_end = label or (start, end)
        mark = _axis13_owner(body, own_start, own_end, medication)
        if mark is not None and mark[0] >= named:
            scope = mark[1]
    if axis_version >= 12 and any(left <= start < right for left, right in _axis12_planned_ranges(body)):
        period = "planned"
    # Qualifiers are evaluated in the span's own source clause, not from an
    # unrelated patient's/history sentence elsewhere in the same message.
    marks = bisect.bisect_left(puncts, start)
    left = puncts[marks - 1] + 1 if marks else 0
    left = max((m.end() for m in _SCOPE_BREAK.finditer(body, left, start)), default=left)
    right = _SCOPE_BREAK.search(body, end)
    clause = body[left:right.start() if right else len(body)]
    sentence = _sentence_start(body, start, boundaries.sentences)
    condition_start = max((m.end() for m in _SCOPE_BREAK.finditer(body, sentence, start)
                           if m.group() not in "、,"), default=sentence)
    if _has_condition(body, condition_start, right.start() if right else len(body), start, dated_vital=dated_vital):
        return scope, "conditional"
    if _QUESTION.search(clause) or right is not None and body[right.start()] in "？?":
        return scope, "unknown"
    if _UNCERTAIN_ADDITIVE.search(clause):
        return scope, "unknown"
    if period != "current" and not CURRENT_MARK.search(clause):
        return scope, period
    if measurement and CURRENT_MARK.search(clause) and (
            _NONCURRENT_MARK.search(clause) or _MEASURED_PAST_MARK.search(clause)):
        # 「昨日の体温38.5℃と本日の体温36.5℃」: one clause with both times — each reading
        # takes the nearest time word written before it within the clause
        before = body[left:start]
        nearest = max([(m.end(), "past") for rx in (_NONCURRENT_MARK, _MEASURED_PAST_MARK)
                       for m in rx.finditer(before)]
                      + [(m.end(), "current") for m in CURRENT_MARK.finditer(before)], default=None)
        if nearest is not None:
            return scope, nearest[1]
    past = _NONCURRENT_MARK.search(clause)
    if measurement and not past:
        sentence = _sentence_start(body, start, boundaries.measurements)
        past = _MEASURED_PAST_MARK.search(clause) or _SENTENCE_PAST_LEAD.match(body, sentence, start)
    if past and not (CURRENT_MARK.search(clause) or URGENT_REQUEST.search(clause)):
        return scope, "past"
    if re.search(r"(?:予定|目標|参考|基準)(?:の|は|値|:|：)", clause) and not CURRENT_MARK.search(clause):
        return scope, "planned"
    return scope, "current"

def patient_source_scope(body, start, end, *, patient_name=None, default="patient", provider_fields=False,
                         measurement=False, dated_vital=False):
    """Preserve the legacy scope projection for existing current-state consumers."""
    subject, period = _source_scope_axes(body, start, end, patient_name=patient_name, default=default,
                                        provider_fields=provider_fields, measurement=measurement, dated_vital=dated_vital)
    return subject if subject != "patient" or period == "current" else period


def assertion_start(body, start):
    """Start of the target's own assertion: its sentence part, from the nearest explicit owner."""
    left = max(body.rfind(mark, 0, start) for mark in "。！？!?;；\n") + 1
    left = max((m.end() for m in _SCOPE_BREAK.finditer(body, left, start)
                if m.group() not in "、,"), default=left)
    # A later explicit owner begins a new assertion, not the earlier person's time.
    owners = list(_PERSON.finditer(body, left, start))
    return owners[-1].start() if owners else left


def assertion_stop(body, end, limit):
    """End of the target's own assertion before ``limit``: a later explicit owner starts another one."""
    owner = _PERSON.search(body, end, limit)
    return owner.start() if owner else limit


def _target_predicate(body, end, limit):
    return _TARGET_PREDICATE.match(body, end, assertion_stop(body, end, limit))


def target_continuing(body, end, limit):
    """Whether the target's own predicate states that it continues."""
    match = _target_predicate(body, end, limit)
    return bool(match and match["cont"])


def _reported_apart_from_plan(body, end, plan, limit, medication):
    """A complete report can give the reason for a separate plan (咳があるので薬を検討)."""
    # A plan to stop is not a completed stop if the same drug is still being taken.
    if medication and (turn := _AXIS13_RESUMED_REPORT.match(body, plan.end(), limit)):
        if _reported_medication_use(body[turn.end():limit]):
            return True
    link = _AXIS13_REASON.search(body, end, plan.start())
    if link is None:
        return False
    predicate = body[end:link.start()]
    if medication:
        return _reported_medication_use(predicate)
    phrase = "".join(predicate.split())
    return bool(_TARGET_PREDICATE.fullmatch(phrase) or _AXIS13_REPORTED_FINDING.fullmatch(phrase))


def source_current(body, start, end, limit):
    """Whether the target's own predicate states it as current; an unknown form is not current."""
    if _LEADING_CURRENT.search(body[assertion_start(body, start):start]):
        return True
    match = _target_predicate(body, end, limit)
    return bool(match and (match["now"] or match["cont"]))


def axis_version_for_extraction(extract_version):
    """Map a stored extraction generation to the source-axis rules used when it was made."""
    return extract_version if type(extract_version) is int and extract_version >= 12 else 11


def source_axes(body, start, end, *, default="patient", axis_version=11, medication=False, label=None,
                provider_fields=False, patient_name=None, dated_vital=False):
    """Return independent reported person and period axes for a grounded assertion.

    ``label`` is the span of the item's whole label when the located target is a part of it.
    ``provider_fields`` leaves a provider assignment or signature field (担当看護師：…) out of the owners."""
    subject, period = _source_scope_axes(body, start, end, patient_name=patient_name, default=default,
                                         axis_version=axis_version, medication=medication, label=label,
                                         provider_fields=provider_fields, dated_vital=dated_vital)
    if period in ("conditional", "unknown"):
        return subject, period
    left = assertion_start(body, start)
    before = body[left:start]
    if _has_condition(body, left, start, start, dated_vital=dated_vital):
        return subject, "conditional"
    own = label or (start, end)
    if axis_version >= 13 and (_AXIS13_QUESTION.match(body, own[1])
                               or not medication and risk_target(body, own[1], before=before)):
        return subject, "unknown"
    if axis_version >= 13:
        after = body[own[1]:own[1] + 80]
        if medication and re.match(
                r"(?:の)?(?:服用|内服|使用|投与|処方)歴(?:が|は|も)?(?:あり|ある|あります)(?=[。、，,；;\s]|$)", after):
            return subject, "past"
        if not medication and re.match(
                r"持ち(?:だった|でした)|が(?:出て|出現し|あり)[、,][^。、，,！？!?;；\n]{1,40}た経過があ(?:る|ります)", after):
            return subject, "past"
    times = [(m.end(), "current") for m in CURRENT_MARK.finditer(before)]
    times += [(m.end(), "past") for rx in (_NONCURRENT_MARK, _MEASURED_PAST_MARK) for m in rx.finditer(before)]
    if axis_version >= 13 and _AXIS13_PAST.search(body[left:own[0]]):
        # A past start date can qualify the same medicine's explicit ongoing course.
        ongoing = medication and medication_continues_after_start(body, own[1])
        times.append((len(before) + 1, "current" if ongoing else "past"))
    times += [(m.end(), "planned") for m in re.finditer(r"明日|翌日|来週|来月|予定|計画", before)
              if axis_version < 12 or _axis12_planned_time_applies(body, m.start(), start)]
    if times:
        period = max(times)[1]
    stop = _SCOPE_BREAK.search(body, end)
    limit = stop.start() if stop else len(body)
    if axis_version < 13:
        tail = body[start:limit]
        if _PLANNED.search(tail) and not CURRENT_MARK.search(tail):
            period = "planned"
    elif ((plan := _AXIS13_PLANNED.search(body, start, limit))
          and not _reported_apart_from_plan(body, own[1], plan, limit, medication)):
        # 「現在検討中」 dates the deliberation, not the proposed treatment.
        period = "planned"
    return subject, period


def source_assertion_span(body, surface, *, anchor=None):
    """Locate a unique or explicitly bound target and its existing source-clause boundaries."""
    if not isinstance(body, str) or not isinstance(surface, str):
        return None
    if anchor is None:
        span = locate_quote_span(body, surface)
    else:
        if (not isinstance(anchor, (list, tuple)) or len(anchor) != 2
                or any(type(n) is not int for n in anchor)
                or not 0 <= anchor[0] < anchor[1] <= len(body)):
            return None
        text = body[anchor[0]:anchor[1]]
        span = anchor if locate_quote_span(text, surface) == (0, len(text)) else None
    if span is None:
        return None
    start, end = span
    marks = _scope_puncts(body).clauses
    before = bisect.bisect_left(marks, start)
    left = marks[before - 1] + 1 if before else 0
    left = max((m.end() for m in _SCOPE_BREAK.finditer(body, left, start)), default=left)
    right = _SCOPE_BREAK.search(body, end)
    return left, right.start() if right else len(body)


def source_resolution(body, start, end, *, target_end=None):
    """Read explicit target-bound symptom resolution independently of negation and time."""
    if (not isinstance(body, str) or any(type(v) is not int for v in (start, end, target_end))
            or not 0 <= start < target_end <= end <= len(body)):
        return None
    tail = body[target_end:end]
    if (re.search(REPORTED_ABSENCE, tail)
            or re.match(r"[、,]?\s*" + REPORTED_ABSENCE, body[end:])):
        return None
    if re.search(r"[?？]|かどうか|(?:か|でしょうか)[。\s]*$|予定|計画|見込み|なら|場合|たら|とき|れば|"
                 r"かもしれ|疑い|不明|未確認|ではない|じゃない|ない(?:こと|わけ|訳)はない", tail):
        return None
    lead = r"^(?:は|が|も|を)?(?:現在|今は|本日|今日|まだ|既に|すでに)?\s*"
    not_resolved = (r"(?:(?:消失|消退|解消)(?:して(?:いない|いません|おらず|いなかった)|し(?:ない|ません)|"
                    r"(?:を|は|が|も)?認め(?:ず|ない|ません))|治ま(?:って(?:いない|いません|おらず)|らない|りません))")
    if re.search(lead + not_resolved, tail):
        return False
    resolved = (r"(?:(?:消失|消退|解消)(?:しました|した|しています|している|済み|を認めました|を認めた)|"
                r"治ま(?:りました|った|っています|っている))(?=$|[。．！!、,\s])")
    return True if re.search(lead + resolved, tail) else None


MEDICATION_SCHEDULE = (r"分[1-4]|[0-9]+日[0-9]+(?:回|錠|枚|包|個|本)|[0-9]+回|(?:朝|昼|夕|毎)?食(?:前|後|間)|毎(?:食|朝|晩|夕|日)|[朝昼夕晩夜]|眠前|就寝前?|寝る前|起床時?"
                       r"|隔日|連日|週[0-9]回?|[0-9]+日分|頓用|頓服|屯用|定期|臨時")
_CURRENT_MED_USE = r"(?:服用|内服|使用|投与)(?:しています|している|中(?:です)?)"
_MEDICATION_TIMES = r"朝・?昼(?:・?[夕晩夜])?|[朝昼]・?[夕晩夜]"
_USE_SCHEDULE = rf"(?:(?:{_MEDICATION_TIMES}|{MEDICATION_SCHEDULE})(?:に|の)?)?"
_USE_REPORT = rf"(?:{_CURRENT_MED_USE}|(?:服用|内服|使用|投与)を?継続して(?:います|いる)|(?:飲んで|飲めて|使って)(?:います|いる))"
_ONGOING_USE = rf"[ \t　]*{_USE_SCHEDULE}[ \t　]*{_USE_REPORT}[ \t　]*(?=[。．！!;；\n]|$)"
_AXIS13_CONTINUED = re.compile(
    rf"(?:を|は|も)?(?:開始|再開|導入)し(?:て)?[、,，]?[ \t　]*(?:現在|今|今日|本日)も{_ONGOING_USE}")
_PAST_DENIAL_NOW_TAKEN = re.compile(
    rf"(?:でした|と思っていました)(?:が|けれども?)[、,，]?[ \t　]*(?:本日|今日|今朝|現在)(?:から|より|は|も)?{_ONGOING_USE}")
_MEDICATION_STOCK = re.compile(
    r"(?:の|は|が|を|も)?(?:(?:残薬|残数|残量|残り|在庫|ストック)(?:は|が|も|を|[:：])?"
    r"(?:\d+(?:錠|包|枚|個|本|カプセル|日分))?(?:です|あり|あります|残っています|確認しました)?"
    r"|手元にあります|残っています|持参しました)")


def medication_stock_only(clause):
    """A complete inventory clause does not say whether the medicine was taken."""
    return _MEDICATION_STOCK.fullmatch("".join(clause.split())) is not None


def _reported_medication_use(tail):
    """A timing or dose may intervene, but no other medicine or person may supply the predicate."""
    from extract_schema import RX_DOSE_ONE

    # A list of dosing times belongs to this predicate, not to a new medicine.
    return re.fullmatch(
        rf"(?:の残薬を|を|は|も|の)?(?:(?:本日|今日|現在|今朝|今)(?:も|は)?)?{_USE_SCHEDULE}"
        rf"(?:{RX_DOSE_ONE}(?:ずつ|を)?{_USE_SCHEDULE})?{_USE_REPORT}",
        "".join(tail.split())) is not None


def medication_continues_after_start(body, end):
    """Match ongoing use bound to a start, without an intervening drug or subject."""
    return _AXIS13_CONTINUED.match(body, end) is not None


def current_medication_continuation(tail):
    """Recognize a complete affirmative current-use continuation after a medication action."""
    return re.fullmatch(rf"し(?:て)?{_CURRENT_MED_USE}[。．\s]*", tail) is not None


def source_polarity(body, start, end, *, target_end=None, medication=False, listed=False):
    """Return direct target-bound negation, affirmation or unknown without defaulting omitted polarity."""
    if (not isinstance(body, str) or type(target_end) is not int
            or not 0 <= start < target_end <= end <= len(body)):
        return None
    tail = body[target_end:end]
    sentence_end = re.search(r"[。！？!?;；\n]", tail)
    if sentence_end is not None:
        end = target_end + sentence_end.start()
        tail = body[target_end:end]
    first_clause = re.split(r"[、,]", tail, maxsplit=1)[0]
    if (_QUESTION.search(first_clause)
            or "," not in tail and "、" not in tail and end < len(body) and body[end] in "？?"):
        return None
    if re.search(r"ではない|じゃない|ない(?:こと|わけ|訳)はない|かもしれ|不明|疑い", tail):
        return None
    lead = r"^(?:は|が|も|を)?(?:現在|今は|特に|全く)?"
    negative = r"(?:なし|無し|ない|なく|ありません|認めず|認めません|認められない|見られない|みられません|して(?:いない|いません)|されて(?:いない|いません)|しない|しません|せず)"
    positive = r"(?:あり|有り|ある|出現|持続|続いて|認める|しています|している|しました|した(?!い|ら|場合|とき|予定|つもり)|済み)"
    if listed and not medication:
        # The validator also checks direct statements about a list or the report of a symptom.
        # Keep the older reading for previously stored results and other callers.
        lead = (r"^(?:(?:や|・|と|及び|および)[一-龥々ァ-ヶー]{1,10})*+(?:の(?:訴え|自覚|症状|所見|出現|徴候|兆候))?"
                r"(?:は|が|も|を)?(?:現在|今は|特に|全く)?")
        negative = rf"(?:{negative}|[見み]られず|[見み]られません)"
        positive = (rf"(?:{positive}|認め(?:ます|ました|ています|られ(?:る|ます|ました))"
                    r"|[見み]られ(?:る|ます|ました|ています)|出て(?:いる|います|おり))")
    if medication:
        from extract_schema import RX_DOSE, RX_PARTICLE
        lead = "^" + RX_PARTICLE + RX_DOSE + RX_PARTICLE + r"(?:で)?"
        negative = r"(?:(?:服用|内服|使用|投与)(?:は|を|も)?(?:して(?:いない|いません)|せず|しない|しません)|飲(?:んで(?:いない|いません)|まず|まない|みません)|使(?:わず|わない|って(?:いない|いません)))"
        positive = r"(?:服用|内服|使用|投与)(?:中|しています|している|した|しました)"
    value = True if re.search(lead + negative, tail) else False if re.search(lead + positive, tail) else None
    if value is None:
        return None
    # Only repeat statements about the same named clinical target can conflict.
    target = re.search(rf"(?:{_CLINICAL_OWNER})$", body[start:target_end], re.I)
    if target is not None:
        original_owner = _source_scope_axes(body, start + target.start(), target_end)[0]
        for index, occurrence in enumerate(re.finditer(re.escape(target.group()), tail, re.I)):
            if index >= 64:
                return None
            other_start = target_end + occurrence.start()
            other_end = target_end + occurrence.end()
            other_owner = _source_scope_axes(body, other_start, other_end)[0]
            if (original_owner in ("patient", "family", "other") and other_owner in ("patient", "family", "other")
                    and original_owner != other_owner):
                continue
            later = tail[occurrence.end():]
            other = True if re.search(lead + negative, later) else False if re.search(lead + positive, later) else None
            if other is not None and other != value:
                return None
    return value


@functools.lru_cache(maxsize=1)
def _medication_stop_rules():
    """Compile the closed forms of a stop bound to one drug (\ue001 = that drug, \ue000 = another).

    Anything outside these forms is no stop: denials, plans, wishes, criteria and a
    stop of something else never match, so no word list has to exclude them.
    """
    from extract_schema import RX_DOSE

    form = (r"(?:(?:OD)?錠|散|細粒|顆粒|カプセル|シロップ|(?:点眼|点鼻)?液|点眼|軟膏|クリーム|ローション|テープ|パップ|"
            r"注射?|坐[剤薬]|吸入)?" + RX_DOSE + r"(?:[（(][^（）()。\n]{1,20}[）)])?")
    listed = rf"(?:(?:と|や|・|、|，|,|及び|および)[\ue000\ue001]{form})*"
    day = (r"(?:(?:本日|今日|昨日|昨夜|昨晩|今朝|一昨日|先日|先週|先月|今週|今月|"
           r"(?:\d{4}[-/年])?\d{1,2}[/月]\d{1,2}日?(?:[（(][月火水木金土日][）)])?)"
           r"(?:から|より|まで|付(?:け)?で|をもって|で|に)?(?:は|も)?|(?:現在|今)は?|(?:既|すで)に|いったん|一旦|一時(?:的に)?|完全に|急遽)")
    # A free causal phrase after the name can describe why a different
    # activity stopped. Only allow it after an explicit drug particle.
    instruction = r"(?:(?:主治医|担当医|医師|先生)(?:から)?の)?(?:指示|判断)(?:で|により)"
    reason = (r"(?:[^。、，,はをの\n\ue000\ue001]{1,12}(?:の?ため|ので|により|につき)|副作用で"
              r"|(?:漸減|減量)(?:のうえ|の上|し(?:て)?))")
    when = rf"(?:(?:{day}|{instruction})[、，,]?){{0,4}}"
    link = (rf"{form}{listed}(?:の?(?:服用|内服|使用|投与|処方))?"
            rf"(?:(?:を|は|も|が|→|[:：]|について(?:は)?)[、，,]?(?:{reason})?|[、，,]?){when}")
    noun = r"(?:中止|停止|終了|中断|休薬|保留|ストップ)"
    past = r"(?:(?:いた|致)?し|され|(?:に|と)(?:し|な[りっ]|され))(?:まし)?た"
    state = r"(?:(?:いた|致)?し|され|(?:に|と)(?:し|なっ))て(?:いま?す|いる|おります|おり|ます|る)"
    order = (r"(?:(?:する|とする)よう(?:に)?(?:との)?|の)?指示(?:が)?"
             r"(?:ありました|あった|あり|出(?:まし)?た|出ています|です|を受け(?:まし)?た)")
    # Finish reported speech, including its predicate. In particular, そう
    # and との報告 on their own do not say whether the report was affirmed.
    told = (r"(?:そう(?:です|だ)|とのこと(?:です|でした)?|と(?:の)?(?:連絡|報告|お?話)(?:が?ありました|が?あった|です|を受けました)"
            r"|と(?:聞き|伺い)ました)")
    end = rf"(?:(?:{told})?(?=$|[。．！!;；\n](?!(?:という|との)))|(?=が[、，,]))"
    consequence = r"(?=(?:(?:ため|ので|[、，,])[、，,]?(?:様子|経過|残薬)|が(?:明日|来週|再開)))"
    done = rf"(?:{noun}{past}|(?:や|止|辞)めました|(?:や|止|辞)めた|(?:今回の?)?処方から(?:外れ|外され|削除され)(?:まし)?た|処方削除(?:し|され|となり)(?:まし)?た)"
    stands = (rf"(?:{noun}(?:{state}|{order}|中(?:です|だ)?|済み?(?:です)?|薬?(?:です|だ))?|(?:や|止|辞)めてい(?:ます|る)"
              r"|(?:今回の?)?処方から(?:外れて|外されて|削除されて)い(?:ます|る)|処方削除(?:です|となっています)?)")
    joined = (rf"{noun}し(?:て)?[、，,](?=(?:[^。！？!?\n]*(?:た|ます|せん|中|です|いる)(?:$|[。！!\n])"
              rf"|{when}再開(?:は|しますか)))")
    using = rf"(?:(?:服用|内服|使用|投与|継続|再開)(?:を)?){{1,2}}(?:{past}|{state}|中(?:です)?|です){end}"
    use = (rf"(?:が|けど|けれども?|ものの)?[、，,。]*"
           rf"(?:(?:翌日|その後|[一-龯]{{1,4}}後)(?:から|より|に)?(?:は|も)?[、，,]?)?{when}"
           rf"(?:\ue001{form}(?:を|は|も)?)?{using}")
    # A list heading must cover the entire list, not the start of a subject line.
    after = rf"(?={form}{listed}(?:$|[。．\n]))"
    record = r"(?:記載|投稿|報告|記録|連絡|内容)"
    wrong = (rf"(?:(?:は|が|も)(?:誤り|誤記|間違い)(?:でした|です|だった)?|を(?:訂正|撤回|取り?消し?)(?:し|いたし|致し)(?:ます|ました|た)"
             rf"|(?:は|が)(?:訂正|撤回|取り?消)(?:し)?されました"
             rf"|(?:は|が)(?:(?:別|他)の(?:患者|利用者)|別患者|他患者|別人)(?:さん|様)?(?:の(?:話|こと|もの|{record}|分))?(?:でした|です)){end}")
    return {key: re.compile(rule) for key, rule in {
        "done": rf"\ue001{link}{done}(?:{end}|{consequence})",
        "stands": rf"\ue001{link}{stands}(?:{end}|(?=[、，,]再開は未定))",
        "joined": rf"\ue001{link}{joined}",
        # 先週中止した合成薬K, 休薬中の合成薬K
        "before": rf"(?:^|(?<=[。；\n、])|{day}){noun}(?:{past}|中の|済みの)(?=\ue001)",
        # 中止薬：合成薬K, 【中止】合成薬K
        "headed": rf"(?:^|(?<=[\n。・■●◆※]))(?:{noun}薬?[:：]|[【［\[]{noun}薬?[】］\]])"
                  rf"(?:\ue000{form}(?:と|や|・|、|，|,|及び|および))*\ue001{after}",
        "use": use, "restart": rf"\ue001{link}再開(?:{past}|{state}|し(?:て)?{using}){end}",
        "undated": r"以前|過去|既往|昨年|一昨年",
        # 合成薬Kの記載は誤りでした; 合成薬Kの中止を撤回しました
        "misreported": rf"\ue001{form}の(?:(?P<of>服用|内服|使用|投与|継続|{noun})の)?{record}{wrong}",
        "withdrawn": rf"\ue001{form}の{noun}{wrong}",
    }.items()}


class MedicationEvidence(NamedTuple):
    """A literal action and any correction, without inferring the patient's state."""

    stopped: bool = False
    restarted: bool = False
    corrected: frozenset = frozenset()


def source_medication_evidence(text, name, *, others=(), period=None):
    """Bind one drug to the completed actions and corrections in its own quote."""
    if not name or not text or period in ("unknown", "planned", "conditional"):
        return MedicationEvidence()
    rules = _medication_stop_rules()
    # One mark per whole drug name. Marks supplied by the source are not names.
    text = re.sub(r"[\ue000\ue001]|「[^」\n]*」?|『[^』\n]*』?", "\ufffd", text)
    if others:
        written = "|".join(re.escape(value) for value in sorted({name, *others}, key=len, reverse=True) if value)
        text = re.sub(written, lambda m: "\ue001" if m.group() == name else "\ue000", text)
    else:
        text = text.replace(name, "\ue001")
    text = re.sub(r"[ \t　]+", "", text)
    corrected = set()
    for match in rules["misreported"].finditer(text):
        kind = match["of"]
        corrected |= {"use", "stop"} if kind is None else (
            {"use"} if kind in ("服用", "内服", "使用", "投与", "継続") else {"stop"})
    if rules["withdrawn"].search(text):
        corrected.add("stop")
    for key in ("done", "joined", "stands", "before", "headed"):
        # Carry the period within each sentence, without rescanning the
        # complete prefix on every repeated mention.
        checked, undated = 0, False
        for match in rules[key].finditer(text):
            boundary = max(text.rfind(mark, checked, match.start()) for mark in "。！？!?\n")
            if boundary >= 0:
                checked, undated = boundary + 1, False
            undated = undated or rules["undated"].search(text, checked, match.end()) is not None
            checked = match.end()
            if undated or rules["use"].match(text, match.end()):
                continue
            return MedicationEvidence(stopped=True, corrected=frozenset(corrected))
    restart = bool(rules["restart"].search(text) and not rules["undated"].search(text))
    return MedicationEvidence(restarted=restart, corrected=frozenset(corrected))


def source_medication_doubts(text, name, *, others=(), period=None):
    """Return the kinds of older reports questioned by one literal statement."""
    evidence = source_medication_evidence(text, name, others=others, period=period)
    return evidence.corrected.union({"use"}) if evidence.stopped else evidence.corrected


def _measurement_owners(body, left, right):
    """Find explicit owners, including dates that interrupt the ordinary owner-to-label pattern."""
    for spans in _owner_spans(body):
        for pos, tail in spans:
            if left <= pos < right:
                yield pos, tail
    for _, pos, tail in _scope_puncts(body).dated_owners:
        if left <= pos < right:
            yield pos, tail


def vital_evidence_span(body, start, end, *, patient_name=None):
    """Keep sentence context but never quote an adjacent owner's measurement."""
    boundaries = _scope_puncts(body)
    stops = boundaries.sentences
    left = _sentence_start(body, start, stops)
    after = bisect.bisect_left(stops, end)
    right = stops[after] + 1 if after < len(stops) else len(body)
    # A repeated patient label still shares the date at the head of
    # the sentence. A new dated measurement starts its own record.
    dated = {pos for _, pos, _ in boundaries.dated_owners if left <= pos < right}
    owners = []
    previous_patient = False
    previous_end = left
    for pos, tail in sorted(set(_measurement_owners(body, left, right))):
        patient = person_scope(body[pos:tail], patient_name) == "patient"
        # A heading like 「2026/9/20測定で、本人の」 belongs to the
        # following owner, including when that owner is a relative.
        header = DATED_MEASUREMENT.search(body, previous_end, pos)
        if header and not body[header.end():pos].strip(" \t　、,，"):
            owners.append(header.start())
        elif not (previous_patient and patient) or pos in dated:
            owners.append(pos)
        previous_patient = patient
        previous_end = tail
    preceding = bisect.bisect_left(owners, start)
    if preceding > 1:
        left = owners[preceding - 1]
    following = bisect.bisect_left(owners, end)
    if following < len(owners):
        right = owners[following]
        while right > end and body[right - 1] in " \t　、,，":
            right -= 1
    return left, right


def patient_urgency_quotes(body, quotes, *, patient_name=None, default="patient"):
    """Keep only source-located patient quotes; another person's urgency remains in the original record."""
    kept, scopes = [], []
    if not quotes:
        return kept, scopes
    folded, patient_name = fold_width(body), fold_width(patient_name)
    for quote in quotes:
        span = locate_quote_span(body, quote) if isinstance(quote, str) and quote.strip() else None
        if span is None:
            scopes.append("unknown")
            continue
        cuts = sorted({span[0], span[1], *[m.end() for m in _SCOPE_BREAK.finditer(folded, *span)],
                       *[pos for pos, _ in _measurement_owners(folded, *span)]})
        pieces = []
        for left, right in zip(cuts, cuts[1:]):
            if not folded[left:right].strip():
                continue
            # The quote may start inside a name or date. Resolve the owner
            # at the reading in the full source, keeping the original quote.
            reading = URGENCY_READING.search(folded, left, right)
            start, end = reading.span() if reading else (left, right)
            scope = patient_source_scope(folded, start, end,
                                         patient_name=patient_name, default=default,
                                         measurement=bool(reading), dated_vital=bool(reading))
            pieces.append((left, right, scope))
        if pieces and all(scope == "patient" for _, _, scope in pieces):
            text = body[span[0]:span[1]]
            scopes.append("patient")
            if text not in kept:
                kept.append(text)
            continue
        for left, right, scope in pieces:
            text = body[left:right].strip()
            if not text or (len(cuts) > 2 and not _REASON_CUE.search(folded, left, right)):
                continue
            scopes.append(scope)
            if scope == "patient" and text not in kept:
                kept.append(text)
    return kept, scopes
