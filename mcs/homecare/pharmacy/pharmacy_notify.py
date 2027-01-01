"""The pharmacy module's lightweight declaration of notification displays (#2001).

Every value reproduces the historical pharmacy-shaped notification surfaces exactly:
the unassigned-patient office default is every active pharmacist, the clinical bucket
displays as 💊 薬局, and own-office request lines read 薬剤師宛. Pure data: importing
this module never imports the occupation's API, routes, screens or ledger code.
"""
from notify_profession_contract import NotifyProfession

NOTIFY_PROFESSION = NotifyProfession(
    "pharmacy",
    office_default_qualification="pharmacy.pharmacist",
    clinical_icon="💊",
    clinical_label="薬局",
    clinical_full="薬局に関係する内容",
    request_addressee="薬剤師",
)
