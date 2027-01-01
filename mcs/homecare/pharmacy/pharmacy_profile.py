"""The pharmacy module's patient-profile rows and cross-field checks."""

from homecare_profile_fields import profile_choice as choice, profile_field as field, profile_many as many

_YES_NO = {"yes": "有", "no": "無"}
_UNKNOWN = {"unknown": "不明"}
_OTHER = {"other": "その他"}

ROWS = ({
    "page": "medication",
    "group": "prescription_remaining",
    "group_title": "処方・残薬",
    "before_group": "procedures",
    "rows": (
        (choice("discharge_rx", "退院時処方", {**_YES_NO, **_UNKNOWN}),
         field("rx_start", "処方開始日", "date"), field("rx_end", "処方終了日", "date"),
         field("rx_difference", "残薬との差異", limit=300)),
        (choice("rx_status", "処方箋の状況", {"received": "受領済", "issued": "発行済・未着", "expected": "発行予定", **_UNKNOWN}),
         field("rx_date", "発行予定日", "date"), field("rx_time", "発行予定時刻", "time")),
        (field("remaining_date", "残薬の最終日", "date"),
         choice("remaining_until", "残薬", {"morning": "朝まで", "noon": "昼まで", "evening": "夕まで",
                                            "bedtime": "眠前まで", "none": "なし", **_UNKNOWN, "varies": "薬ごとに異なる"}),
         field("remaining_note", "薬ごとの残量・補足", limit=200)),
        (field("needed_date", "薬の必要日", "date"), field("needed_time", "薬の必要時刻", "time"),
         field("shortage", "不足する薬", limit=200)),
        (many("preparations", "特別な準備", {"narcotics": "麻薬", "sterile": "注射・無菌調剤", "supplies": "医療材料",
                                             "none": "なし", **_UNKNOWN, **_OTHER}, exclusive=("none", "unknown")),
         field("preparation_other", "その他の準備", limit=200)),
    ),
},)

CHECKS = (
    {"kind": "date_order", "first": "rx_start", "second": "rx_end", "bad": ("rx_end",)},
    {"kind": "choice_forbids", "choice": "remaining_until", "values": ("none", "unknown"),
     "forbidden": ("remaining_date",), "bad": ("remaining_until", "remaining_date")},
    {"kind": "choice_forbids", "choice": "discharge_rx", "values": ("no",),
     "forbidden": ("rx_start", "rx_end"), "bad": ("discharge_rx",)},
)

FIELDS = {spec["key"]: spec for rowset in ROWS for row in rowset["rows"] for spec in row}
