"""訪問記録の欄の名前・文字数の上限・選択肢・見出し。保存する側と下書きを作る側の両方が読む。"""

# Text fields are also the candidates for memo placement and free-text search.
CONTACT_FIELDS = ("contact_physician", "contact_team")
RECORD_CHOICES = {
    "adverse_event": {"": "未記入", "yes": "あり", "no": "なし", "unknown": "確かめられなかった"},
    "leftover_adjustment": {"": "未記入", "needed": "要る", "not_needed": "要らない"},
}
TEXT_LIMITS = {"adherence": 1000, "storage": 500, "leftover": 500, "concurrent": 500, "condition_change": 1000,
               "interactions": 500, "support": 500, "guidance": 1000, "consultation": 500, "points": 1000,
               "patient_specific": 1000, **dict.fromkeys(CONTACT_FIELDS, 1000)}
RECORD_FIELDS = (*TEXT_LIMITS, *RECORD_CHOICES)
LABELS = {"adherence": "服用の状況", "storage": "保管の状況", "leftover": "残薬の状況", "concurrent": "併用薬・併診",
          "condition_change": "体調の変化", "interactions": "重複・相互作用の確認", "support": "服薬支援の措置",
          "guidance": "指導の内容", "consultation": "相談の事項", "points": "今後の留意点",
          "patient_specific": "患者個別の確認結果", "contact_physician": "医師への連絡・提案",
          "contact_team": "ケアマネジャー・他職種への連絡", "adverse_event": "薬物有害事象の有無",
          "leftover_adjustment": "残薬の調整の要否"}
