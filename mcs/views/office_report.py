"""Build dated, comparable office statistics from borrowed read-only connections."""
from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import mean, median
from urllib.parse import parse_qs
import re
import sqlite3

import inference_baseline
from site_time import JST
from snapshot_access import table_exists

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# A row value the report could not read. It leaves as null like a figure with nothing to measure
# (no denominator), and the row is named in ``unavailable`` so the two are never shown alike.
UNREAD = object()


def _read(value):
    """A source that reports an unread total as None (the usage tally) marks the row unread."""
    return UNREAD if value is None else value


def day_at(ts):
    return datetime.fromtimestamp(ts, JST).date()


def midnight(day):
    return datetime.combine(day, time.min, JST).timestamp()


def ratio(n, total):
    return round(n * 100 / total, 1) if total else None


def average(values):
    return round(mean(values), 2) if values else None


def middle(values):
    return round(median(values), 2) if values else None


def options(query):
    args = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=6)
    if set(args) - {"start", "end", "filter", "value", "compare"} or any(len(v) != 1 for v in args.values()):
        raise ValueError("bad_request")
    start_text, end_text = (args.get(k, [""])[0] for k in ("start", "end"))
    if not _DAY.fullmatch(start_text) or not _DAY.fullmatch(end_text):
        raise ValueError("bad_period")
    start, end = date.fromisoformat(start_text), date.fromisoformat(end_text)
    if not 2001 <= start.year <= end.year <= 2098 or not 0 <= (end-start).days <= 365:
        raise ValueError("bad_period")
    mode = args.get("compare", ["previous"])[0]
    if mode == "previous":
        size = end - start + timedelta(days=1)
        earlier = start-size, end-size
    elif mode in ("year", "month", "week"):
        def shift(d):
            if mode == "week":
                return d-timedelta(days=7)
            from calendar import monthrange
            y, m = divmod(d.year*12 + d.month - 1 - (12 if mode == "year" else 1), 12)
            last = monthrange(y, m+1)[1]
            return date(y, m+1, last if d == end and d.day == monthrange(d.year, d.month)[1] and start.day == 1
                        else min(last, d.day))
        earlier = shift(start), shift(end)
    else:
        raise ValueError("bad_compare")
    kind, value = args.get("filter", [""])[0], args.get("value", [""])[0]
    if kind not in ("", "staff", "patient", "facility", "profession", "organization") or bool(kind) != bool(value):
        raise ValueError("bad_filter")
    if kind in ("staff", "patient", "facility"):
        if not value.isascii() or not value.isdigit() or not 0 < int(value) < 2**63:
            raise ValueError("bad_value")
        return (start, end), earlier, kind, int(value)
    if kind in ("profession", "organization"):
        if len(value) > 200 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
            raise ValueError("bad_value")
        parts = [part.strip() for part in value.replace("、", ",").split(",") if part.strip()]
        if not parts or len(parts) > 20:
            raise ValueError("bad_value")
        # The verified string is kept as sent: a name carrying the separator (Clinic, Inc.) must
        # reach the filter intact, or it can never match its own choice exactly.
        return (start, end), earlier, kind, value.strip()
    return (start, end), earlier, kind, 0


class Report:
    """Only fixed labels, aggregate values and calendar dates may leave the report."""
    def __init__(self, period, kind, value):
        self.start, self.end = period
        self.lo, self.hi = midnight(self.start), midnight(self.end + timedelta(days=1))
        self.kind, self.value = kind, value
        self.sections = {}
        self.tables = {}
        self.missing = []
        self.series = {}
        self.series_coverage = {}
        self.unavailable = {}

    def add(self, title, *rows):
        unread = [row[0] for row in rows if row[1] is UNREAD]
        if unread:
            self.unavailable[title] = unread
            rows = tuple((row[0], None, *row[2:]) if row[1] is UNREAD else row for row in rows)
        self.sections[title] = rows

    def add_table(self, key, rows):
        self.tables[key] = rows

    def trend(self, key, days, covered_through=None):
        self.series[key] = dict(Counter(str(d) for d in days))
        if covered_through is not None:
            self.series_coverage[key] = str(covered_through)

    def collect(self, title, fn, *args):
        try:
            fn(self, *args)
        except (sqlite3.Error, ValueError, TypeError, OverflowError, OSError, KeyError, IndexError):
            self.missing.append(title)

    def export(self):
        return {"start": str(self.start), "end": str(self.end), "sections": self.sections,
                "tables": self.tables, "series": self.series, "missing": self.missing,
                "series_coverage": self.series_coverage, "unavailable": self.unavailable}


def _coverage_boundary(db):
    """The date through which the ledger's history is verified contiguous for every room that has
    any verified coverage, as the worst of their watermarks. Rooms with no verified coverage yet
    do not drag it: a single never-backfilled room would otherwise mark every month forever.
    None means no room has verified coverage at all, so nothing is claimed."""
    marks = [row[0] for row in db.execute(
        "SELECT coverage_ts FROM patients WHERE is_archived=0 AND COALESCE(fetch_state,'')!='forbidden'"
        " AND COALESCE(coverage_ts,0)>0")]
    return day_at(min(marks)) if marks else None


def chat(r, db, stamp, links, choices):
    import self_identity
    from message_observations import decode_metadata
    from message_metadata import mentions_self, mentions_own_station
    from stamp_contract import normalize_reactions
    from bisect import bisect_right
    from collections import defaultdict
    from pathlib import PurePath

    if r.lo > stamp:
        r.missing.append("公開時点より後の投稿")
        return
    until = min(stamp+1,r.hi)
    own = self_identity.own_sender_ids(db)
    identity = self_identity.self_sender_id(db)
    stations = self_identity.own_station_ids(db)
    where,params = "",[r.lo,until]
    if r.kind=="patient":
        rooms = [p for p,patient in links.items() if patient==r.value]
        if not rooms:
            r.missing.append("個別の患者部屋との連携")
            return
        where = " AND m.project_id IN ("+",".join("?" for _ in rooms)+")"
        params.extend(rooms)
    elif r.kind in ("profession", "organization"):
        raw = str(r.value)
        available = choices.get(r.kind, [])
        # A value identical to one verified choice is that single name, even when the name
        # itself carries the separator (Clinic, Inc.); only anything else is read as a list.
        if raw.strip() in available:
            targets = [raw.strip()]
        else:
            targets = [part.strip() for part in raw.replace("、", ",").split(",") if part.strip()]
        if (len(targets) == 1 and targets[0].isascii() and targets[0].isdigit()
                and targets[0] not in available):
            idx = int(targets[0])
            if 1 <= idx <= len(available):
                targets = [available[idx - 1]]
        column = "m.profession" if r.kind == "profession" else "m.organization"
        clauses = []
        for target in targets:
            # instr, not LIKE: "_" and "%" in a name are literal characters, never wildcards.
            clauses.append(f"({column}=? OR instr(',' || replace(replace(replace(coalesce({column},''), '、', ','), ' ', ''), '　', '') || ',', ?) > 0)")
            params.extend([target, "," + target.replace(" ", "").replace("　", "") + ","])
        where = " AND (" + " OR ".join(clauses) + ")"
    has_metadata = table_exists(db, "message_metadata")
    meta_cols = "d.content,d.checked_at,d.last_error" if has_metadata else "NULL,NULL,NULL"
    meta_join = " LEFT JOIN message_metadata d ON d.message_id=m.message_id AND d.source='capture'" if has_metadata else ""
    rows = db.execute("""SELECT m.message_id,m.project_id,m.sender_id,m.parent_id,m.posted_at_ts,
      m.profession,m.organization,""" + meta_cols + " FROM messages m" + meta_join + """
      WHERE m.posted_at_ts>=? AND m.posted_at_ts<? AND coalesce(m.body_state,'')!='deleted'""" + where, params)
    replies = defaultdict(list)
    for pid,root,sender,at in db.execute("""SELECT project_id,parent_id,sender_id,posted_at_ts FROM messages
        WHERE parent_id IS NOT NULL AND posted_at_ts>=? AND posted_at_ts<? AND coalesce(body_state,'')!='deleted'
        ORDER BY posted_at_ts""",(r.lo,until)):
        if sender:
            replies[pid,root,sender in own].append(at)
    counts = Counter()
    posts,waits,pending,received_days = [],[],[],[]
    people,threads,roles,orgs,ids = set(),set(),set(),set(),set()
    for mid,pid,sender,parent,ts,role,org,content,checked,error in rows:
        ids.add(mid)
        posts.append(day_at(ts))
        threads.add((pid,parent or mid))
        if role:
            roles.add(role)
        if org:
            orgs.add(org)
        if pid in links:
            people.add(links[pid])
        counts["linked"]+=pid in links
        counts["reply"]+=bool(parent)
        counts["outside"]+=not 9<=datetime.fromtimestamp(ts,JST).hour<18
        meta = decode_metadata((content,checked,error) if checked is not None else None)
        self_hit = mentions_self(meta,identity)
        station_hit = mentions_own_station(meta,stations)
        hit = self_hit is True or station_hit is True
        counts["mention"]+=hit
        # 三値の論理和: どちらかが真なら確定。そうでなければ両方評価できたときだけ確定で、
        # 片方の None は「メンションしていない」と区別する(未取得・失敗・主体不明の評価不能)
        determined = hit or (self_hit is not None and station_hit is not None)
        if not determined and isinstance(meta["mentions"], list) \
                and not any(isinstance(m, dict) and m.get("type") in ("user", "station") for m in meta["mentions"]):
            # user/station型のメンションが無いと観測できた投稿は、本人・自局のIDが不明でも
            # 宛てではないと確定できる(空のメンション一覧が典型)
            determined = True
        counts["mention_known"]+=determined
        counts["mention_unknown"]+=not determined
        observed = not meta["last_error"] and meta["reactions_status"]=="observed" and meta["reactions_observed_at"]<=stamp
        try:
            reactions = normalize_reactions(meta["reactions"]) if observed else []
        except ValueError:
            observed=False
            reactions=[]
        counts["observed"]+=observed
        # 自分のリアクション(self_reacted)は投稿の作者・本人特定と独立に観測できるため先に数える
        sent = sum(x["self_reacted"] for x in reactions)
        counts["sent"]+=sent
        if not own or not sender:
            continue
        mine = sender in own
        counts["out" if mine else "in"]+=1
        times = replies[pid,parent or mid,not mine]
        idx = bisect_right(times,ts)
        replied = idx<len(times)
        if sender==identity:
            counts["received"]+=sum(x["count"] for x in reactions)-sent
            counts["own_observed"]+=observed
            counts["got"]+=any(x["count"]>x["self_reacted"] for x in reactions)
        if mine:
            counts["answered"]+=replied
            continue
        received_days.append(day_at(ts))
        if replied:
            waits.append((times[idx]-ts)/60)
            counts["day"]+=day_at(times[idx])==day_at(ts)
            counts["next"]+=day_at(times[idx])==day_at(ts)+timedelta(days=1)
        else:
            pending.append((until-ts)/3600)
        if observed and identity is not None:
            counts[bool(sent),replied]+=1
    coverage = _coverage_boundary(db)
    r.trend("投稿",posts,covered_through=coverage)
    r.add("投稿・削除済みを除く",("投稿",len(posts)),("親投稿",len(posts)-counts["reply"]),("返信",counts["reply"]),
          ("スレッドあたり投稿",round(len(posts)/len(threads),2) if threads else None,"件"),("職種",len(roles),"種類"),("組織",len(orgs),"種類"),
          ("9時〜18時以外",counts["outside"]),("本人・自局宛の記録",counts["mention"] if counts["mention_known"] else UNREAD),
          ("本人・自局宛を判定できない記録",counts["mention_unknown"]),
          ("現在の個別連携患者あたり投稿",round(counts["linked"]/len(people),2) if people else None,"件"))
    if own:
        r.trend("他者の投稿",received_days,covered_through=coverage)
        r.add("期間内の同一スレッド・自局の初回返信",("自局投稿",counts["out"]),("他者投稿",counts["in"]),
             ("自局投稿後の他者返信率",ratio(counts["answered"],counts["out"]),"%"),
             ("平均",average(waits),"分"),("中央値",middle(waits),"分"),("当日",counts["day"]),("翌日",counts["next"]),
             ("後続の自局返信が見つからない",len(pending)),("最長経過",round(max(pending),1) if pending else None,"時間"))
    else:
        r.missing.append("自局の識別")
    r.add("スタンプ・公開時点の観測",("観測率",ratio(counts["observed"],len(posts)),"%"),
          ("未観測・取得失敗",len(posts)-counts["observed"]))
    if identity is not None and own:
        n = sum(counts[a,b] for a in (True,False) for b in (True,False))
        # 観測できた母集団がなければ未取得の明示として UNREAD（観測済みで反応がないときだけ0）
        observed_any = counts["observed"] > 0
        r.add("本人のスタンプと自局返信",("送信",counts["sent"] if observed_any else UNREAD),
              ("受信",counts["received"] if counts["own_observed"] else UNREAD),
              ("受信した投稿の割合",ratio(counts["got"],counts["own_observed"]),"%"),
              ("他者投稿への送信率",ratio(counts[True,True]+counts[True,False],n),"%"),
              *((label,counts[a,b] if observed_any else UNREAD) for a,b,label in ((True,False,"スタンプのみ"),(False,True,"返信のみ"),
              (True,True,"両方"),(False,False,"いずれも記録なし"))))
    else:
        r.missing.append("本人のスタンプ")
    files = Counter(PurePath(name or "").suffix.lower() for mid,name in db.execute(
        """SELECT a.message_id,a.name FROM attachments a JOIN messages m USING(message_id)
        WHERE m.posted_at_ts>=? AND m.posted_at_ts<? AND a.state IS NOT 'withdrawn'""",(r.lo,until)) if mid in ids)
    r.add("添付",("合計",sum(files.values())),("PDF",files[".pdf"]),("画像",sum(files[k] for k in (".jpg",".jpeg",".png",".gif",".heic",".webp"))))
    r.collect("薬剤変更",meds,db,ids,links,until)


def meds(r,db,ids,links,until):
    import stats_medications
    actions=Counter()
    people=set()
    changed=set()
    from medication_queries import med_capability_evidence
    for pid,mid,med,ts in stats_medications._med_rows(db,{"project_id":None,"since":r.lo,"until":until}):
        # 能力の記述(「〜は出来ない」)は薬の変更ではない。既存の薬剤統計と同じ除外を適用する
        if mid in ids and med.get("action") in stats_medications.CHANGE_ACTIONS \
                and not med_capability_evidence(med.get("evidence")):
            actions[med["action"]]+=1
            changed.add(mid)
            if pid in links:
                people.add(links[pid])
    r.add("薬の変更候補",("変更言及のある投稿",len(changed)),("投稿に占める割合",ratio(len(changed),len(ids)),"%"),
          ("個別連携の患者",len(people),"人"),*((label,actions[key]) for key,label in
          (("start","開始"),("stop","中止"),("increase","増量"),("decrease","減量"),("change","変更"))))


def system(r,db,stamp):
    import inflow_stats
    cards = inflow_stats._card_confirmation(db,{"project_id":None},r.lo,min(r.hi,stamp+1))
    # rows のない返り値は通知表を読めなかった縮退で、測定した0件ではない
    unavailable = "rows" not in cards
    waits = [(x["ack_at"]-x["created_at"])/3600 for x in cards.get("rows",()) if x["ack_at"] is not None]
    total = UNREAD if unavailable else cards["cards"]
    r.add("通知・期間内の確認操作",("カード",total),("確認までの中央値",UNREAD if unavailable else middle(waits),"時間"),
          *((f"{n}時間以内",UNREAD if unavailable else ratio(sum(0<=w<=n for w in waits),cards["cards"]),"%") for n in (1,3,6,24)))
    kinds = Counter(dict(db.execute("SELECT kind,count(*) FROM artifacts WHERE created_at>=? AND created_at<? GROUP BY kind",(r.lo,r.hi))))
    # A comparison copy is dated by its own write but is not a new generation.
    for kind in inference_baseline.KINDS:
        kinds.pop(kind, None)
    states=Counter(state for state, in db.execute("""SELECT CASE WHEN json_valid(content) THEN json_extract(content,'$.state') END
        FROM artifacts WHERE kind='mcs_stamp_operation_v1' AND created_at>=? AND created_at<?""",(r.lo,r.hi)))
    from extraction_predicates import FACT_KINDS_SQL
    analyzed,feedback=db.execute(f"""SELECT count(DISTINCT CASE WHEN kind IN ({FACT_KINDS_SQL}) THEN message_id END),
        count(DISTINCT CASE WHEN kind='extract_feedback_v1' THEN message_id END)
        FROM artifacts WHERE created_at>=? AND created_at<?""",(r.lo,r.hi)).fetchone()
    r.add("解析記録・作成日基準",("抽出記録のある投稿",analyzed),("フィードバックのある投稿",feedback),
          ("要約",kinds["karte_summary"]+kinds["semantic_summary"]),
          ("依頼登録",db.execute("SELECT count(*) FROM requests WHERE created_at>=? AND created_at<?",(r.lo,r.hi)).fetchone()[0]),
          ("スタンプ操作・拒否",states["rejected"]),("スタンプ操作・結果不明",states["unknown"]),("全生成記録",sum(kinds.values())),("抽出のフィードバック",kinds["extract_feedback_v1"]),
          ("スタンプ操作",kinds["mcs_stamp_operation_v1"]))


def build(view,path,parsed):
    from contextlib import closing
    import homecare_store
    import office_report_homecare as hc
    import homecare_links
    import homecare_visits
    period,earlier,kind,value=parsed
    site_now=homecare_visits.site_now()
    today=site_now.date()
    reports=[Report(p,kind,value) for p in (period,earlier)]
    now=Report((today,today),kind,value)
    links={}
    favorites=[]
    favorite_actors={}
    if path is not None:
        try:
            with closing(homecare_store.connect_readonly(path)) as db:
                db.execute("BEGIN")
                import homecare_report_favorites
                favorites=homecare_report_favorites.sections(db)
                favorite_actors=homecare_report_favorites.section_actors(db)
                if kind not in ("profession","organization"):
                    current=homecare_links.current_rows(db, mcs_db=view.db)
                    links={x["project_id"]:x["patient_id"] for x in current if x["kind"]=="patient_room"}
                    linked={x["patient_id"] for x in current}
                    for r in reports:
                        if kind in ("","patient"):
                            r.collect("処方箋",hc.prescriptions,db)
                        try:
                            done=hc.visits(r,db,today=today)
                            r.collect("記録・報告書",hc.documents,db,done)
                        except (sqlite3.Error,ValueError,TypeError,KeyError):
                            r.missing.append("訪問")
                        if kind in ("","staff","facility"):
                            r.collect("職員別負荷",hc.staff_period_load,db)
                        if kind in ("","staff","patient"):
                            r.collect("事業所内連絡・タスク",hc.collaboration,db,today,site_now.strftime("%H:%M"))
                        if not kind:
                            r.collect("患者",hc.patients,db,today,linked)
                            r.collect("協力薬局",hc.cooperation,db)
                            r.collect("体制基準",hc.facility_standards,db)
                            for key in list(r.sections):
                                if key.endswith("・現在"):
                                    now.sections[key]=r.sections.pop(key)
                        else:
                            for key in list(r.sections):
                                if key.endswith("・現在"):
                                    r.sections.pop(key)
                    now.collect("記録・報告書の残り", hc.current_documents, db)
                    if kind in ("","staff"):
                        now.collect("予定・処方",hc.forecast,db,today)
        except (sqlite3.Error,OSError,ValueError):
            now.missing.append("訪問台帳")
    else:
        now.missing.append("訪問台帳")
    stamp=view.meta["generated_at"]
    choices={}
    if kind not in ("staff","facility"):
        db=view.db
        old=db.row_factory
        try:
            db.row_factory=sqlite3.Row
            prof_set = set()
            for x in db.execute("SELECT DISTINCT profession FROM messages WHERE profession IS NOT NULL AND profession!=''"):
                full = str(x[0]).strip()
                if full:
                    prof_set.add(full)
                for part in full.replace("、", ",").split(","):
                    cleaned = part.strip()
                    if cleaned:
                        prof_set.add(cleaned)
            choices["profession"] = sorted(prof_set)
            org_set = set()
            for x in db.execute("SELECT DISTINCT organization FROM messages WHERE organization IS NOT NULL AND organization!=''"):
                # The stored value itself stays a verified choice: a single organization whose name
                # carries the separator (Clinic, Inc.) would otherwise be impossible to aggregate.
                # The split tokens join it, so a multi-affiliation label still matches each part.
                full = str(x[0]).strip()
                if full:
                    org_set.add(full)
                for part in full.replace("、", ",").split(","):
                    cleaned = part.strip()
                    if cleaned:
                        org_set.add(cleaned)
            choices["organization"] = sorted(org_set)
            for r in reports:
                r.collect("投稿・反応",chat,db,stamp,links,choices)
                if not kind and r.lo<=stamp:
                    r.collect("通知・解析",system,db,stamp)
                    r.collect("処理・確認候補",analysis,db,stamp)
            if not kind:
                now.collect("MCS残件・費用",pipeline,db,stamp)
        finally:
            db.row_factory=old
    return {"selected":reports[0].export(),"previous":reports[1].export(),"current":now.export(),
            "choices":choices,"favorites":favorites,"favorite_actors":favorite_actors,"snapshot":view.meta}


def pipeline(r, db, stamp):
    import stats_contract
    from types import SimpleNamespace
    from cloud_usage_tally import usage_report
    due = []
    invalid = 0
    for day, in db.execute("SELECT due_date FROM requests WHERE status IN ('open','in_progress') AND due_date IS NOT NULL"):
        try:
            due.append(day_at(stats_contract.parse_timestamp(str(day))))
        except (ValueError,OverflowError,OSError):
            invalid+=1
    today=day_at(stamp)
    n,oldest=db.execute("SELECT count(*),min(created_at) FROM fetch_jobs WHERE state='pending'").fetchone()
    r.add("MCS公開日時点の残件",("翌日期限",due.count(today+timedelta(days=1))),
          ("翌日から7日以内の期限",sum(today<d<=today+timedelta(days=7) for d in due)),
          ("期限の形式不明",invalid),("取得待ち",n),("最古の取得待ち",round((stamp-oldest)/3600,1) if oldest and oldest<=stamp else None,"時間"))
    usage=usage_report(SimpleNamespace(db=db),now=stamp)
    cost=usage.get("monthly_cost_usd")
    posts=db.execute("SELECT count(*) FROM messages WHERE posted_at_ts BETWEEN ? AND ?",(midnight(today.replace(day=1)),stamp)).fetchone()[0]
    r.add("クラウド・公開月の記録",("当日の要求",_read(usage["daily_requests"])),("結果未確定",_read(usage["unresolved_requests"])),
          ("未確定の予約を含む金額",float(cost) if cost is not None else UNREAD,"USD"),
          ("全投稿あたり",UNREAD if cost is None else round(float(cost)/posts,6) if posts else None,"USD"))


def analysis(r,db,stamp):
    import stats_medications
    import inflow_stats
    scope={"since":r.lo,"until":min(r.hi,stamp+1),"as_of":stamp,"limit":1,"project_id":None}
    c=inflow_stats.st_chat_processing(db,scope)["counts"]
    r.add("チャット処理",("初回取得まで・中央値",c["capture_median"],"秒"),("取得から通知処理・中央値",c["notification_median"],"秒"),
          ("取得から通知処理・90パーセンタイル",c["notification_p90"],"秒"))
    follow=stats_medications.st_med_change_followup(db,scope)
    transition=stats_medications.st_transition_reconciliation(db,scope)
    r.add("変更後の確認候補",("確認期間を経過した変更投稿",follow["change_mentions_7d_plus"]["numerator"]),
          ("依頼・後続投稿の記録なし",follow["no_followup_record"]["total"]),
          ("退院・転院と薬の変更が近い記録",transition["cooccurrences"]["total"]))
