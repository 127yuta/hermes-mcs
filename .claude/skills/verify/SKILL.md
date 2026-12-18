---
name: verify
description: "Verify a change in this repo by really running it: install, run the fast checks and tests headless from a fresh clone, exercise the changed part, and try a failing case. Use before reporting any code change as done."
---

# Verify — hermes-mcs

このリポジトリは実サービス（MCS・Slack・Discord・LINE WORKS・Keychain・原本DB）に触れてはいけない。
検証はすべて一時DBと合成データで、headless に行う。資格情報が必要な実機診断
（`python3 mcs/ops/mcs_setup.py check`・`make setup-check`）は検証の代わりに使わず、スキップして理由を書く。

## 準備（クラウドのセッション、fresh clone から）

```bash
# uv が無ければ導入（ruff/pytest の ephemeral 実行に使う。make・scripts/check.sh が同じ前提）
curl -LsSf https://astral.sh/uv/install.sh | sh   # または pip install uv

# pytest を入れた venv（worktree/clone に .venv は無い。Python は 3.14 系を CI と合わせる）
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python "pytest==9.2.0"
```

外部依存はこれだけ。収集・解析コアは標準ライブラリのみで、DB は SQLite（標準ライブラリ）なので
サービスの起動は不要。テスト用のデータはすべて合成 fixture で、ネットワークは conftest が遮断する。

## 変更の検証

1. 速いゲートを通す:

   ```bash
   bash scripts/check.sh    # lint・生成ドキュメントの drift・静的ゲート・pytest スモーク
   ```

2. 変更した部分を直接動かす。対象領域のテストを repo の runner で実行する
   （`pytest` 直叩きではなく必ずこちら。一時 HOME・認証環境の隔離と socket 遮断が入る）:

   ```bash
   sh scripts/run_tests.sh tests/<領域>/ -q
   # integration/ にまたがる変更は: sh scripts/run_tests.sh integration/<対象> -q
   ```

   `.venv` が上記手順どおりなら自動で選ばれる。無ければ `MCS_TEST_PYTHON` に pytest 入りの Python を指定する。

3. 失敗すべきものが失敗することを確かめる。例: 不正な入力・境界外の値・壊れた fixture を与えて、
   黙って成功扱いにならず明示的なエラー・空結果になることを出力で示す。テストを壊して赤くなることを確認し、
   戻して緑にする、でもよい。

4. 出力を報告に残す。CLI 系の変更は実際のコマンド出力（合成データのみ）を貼る。
   画面系は `docs/screenshots/slack-gallery/README.md` に従って SVG/PNG を再生成し、
   `python3 scripts/development/generate_slack_gallery.py --check` で検証する。

## スキップしてよいもの（理由を書くこと）

- 実 MCS・Slack・Discord・LINE WORKS・Keychain・ローカルLLM への接続を要する確認 — 資格情報が必要で、
  絶対ルールによりテストからも触れない。CI の pinned Hermes 環境と macOS ランナー（fresh-install.yml）が担う。
- 全体 suite — 36 shard に分割しても CI で数十分かかる。`scripts/check.sh` と対象領域のテストで絞り、
  全体は ci.yml の pytest-linux / pytest-macos に任せる。
- 実機の定期ジョブ・配備（`deployment/`）の適用確認 — 編集は実機に反映されず、適用はユーザーの明示指示が必要。
