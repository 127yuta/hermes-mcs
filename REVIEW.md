# Review instructions

Failure in this repo means 患者情報の漏洩、医療・介護の実チャットへの誤った書き込み（既読化・スタンプ送信）、または本番DBの破壊。That's always Important.

- A claim about behavior needs a file and a line as evidence.
- If a bug is part of a pattern, say so, so every case gets fixed.
- When the DB write paths change, check the writer flock — manual CLIs once wrote the DB without it and corrupted state (FIX-R00-01, gate `writer_lock`). When notification or read-marking paths change, check `snapshot_readonly` / `notify_fail_closed`: 既読化は snapshot timestamp 必須、通知は失敗時に黙って成功扱いしない。Incident coverage is tracked in `ci/gates-coverage.json`.
- Skip lockfiles, generated code (`README.md` の GENERATED ブロック、`docs/development/DEVELOPMENT.md` の生成表), and anything CI already checks (ruff, ci/gates.py の静的ゲート).
- Style and naming are a Nit. Report five of those at most.
