"""版別補足と未タグ候補の整合性を合成記録で検証する。"""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "release_notes", Path(__file__).resolve().parents[2] / "scripts/development/release_notes.py")
notes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(notes)


class SupplementTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "changes/archive/1.2.3"
        self.archive.mkdir(parents=True)
        directory = self.root / "docs/releases/v1.2.3"
        directory.mkdir(parents=True)
        self.extra = directory / "changes-1.2.3.md"
        self.copy = directory / "changelog-1.2.3.md"
        self.log = self.root / "CHANGELOG.md"
        self.items = [
            dict(title=title, summary=title + "の説明", upgrade="再起動", category="fixed",
                 details=[title + "の詳細"], refs=["#1"]) for title in ("初回", "追加")]
        self.link = "[変更記録](" + notes._supplement_file_link("1.2.3") + ")"
        self.write(self.items)

    def write(self, items):
        for index, item in enumerate(items):
            (self.archive / f"{index}.json").write_text(json.dumps(item))
        body = notes.render(items, "見出し", self.link)
        body = body.replace("初回の詳細", "編集済み").replace("  追加の説明\n", "")
        body = body.replace("- 再起動", "- 更新前に確認")
        self.copy.write_text("## [1.2.3] — 2026-01-02\n\n" + body)
        self.log.write_text("## [Unreleased]\n\n" + self.copy.read_text())
        self.extra.write_text(notes.render_supplement(items, "1.2.3"))

    def check(self):
        with contextlib.redirect_stderr(io.StringIO()):
            return notes.main(["--root", str(self.root), "check"])

    def test_documents(self):
        self.assertEqual(self.check(), 0)
        self.assertEqual(self.extra.read_text().count("- 再起動"), 1)
        for path in (self.extra, self.copy):
            original = path.read_text()
            path.unlink()
            with self.assertRaises(SystemExit):
                self.check()
            path.write_text(original + "\n")
            with self.assertRaises(SystemExit):
                self.check()
            path.write_text(original)
        for link in ("", self.link * 2, self.link.replace("blob/v1.2.3", "blob/main"), "late"):
            self.write(self.items)
            for path in (self.copy, self.log):
                text = path.read_text().replace(self.link, link)
                if link == "late":
                    text = text.replace("</details>", self.link + "\n</details>")
                path.write_text(text)
            with self.assertRaises(SystemExit):
                self.check()
        self.write(self.items)
        with patch.object(notes, "BODY_LIMIT", 10), self.assertRaises(SystemExit):
            self.check()
        with patch.object(notes, "DETAILS_FILE_LIMIT", 10), self.assertRaises(SystemExit):
            self.check()
        with self.assertRaises(ValueError):
            notes.render_supplement(self.items * 2, "1.2.3")

    def repository(self):
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                cwd=self.root, text=True).strip()

        def commit(label):
            git("add", ".")
            git("commit", "-m", label)

        git("init")
        (self.archive / "1.json").unlink()
        self.write(self.items[:1])
        return git, commit

    def test_preserve_edited_blocks(self):
        git, commit = self.repository()
        for path in (self.copy, self.log):
            path.write_text(path.read_text().replace("初回の説明", "独自の説明")
                            .replace("</details>", "#### 手動追記\n\n- 独自の詳細\n</details>"))
        self.extra.unlink()
        commit("base")
        base = git("rev-parse", "HEAD")
        self.extra.write_text(notes.render_supplement(self.items[:1], "1.2.3"))
        originals = {p: p.read_text().replace("見出し", "新しい導入").replace("- 編集済み", "\n- 編集済み")
                     for p in (self.copy, self.log)}
        for path, body in originals.items():
            path.write_text(body)
        commit("adopt")
        notes.require_fragment(self.root, base)
        for target in ("独自の説明", "更新前に確認", "編集済み", "独自の詳細", "手動追記"):
            with self.subTest(target=target):
                for path, body in originals.items():
                    path.write_text(body.replace(target, "差替"))
                commit(target)
                with self.assertRaisesRegex(ValueError, "既存の記述"):
                    notes.require_fragment(self.root, base)

    def test_unreleased_links_follow_only_the_account_rename(self):
        git, commit = self.repository()
        original = self.log.read_text()

        def guide(repository, page):
            text = original.replace(
                "初回の説明", f"[手引き](https://github.com{repository}/blob/v1.2.3/docs/{page}.md)")
            self.log.write_text(text)
            self.copy.write_text(text.split("\n\n", 1)[1])
            commit(repository + page)

        guide(notes.FORMER_REPOSITORY_PATH, "guide")
        base = git("rev-parse", "HEAD")
        guide(notes.PREVIOUS_REPOSITORY_PATH, "guide")
        notes.require_fragment(self.root, base)
        guide(notes.PREVIOUS_REPOSITORY_PATH, "other")
        with self.assertRaisesRegex(ValueError, "既存の記述"):
            notes.require_fragment(self.root, base)

    def test_repository_rename_does_not_rewrite_protected_blocks(self):
        for repo in (notes.FORMER_REPOSITORY_PATH, notes.PREVIOUS_REPOSITORY_PATH, notes.REPOSITORY_PATH):
            link = f"[手引き](https://github.com{repo}/blob/v1.5.3/docs/guide.md)"
            self.assertEqual(notes._candidate_links(link, "1.5.3"), link)

    def test_trial_update_is_bound_to_one_link_in_the_untagged_152_guide(self):
        address = "https://127yuta.github.io/hermes-mcs/"
        trial = "https://careboard-demo.phcs.workers.dev/"
        block = "- **架空の薬局でケアボードを試す**\n  [体験版](" + address + ")を開きます。"
        other = "\n\n- **別の案内**\n  [体験版](" + address + ")"
        previous = block + other
        self.assertEqual(notes._candidate_links(previous, "1.5.2"), block.replace(address, trial) + other)
        for version in ("1.5.1", "1.5.3"):
            self.assertEqual(notes._candidate_links(previous, version), previous)
        self.assertEqual(notes._candidate_links(other, "1.5.2"), other)
        migrated = block.replace(address, trial)
        self.assertEqual(notes._candidate_links(migrated, "1.5.2"), migrated)

    def test_launch_keeps_both_demo_links_above_the_plain_text_app_sections(self):
        source = Path(__file__).resolve().parents[2] / "CHANGELOG.md"
        release = notes.release_body(source.read_text(encoding="utf-8"), "1.5.2")
        intro, marker, sections = release.partition("### 新機能")
        self.assertTrue(marker)
        for host in ("machisoi-demo", "careboard-demo"):
            url = f"https://{host}.phcs.workers.dev/"
            self.assertIn(f"]({url})", intro)
            self.assertNotIn(url, sections)

    def test_launch_separates_the_two_demos_without_rewriting_other_links(self):
        suffix = "実際の個人情報は入力しないでください。https://careboard-demo.phcs.workers.dev/"
        for previous, revised in (
            ("- **架空の薬局でケアボードを試す**\n  [体験版](https://careboard-demo.phcs.workers.dev/)",
             "- **架空の薬局でまちそいを試す**\n  まちそいの体験版"),
            ("- **体験版を Cloudflare で公開開始**\n  ケアボードの体験版が https://careboard-demo.phcs.workers.dev/ で公開されました。",
             "- **従来のケアボードも試せます**\n  旧体験版はv1.5.1の画面です。"),
        ):
            old, new = previous + suffix, revised + suffix
            self.assertEqual(notes._candidate_prose(old, "1.5.2"), new)
            self.assertEqual(notes._candidate_prose(new, "1.5.2"), new)
            for other in ("1.5.1", "1.5.3"):
                self.assertEqual(notes._candidate_prose(old, other), old)
            for unrelated in ("- 別の案内 " + old, old.replace("careboard-demo.", "other.")):
                self.assertEqual(notes._candidate_prose(unrelated, "1.5.2"), unrelated)

    def test_152_compatibility_notice_replaces_only_the_exact_untagged_rationale(self):
        draft = ("- 版番号について：新機能を含むため、採番の規則では機能版の番号に当たります。"
                 "この版は更新とロールバックの安全対策が中心なので、例外としてv1.5.2で公開します。"
                 "不具合の修正だけの版ではないため、適用する前に「更新前にご確認ください」を読んでください。")
        revised = notes._candidate_prose(draft, "1.5.2")
        for term in ("互換性のない変更", "開発者を登録", "自動適用", "人が承認", "v2.0.0", "例外としてv1.5.2"):
            self.assertIn(term, revised)
        # After an update, the application omits the pre-update notice.
        self.assertIn("mcs update developers add --chat", revised)
        self.assertNotIn("更新前にご確認ください", revised)
        self.assertEqual(notes._candidate_prose(revised, "1.5.2"), revised)
        for version in ("1.5.1", "1.5.3"):
            self.assertEqual(notes._candidate_prose(draft, version), draft)
        for other in (draft + "別の注意。", draft.replace("更新", "通知")):
            self.assertEqual(notes._candidate_prose(other, "1.5.2"), other)

    def test_152_instructions_pin_the_new_controls_and_keep_every_other_sentence(self):
        heading = "- **スマホで連絡やタスクの入力をすぐに始める**\n  "
        old = "画面上部の「連絡」で本文欄、「タスク」でタスク名の欄が開きます。"
        new = "画面上部の「＋」を押し、「連絡を書く」を選ぶと本文欄に、「タスクを作成」を選ぶとタスク名の欄に移ります。"
        caution = "送信前に共有先を確認してください。"
        draft = heading + old + caution
        corrected = heading + new + caution
        self.assertEqual(notes._candidate_prose(draft, "1.5.2"), corrected)
        self.assertEqual(notes._candidate_prose(corrected, "1.5.2"), corrected)
        for version in ("1.5.1", "1.5.3", "1.6.0"):
            self.assertEqual(notes._candidate_prose(draft, version), draft)
        for other in ("- **別の操作**\n  " + old, "- **体験版**\n  ケアボードを開く",
                      "- ケアボードでの過去の登録。", "- **お知らせ**\n  「ケアボード」と表示されます。"):
            self.assertEqual(notes._candidate_prose(other, "1.5.2"), other)

    def test_152_updates_retain_approval_and_manual_upgrade_requirements(self):
        first = ("- 共通の操作：反映には ケアボードの再起動が必要です。"
                 "v1.5.1以前からこの版への更新は、これまでと同じ方法で行います。登録した開発者のみ。")
        prior = ("- 共通の操作：反映には まちそいの再起動が必要です。"
                 "v1.0.3〜v1.5.1からはMacの端末で移行先の更新ツールを使います。"
                 "v1.0.0〜v1.0.2からは更新の手引きの§8で手動更新します。登録した開発者のみ。")
        corrected = ("- 共通の操作：反映には まちそいの再起動が必要です。"
                     "v1.2.0〜v1.5.1からはMacの端末で移行先の更新ツールを使います。"
                     "v1.0.3〜v1.1.2からは直接更新できません。"
                     "[経由する版と更新を中止する条件](https://github.com/127yuta/hermes-mcs/"
                     "blob/v1.5.2/docs/guides/UPGRADE_AGENT.md#settings-upgrade-route)を確認してください。"
                     "v1.0.0〜v1.0.2からは更新の手引きの§8で手動更新します。登録した開発者のみ。")
        for draft in (first, prior, corrected):
            self.assertEqual(notes._candidate_prose(draft, "1.5.2"), corrected)
            for version in ("1.5.1", "1.5.3"):
                self.assertEqual(notes._candidate_prose(draft, version), draft)
        other = prior.replace("共通の操作", "別の操作")
        self.assertEqual(notes._candidate_prose(other, "1.5.2"), other)
        header = "- **在宅台帳も更新前の状態に戻せるように変更**\n  "
        lost = "更新後に入力した記録は台帳から失われます。"
        original = header + "台帳の形式が変わる更新も、元の版へ戻せます。" + lost
        self.assertEqual(notes._candidate_prose(original, "1.5.2"),
                         header + "台帳の形式が変わった場合も、更新前のコピーがあり、復旧条件を満たせば直前の版へ戻せます。" + lost)
        warning = "- 通常の更新では操作は不要です。旧名のURLに認証情報が含まれている場合は、管理者に依頼します。"
        link = "[更新手引き](https://github.com/127yuta/hermes-mcs/blob/v1.5.2/docs/guides/UPGRADE_AGENT.md"
        prior = warning + link + ")の「2. 起動役の取得と計画」にあるコマンドを使ってください。"
        self.assertEqual(notes._candidate_prose(prior, "1.5.2"),
                         warning + link + "#update-plan)の§2にあるコマンドを使ってください。")
        self.assertEqual(notes._candidate_prose(prior, "1.5.1"), prior)

    def test_published_versions_keep_the_repository_name_they_were_released_under(self):
        for version, repository in (("1.5.1", notes.FORMER_REPOSITORY_PATH),
                                    ("1.5.2", "/127yuta/hermes-mcs"),
                                    ("1.5.3", "/127yuta/machisoi"), ("1.10.0", "/127yuta/machisoi")):
            with self.subTest(version=version):
                self.assertIn(f"github.com{repository}/blob/v{version}/", notes._details_file_link(version))
                self.assertIn(f"github.com{repository}/releases/tag/v{version})",
                              notes.render_supplement(self.items, version))

    def test_archive_only_and_unreleased_cannot_bypass_freeze(self):
        git, commit = self.repository()
        commit("base")
        base = git("rev-parse", "HEAD")
        self.write([dict(self.items[0], summary="別の説明")])
        commit("rewrite")
        with self.assertRaises(ValueError):
            notes.require_fragment(self.root, base)
        self.write(self.items)
        (self.root / "changes/new.json").write_text(json.dumps(self.items[1]))
        commit("append")
        notes.require_fragment(self.root, base)
        git("tag", "v1.2.3")
        with self.assertRaises(ValueError):
            notes.require_fragment(self.root, base)

    def test_move_requires_same_name_and_blob(self):
        git, commit = self.repository()
        pending = self.root / "changes/1.json"
        pending.write_text(json.dumps(self.items[1]))
        commit("base")
        base = git("rev-parse", "HEAD")
        pending.unlink()
        self.write(self.items)
        commit("move")
        notes.require_fragment(self.root, base)
        moved = self.archive / "1.json"
        moved.write_text(moved.read_text() + "\n")
        commit("different blob")
        with self.assertRaisesRegex(ValueError, "移動"):
            notes.require_fragment(self.root, base)
        self.write(self.items)
        moved.rename(self.archive / "2.json")
        commit("rename")
        with self.assertRaisesRegex(ValueError, "移動"):
            notes.require_fragment(self.root, base)

    def test_exact_technical_details_may_be_written_before_archiving(self):
        git, commit = self.repository()
        detail = "\n".join(notes._item_details(self.items[1])) + "\n\n</details>"
        for path in (self.copy, self.log):
            path.write_text(path.read_text().replace("</details>", detail))
        pending = self.root / "changes/1.json"
        pending.write_text(json.dumps(self.items[1]))
        commit("base")
        base = git("rev-parse", "HEAD")
        pending.rename(self.archive / "1.json")
        self.extra.write_text(notes.render_supplement(self.items, "1.2.3"))
        commit("move")
        notes.require_fragment(self.root, base)
        for path in (self.copy, self.log):
            path.write_text(path.read_text().replace("追加の詳細", "編集済み"))
        commit("edit detail")
        with self.assertRaises(ValueError):
            notes.require_fragment(self.root, base)

    def test_differing_technical_details_written_before_archiving_are_rejected(self):
        git, commit = self.repository()
        stale = "#### 追加\n\n- 別の詳細\n- 根拠: #1\n\n</details>"
        for path in (self.copy, self.log):
            path.write_text(path.read_text().replace("</details>", stale))
        pending = self.root / "changes/1.json"
        pending.write_text(json.dumps(self.items[1]))
        commit("base")
        base = git("rev-parse", "HEAD")
        pending.rename(self.archive / "1.json")
        self.extra.write_text(notes.render_supplement(self.items, "1.2.3"))
        commit("move")
        with self.assertRaisesRegex(ValueError, "不正"):
            notes.require_fragment(self.root, base)

    def test_candidate_uses_only_head(self):
        git, commit = self.repository()
        commit("base")
        base = git("rev-parse", "HEAD")
        (self.root / "mcs").mkdir()
        (self.root / "mcs/example.py").write_text("# synthetic")
        self.write(self.items)
        commit("append")
        notes.require_fragment(self.root, base)
        for bad in ("追加の説明", "初回の説明", "再起動", "追加の詳細", "#1"):
            for path in (self.extra, self.copy, self.log):
                path.write_text(path.read_text().replace(bad, "不一致"))
            commit(bad)
            self.write(self.items)
            with self.assertRaises(ValueError):
                notes.require_fragment(self.root, base)
        self.write([dict(self.items[0], summary="改変"), self.items[1]])
        commit("rewrite")
        with self.assertRaises(ValueError):
            notes.require_fragment(self.root, base)
        self.write(self.items)
        commit("restore")
        git("tag", "v1.2.3")
        with self.assertRaises(ValueError):
            notes.require_fragment(self.root, base)
