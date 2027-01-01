"""Guide one setup decision at a time without writing settings or running the suggested commands."""
from __future__ import annotations

import json
import sys

from cli_args import print_guidance
import install_options_contract
import member_epoch
from setup_sections import SECTIONS, parse_sections


def _tenant_label():
    import homecare_catalog
    return homecare_catalog.installation_label()


def _intro():
    return (f"1台のMacに登録できるのは1テナントです。現在のテナント種別は「{_tenant_label()}」のみです。"
            "登録後はテナント種別・事業所・共有MCSアカウントを変更できません。"
            "回答は保存しません。導入、更新、外部送信、費用の発生にはそれぞれ別の確認が必要です。")


_LATER = "後で決める"
_CONFIGURE = {"keep": "現在の設定・未設定の項目の既定値を使う",
              "configure": "この機能を設定する", "later": _LATER}

# Only the new standalone installation takes these options. An update keeps the
# original installation recipe, even when a settings question is revisited.
_INSTALL = {
    "access": ("固定URLと職員ログイン", "在宅管理台帳にはTailscaleと職員登録が必要です。"
               "固定URLを有効にすると、投稿を収集する常駐サービスも登録・起動します。",
               {"on": ("使う", "--with-tailscale"), "off": ("このMacで閲覧だけする", "--without-tailscale")}),
    "model": ("このMacのAI", "サーバーとモデルを用意します。導入を省く場合は別途ローカルAIが必要です。",
              {"on": ("導入する", ""), "off": ("サーバーとモデルの準備を省く", "--no-llm")}),
    "yomitoku": ("追加の文字読み取り", "Yomitokuは非商用専用です。{tenant_label}業務には導入しません。",
                 {"off": ("導入しない", "--without-yomitoku"),
                  "on": ("非商用で利用条件を確認して導入する", "--with-yomitoku")}),
    "services": ("定期処理", "投稿の収集などをこのMacで定期的に実行します。固定URLを使う場合は登録が必要です。",
                 {"on": ("登録する", ""), "off": ("サービスの登録を省く", "--no-services")}),
    "recovery": ("独立復旧ツール", "本体が起動しない場合の復旧と更新監視に使います。",
                 {"on": ("導入する", ""), "off": ("復旧ツールと更新監視を省く", "--no-recovery")}),
}
_HINTS = {
    "collection": "自分の投稿、過去の履歴、薬剤や検査値など、取得する範囲を選べます。",
    "team": "個人の部屋ごとに24時間以上あけ、参加者の事業所と職種を取得します。"
            "この取得で氏名や連絡先は保存しません。保留しても現在の設定か未指定時の既定値が適用されます。",
    "stamps": "表示と送信は別の設定です。送信には本人確認と操作権限が必要です。",
    "notifications": "新規の外部通知はオフです。送り先と閲覧者を本人が確認します。",
    "periodic": "送り先の設定・変更には「外部通知」も選んでください。",
    "local": "このMacで使うAIの接続先やモデルを調整できます。",
    "ocr": "設定する場合は文字を読み取るプログラムを別途用意します。",
    "extract": "投稿からの情報抽出と、患者ごとの情報の整理を設定します。",
    "signals": "確認する投稿の候補や再通知の条件を設定します。",
    "semantic": "Jevを使う場合は本文の外部送信と費用が伴います。未処理分や要約の外部送信先と上限も確認します。",
    "maintenance": "更新を確認する項目と自動復旧の条件を選びます。",
    "dictionary": "同梱の医薬品マスターをこのMacで加工し、投稿の薬剤名と照合します。"
                  "初期設定で利用条件を確認し、本人が承認してから照合を始めます。",
    "keys": "外部AIを使う場合だけ、本人の端末で入力します。キーは質問票や会話に入力しません。",
    "guidance": "遠隔支援への参加と登録には別の手順が必要です。",
}
_FOLLOW_UP = {
    "accounts": ("職員と端末の登録", "在宅管理台帳を使う場合は、本人が固定URLと職員登録を確認します。"),
    "backup": ("バックアップ", "保存先、暗号化と鍵の保管方法を本人が確認します。"),
}

# Keep this list closed. A stored parent key alone says nothing about a new
# question, an omitted default or an outstanding consent decision.
_KEEP_OFF = {
    "stamps": {"stamps": {"enabled": False}, "metadata_shadow": False,
               "metadata_refresh_publish": False, "metadata_actors": False},
    "periodic": {"periodic_summary": {"enabled": False}, "daily_digest": {"enabled": False}},
    "ocr": {"attachment_ocr": {"enabled": False}},
    "maintenance": {"update": {"mode": "off"}, "auto_recovery": {"enabled": False},
                    "drug_info_watch": False},
}
_COLLECTION_KEYS = {"self_posts", "clinical_metadata", "deep_history", "discover_archived",
                    "trickle_pages", "job_budget_seconds"}


def _keep_candidates(rows, cfg):
    """Allow only complete, reviewed settings, never a new section or an inferred default."""
    import mcs_config
    from mcs_util import canonical

    for row in rows:
        key = row["id"]
        if key not in SECTIONS or "default" in row or row["choices"] != _CONFIGURE:
            continue
        roots = SECTIONS[key][1]
        if key == "collection" and set(roots) == _COLLECTION_KEYS:
            if all(k in cfg and mcs_config.CONFIG_RULES[k][1](cfg[k]) is None for k in roots):
                yield key
        elif key == "local" and roots == ("local_llm",):
            local = cfg.get("local_llm")
            if isinstance(local, dict) and local.keys() == {"url", "model"} and not mcs_config._validate_llm(local):
                yield key
        elif key in _KEEP_OFF and set(roots) == _KEEP_OFF[key].keys():
            # Canonical JSON distinguishes false from 0, including inside a block.
            if canonical({root: cfg.get(root) for root in roots}) == canonical(_KEEP_OFF[key]):
                yield key


def _quick_selection(options, eligible):
    """Validate named choices against this snapshot. Never select a future item by wildcard."""
    if len(options) != 1:
        raise ValueError
    selected = options[0].split(",") if options[0] else []
    if len(set(selected)) != len(selected) or not set(selected).issubset(eligible):
        raise ValueError
    return [key for key in eligible if key in selected]


def _choose_kept(eligible):
    print_guidance("\n今の設定をそのまま使う機能をまとめて選べます。"
                   "更新で条件が変わる機能は選ばず、個別に確認してください。")
    for number, (key, (title, _)) in enumerate(SECTIONS.items(), 1):
        if key in eligible:
            print_guidance(f"  {number}. {title}（{'オフ' if key in _KEEP_OFF else '設定済み'}）")
    print_guidance("設問番号をカンマで区切って入力します。「a」で表示中の機能をすべて維持します。"
                   "Enterで1問ずつ確認し、「q」で中止します。")
    while True:
        answer = input("今のまま使う機能 > ").strip()
        if answer == "q":
            return None
        if not answer:
            return []
        selected = set(eligible) if answer == "a" else parse_sections(answer)
        if selected and selected.issubset(eligible):
            return [key for key in eligible if key in selected]
        print_guidance("表示された設問番号から選んでください。")


def _questions(mode, cfg):
    if mode == "install":
        for key, (title, note, options) in _INSTALL.items():
            choices = {k: label for k, (label, _) in options.items()}
            yield _question(key, title, note.format(tenant_label=_tenant_label()), "新規導入の選択", {**choices, "later": _LATER})
    for key, (title, roots) in SECTIONS.items():
        choices = _CONFIGURE
        if key == "dictionary" and mode != "update" and not any(
                k in cfg for k in ("drug_map", "mcs_login_id", "mcs_account_user_id")):
            # Enter only includes the dictionary in the interactive handoff.
            # It cannot approve a dictionary or imply consent on a later update.
            row = _question(key, title, _HINTS[key], "新規導入の既定はオン",
                            {"configure": "オンにする（初期設定で確認）",
                             "keep": "オフのまま辞書を作らずに進む", "later": _LATER})
            yield {**row, "default": "configure"}
            continue
        if key == "team":
            value = "オン" if member_epoch.enabled(cfg) else "オフ"
            current = ("指定済み " if "care_team_metadata" in cfg else "未指定、この版の既定は") + value
            choices = {"keep": f"{value}のまま使う", "off" if value == "オン" else "on":
                       "オフにする" if value == "オン" else "オンにする", "later": _LATER}
        elif key == "dictionary":
            if "drug_map" in cfg:
                current = "設定済みの辞書を保持します。照合の状態は mcs drug status で確認できます。"
            else:
                current = "未設定。利用する場合は「この機能を設定する」を選んでください。"
        elif not roots:
            current = "本人の端末で確認"
        elif any(root in cfg for root in roots):
            current = "設定あり。詳細は本人の端末で確認"
        else:
            current = "未指定。この版の既定値を使用"
        yield _question(key, title, _HINTS[key], current, choices)
    for key, (title, note) in _FOLLOW_UP.items():
        yield _question(key, title, note, "本人の端末で確認",
                        {"keep": "変更しない", "configure": "手順を確認する", "later": _LATER})


def _question(key, title, note, current, choices):
    return {"id": key, "title": title, "note": note, "current": current, "choices": choices}


def _plan(mode, answers, resume_install):
    """Produce only allowlisted argv. A deferred installation choice is never implied consent."""
    selected = [key for key in SECTIONS if answers.get(key) == "configure"]
    later = [key for key, value in answers.items() if value == "later"]
    install_options = []
    before = []
    notes = []
    if mode == "install":
        if set(_INSTALL).intersection(later):
            notes.append("導入方法に未決の項目があります。導入前に確認してください。")
        if answers["access"] == "on" and answers["services"] == "off":
            notes.append("固定URLを有効にすると、投稿を収集する常駐サービスも登録・起動します。"
                         "固定URLを使わないか、定期処理を登録するかを選び直してください。")
        if answers["access"] == "off" and answers["accounts"] == "configure":
            notes.append("職員登録には固定URLが必要です。固定URLの選択を見直してください。")
        if not notes:
            install_options = ["--mode", "standalone"]
            for key, (_, _, options) in _INSTALL.items():
                flag = options[answers[key]][1]
                if flag:
                    install_options.append(flag)
            # Keep the installer and its closing instructions on the selected
            # setup path until the user saves the answers before signing in.
            install_options.append("--defer-setup")
    team = answers["team"]
    preset = []
    if team == "off" and mode == "update":
        before.append("mcs settings plan --set care_team_metadata=false")
        notes.append("取得を止めるには、更新の予約・適用より先に本人がオフを保存し、反映を確認してください。"
                     "上の計画だけでは設定は変わりません。")
        notes.append("変更の影響がconfigだけでも、保存時に常駐サービスを同期します。"
                     "停止中や未登録のサービスが起動する場合があります。本人が起動を承認するまで保存しないでください。")
    elif team in ("on", "off"):
        selected.append("team")
        preset = ["--set", "care_team_metadata=" + ("true" if team == "on" else "false")]
        if team == "off":
            notes.append("初めてMCSにログインする前に、本人が初期設定の一覧で「参加メンバーの職種の取得」が"
                         "オフになっていることを確かめて保存し、反映を確認してください。")
    if mode == "resume":
        preset.extend(["--resume-install", resume_install])
    after = []
    if selected or mode != "update":
        names = ",".join(key for key in SECTIONS if key in selected) or "basic"
        after.append(" ".join(["mcs", "setup", "init", "--sections", names, *preset]))
    for key in _FOLLOW_UP:
        if answers[key] == "configure":
            after.append("mcs setup guide " + key)
    if answers["backup"] == "configure" and answers.get("services") != "on":
        notes.append("バックアップの定期実行を反映すると、投稿の収集などの常駐サービスも起動する場合があります。"
                     "起動を承認するまでは変更予定の確認で止めてください。")
    if mode == "install" and not install_options:
        after = []
    return {"install_options": install_options, "before_update": before, "after": after,
            "deferred": later, "notes": notes}


def _parse_answers(values, choices, kept=()):
    answers = dict.fromkeys(kept, "keep")
    for item in values:
        key, _, value = item.partition("=")
        if key in answers or value not in choices.get(key, {}):
            raise ValueError
        answers[key] = value
    return answers


def _interview(rows, eligible=None, kept=None):
    answers = {}
    print_guidance(_intro() + "\n番号で回答します。Enterは指定がなければ保留、bは1つ戻る、qは中止です。")
    if eligible == []:
        print_guidance("まとめて維持できる機能がないため、1問ずつ確認します。")
    if kept:
        print_guidance("今の設定を維持する機能\n  " + "、".join(SECTIONS[key][0] for key in kept))
    while True:
        if not answers:
            if eligible and kept is None:
                kept = _choose_kept(eligible)
                if kept is None:
                    return None
            pending = [row for row in rows if row["id"] not in kept] if kept else rows
        index = len(answers)
        if index == len(pending):
            return {**dict.fromkeys(kept or (), "keep"), **answers}
        row = pending[index]
        options = list(row["choices"].items())
        print_guidance(f"\n{index + 1}/{len(pending)}  {row['title']}\n{row['current']}\n{row['note']}")
        for number, (_, label) in enumerate(options, 1):
            print_guidance(f"  {number}. {label}")
        if "default" in row:
            print_guidance(f"  Enterで「{row['choices'][row['default']]}」を選びます。")
        answer = input("選択 > ").strip()
        if answer == "q":
            return None
        if answer == "b":
            if answers:
                answers.popitem()
            elif eligible:
                kept = None
            continue
        if not answer:
            choice = row.get("default", "later")
        elif answer in {str(n) for n in range(1, len(options) + 1)}:
            choice = options[int(answer) - 1][0]
        else:
            print_guidance("表示された番号を選んでください。")
            continue
        answers[row["id"]] = choice


def _show_plan(plan, rows, answers, mode):
    print_guidance("\n回答のまとめ\n質問票では設定の変更やコマンドの実行はありません。費用もかかりません。")
    kept = []
    for row in rows:
        value = answers[row["id"]]
        if value == "keep" and row["id"] != "team" and "default" not in row:
            kept.append(row["title"])
        elif value != "later":
            print_guidance(f"  {row['title']}　{row['choices'][value]}")
    if kept:
        print_guidance("現在の設定・既定値を維持する項目\n  " + "、".join(kept))
    # Let the terminal wrap the allowlisted shell arguments visually. Hard
    # line breaks would turn a pasted command into several partial commands.
    for command in plan["before_update"]:
        print_guidance("更新の予約・適用前に確認する変更案")
        print("  " + command)
    for note in plan["notes"]:
        print_guidance(note)
    if plan["deferred"]:
        names = [row["title"] for row in rows if row["id"] in plan["deferred"]]
        print_guidance("保留した項目\n  " + "、".join(names))
    if plan["install_options"]:
        options = " ".join(plan["install_options"])
        print_guidance("1. 本人が事前確認を承認したら、scripts フォルダーがある場所で次を実行します。")
        print("  sh scripts/mcs install --preflight " + options)
        print_guidance("2. 事前確認が成功し、本人が導入を承認したら、次を実行します。")
        print("  sh scripts/mcs install " + options)
        print_guidance("3. 導入に成功したら、本人がターミナルで次の初期設定に進みます。")
    elif "access" in answers:
        print_guidance("導入は保留です。回答を見直してから、もう一度質問票を開いてください。")
    elif mode == "resume":
        print_guidance("保存済みの導入方法をそのまま使います。ソフトの準備が済んでいれば、次の初期設定だけを行います。")
    elif plan["after"]:
        print_guidance("更新が成功した後、本人のターミナルで確認する手順")
    else:
        print_guidance("更新後に追加で設定する項目はありません。")
    for command in plan["after"]:
        print("  " + command)
    print_guidance("順番や注意点は docs/guides/SETUP_QUESTIONNAIRE.md を確認してください。")


def _survey(args):
    from setup_config_snapshot import _init_config_snapshot, resume_install_token, saved_install_args, setup_configured
    mode = args.mode
    if args.quick is not None and mode != "update":
        print("--quick は更新前の質問票だけで使えます。", file=sys.stderr)
        return 2
    resume_install = None
    try:
        cfg, state = _init_config_snapshot()
        if (state[0] not in ("missing", "valid", "split")
                or state[0] == "missing" and args.mode == "update"
                or "install_args" in cfg and not install_options_contract.valid(cfg["install_args"])
                or "care_team_metadata" in cfg and type(cfg["care_team_metadata"]) is not bool):
            raise ValueError
        if mode == "install":
            if setup_configured(cfg):
                print("設定済みです。変更する項目は mcs update survey で確認してください。", file=sys.stderr)
                return 1
            # Older installs may have saved only the legacy recipe. An empty list is a saved choice too.
            resume_install = resume_install_token(cfg, saved_install_args(cfg))
            if resume_install is not None:
                mode = "resume"
    except (ValueError, OSError, TypeError, RecursionError):
        print("現在の設定を確認できません。導入・更新の前に設定を確認してください。", file=sys.stderr)
        return 1
    rows = list(_questions(mode, cfg))
    eligible = None
    kept = []
    if args.quick is not None:
        try:
            eligible = list(_keep_candidates(rows, cfg))
            kept = _quick_selection(args.quick, eligible)
        except (ValueError, TypeError, RecursionError):
            print("まとめて維持する機能を確認できません。mcs update survey --quick で選び直してください。", file=sys.stderr)
            return 2
    if args.json:
        try:
            answers = _parse_answers(args.answer, {row["id"]: row["choices"] for row in rows}, kept)
        except ValueError:
            print("回答が重複しているか、設問または選択肢が正しくありません。", file=sys.stderr)
            return 2
        remaining = [row["id"] for row in rows if row["id"] not in answers]
        result = {"mode": args.mode, "resume": mode == "resume", "notice": _intro(), "questions": rows,
                  "next": remaining[0] if remaining else None,
                  "plan": None if remaining else _plan(mode, answers, resume_install)}
        if eligible is not None:
            result["quick"] = {"eligible": eligible, "kept": kept, "remaining": remaining}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.answer:
        print("--answer は --json と一緒に指定してください。", file=sys.stderr)
        return 2
    try:
        answers = _interview(rows, eligible, kept or None)
    except (EOFError, KeyboardInterrupt):
        answers = None
    if answers is None:
        print_guidance("質問を中止しました。設定は変わっていません。")
        return 130
    _show_plan(_plan(mode, answers, resume_install), rows, answers, mode)
    return 0


def add_parser(sub):
    """Expose the same read-only questions to the user, Codex and Claude Code."""
    parser = sub.add_parser("survey", allow_abbrev=False, help="導入や更新で必要な機能を1つずつ選びます",
                            description="機能ごとの質問票です。設定は保存しません。")
    parser.add_argument("mode", choices=("install", "update"), metavar="場面", help="新規導入はinstall、更新はupdate")
    parser.add_argument("--json", action="store_true", help="設問と選択肢をAI向けに表示します。ログインIDや秘密情報は表示しません")
    parser.add_argument("--answer", action="append", default=[], metavar="設問=選択肢",
                        help="--jsonで確認した識別子を指定します。繰り返し指定できます")
    parser.add_argument("--quick", action="append", nargs="?", const="", metavar="機能名,...",
                        help="更新前に今の設定を維持する機能をまとめて選びます。例 --quick=local,ocr")
    parser.set_defaults(fn=_survey, yes=True)
