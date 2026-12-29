"""照合した範囲と判定を固定候補に結び付ける。Issue・PR 本文や任意の説明文は出力しない。"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re

import release_notes
import release_readiness_git as git


STATUSES = {
    "verified": "実装済検証済",
    "unverified": "実装済検証不足",
    "partial": "部分実装",
    "required_missing": "今回必須未実装",
    "deferred": "延期済",
    "owner_pending": "所有者判断待ち",
    "device_pending": "実機待ち",
}
# 語句は目視が必要な論点の候補を拾うためだけに使う。合否には照合者の判断を要する。
TOPICS = {
    "availability": re.compile(r"未提供|提供し|提供対象|提供範囲|職種|薬局以外|利用できま[すせ]"),
    "defaults": re.compile(r"既定|初期設定|デフォルト|初期状態|(?:通知|表現候補).{0,30}(?:有効|無効)"),
    "migration": re.compile(r"移行|旧版|旧バージョン|巻き?戻|ロールバック|rollback", re.I),
    "restart": re.compile(r"再起動|再立ち上げ|restart", re.I),
}
_PATH = re.compile(r"[A-Za-z0-9_./-]+")
_SOURCE = re.compile(
    r"(?:(?:mcs|adapters|mcs_standalone|hermes_plugin|lineworks_adapter|scripts|deployment|ci)/"
    r".+\.(?:py|sh|js|mjs|sql|html|css|swift|plist)|install\.sh|scripts/mcs)"
)
_TEST = re.compile(r"(?:tests|integration)/(?:.*/)?(?:test_[^/]+\.py|[^/]+\.test\.[cm]?js)")
_PR_LINK = re.compile(
    r"(?<![\w/])(?:close[sd]?|fix(?:e[ds])?|resolve[sd]?|(?P<related>related(?: to)?|refs?))"
    r"\s*:?\s*(?P<refs>#[1-9][0-9]{0,9}(?:\s*[,、]\s*#[1-9][0-9]{0,9})*)(?!\d)", re.I,
)
_LOCAL_ISSUE = re.compile(
    r"(?<![\w/])(?:https://github\.com/)?(?:"
    + "|".join(re.escape(name.lstrip("/")) for name in (
        release_notes.REPOSITORY_PATH, release_notes.PREVIOUS_REPOSITORY_PATH, release_notes.FORMER_REPOSITORY_PATH,
    )) + r")(?:/issues/|#)([1-9][0-9]{0,9})(?!\d)", re.I,
)
_TASK = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+\S")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_CRITERIA = {"完了と判断する条件", "期待した動き", "受入条件", "受け入れ条件", "完了条件", "要件"}


def _number(value):
    return type(value) is int and 0 < value < 2**63


def _index(rows, blockers):
    result = {}
    if not isinstance(rows, list):
        blockers.add("scope_inventory_incomplete")
        return result
    for row in rows:
        n = row.get("number") if isinstance(row, dict) else None
        if not _number(n) or n in result:
            blockers.add("scope_invalid_or_duplicate_entry")
            continue
        result[n] = row
    return result


def _markdown(body):
    """Ignore template comments, examples and quotations, retaining original line numbers."""
    if not isinstance(body, str):
        return
    text = re.sub(r"<!--.*?(?:-->|\Z)", lambda m: "\n" * m[0].count("\n"), body, flags=re.S)
    fence = None
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if fence:
            if line.startswith(fence):
                fence = None
        elif line.startswith(("```", "~~~")):
            fence = line[:3]
        elif line and not line.startswith(">") and line != "_No response_":
            yield n, line


def _requirements(lines):
    section = ""
    criteria, pending, content = set(), set(), set()
    for n, line in lines.items():
        if title := _HEADING.match(line):
            section = title[1]
            continue
        if section == "必要になりそうなこと":
            continue  # 選択されていない実機作業等は、未完了のタスクではない。
        content.add(n)
        task = _TASK.match(line)
        if section in _CRITERIA or task:
            criteria.add(n)
        if task and task[1] == " ":
            pending.add(n)
    return criteria or content, pending


def _pull_links(repo, sha, pulls, issues, blockers):
    linked = {}
    included = set()
    for n, pull in pulls.items():
        head = pull.get("head")
        merged = pull.get("merge_commit_sha") if pull.get("merged_at") else None
        try:
            if (isinstance(head, dict) and head.get("sha") == sha and pull.get("state") == "open"
                    or isinstance(merged, str) and git.SHA.fullmatch(merged)
                    and git.is_ancestor(repo, git.commit(repo, merged), sha)):
                included.add(n)
            else:
                blockers.add("scope_pull_not_in_candidate")
        except ValueError:
            blockers.add("scope_pull_not_in_candidate")
        if not isinstance(pull.get("body"), str):
            blockers.add("scope_pull_body_missing")
            continue
        for _, line in _markdown(pull["body"]):
            text = _LOCAL_ISSUE.sub(r"#\1", re.sub(r"`[^`]*`", "", line))
            for link in _PR_LINK.finditer(text):
                kind = "related" if link["related"] else "closes"
                for raw in re.findall(r"#([0-9]+)", link["refs"]):
                    issue = int(raw)
                    if issue in pulls and kind == "related":
                        continue  # 補助PRの取り込み先への参照
                    if issue not in issues:
                        blockers.add("scope_linked_issue_missing")
                    linked.setdefault(issue, {})[n] = kind
    return included, linked


def _historical_pulls(repo, base, sha, references, issues, pulls, blockers):
    """An issueOrPullRequest result can disambiguate a suffix, never a merge or a known PR.

    Historical issues need not belong to this release. Their type evidence does not add
    them to its inventory or satisfy a change, link, or review requirement.
    """
    if references == []:
        return git.pull_numbers(repo, base, sha)
    merges, suffixes = git.pull_references(repo, base, sha)
    required = merges | suffixes
    errors = set()
    verified_issues = set()
    for number, row in _index(references, errors).items():
        kind = row.get("__typename")
        path = "issues" if kind == "Issue" else "pull"
        if (row.keys() != {"__typename", "number", "url"} or kind not in ("Issue", "PullRequest")
                or number not in required
                or row["url"] != f"https://github.com{release_notes.REPOSITORY_PATH}/{path}/{number}"
                or kind == "Issue" and (number in merges or number in pulls
                                        or "pull_request" in issues.get(number, {})
                                        or issues.get(number, {}).get("__typename", "Issue") != "Issue")
                or kind == "PullRequest" and number in issues):
            errors.add("scope_history_unverified")
        elif kind == "Issue":
            verified_issues.add(number)
    if errors:
        blockers.update(errors)
        return required
    return required - verified_issues


def _changes(repo, version, sha, files, issues, included, blockers):
    """Resolve paths, directories, issue/PR numbers and commit prefixes against this snapshot."""
    pattern = re.compile(r"changes/(?:archive/" + re.escape(version) + r"/)?[^/]+\.json")
    paths = sorted(p for p in files if pattern.fullmatch(p))
    if any(pattern.fullmatch(p) for p in git.tree(repo, sha).keys() - files):
        blockers.add("scope_change_unresolved")
    if len({Path(p).name for p in paths}) != len(paths):
        blockers.add("scope_duplicate_change")
    records = {}
    commits = {}
    for name, raw in git.blobs(repo, sha, paths).items():
        try:
            item = release_notes.validate(json.loads(raw))
            for ref in item["refs"]:
                if ref.startswith("#"):
                    found = int(ref[1:]) in issues.keys() | included
                elif re.fullmatch(r"[0-9a-f]{7,40}", ref):
                    if ref not in commits:
                        commits[ref] = git.is_ancestor(repo, git.commit_prefix(repo, ref), sha)
                    found = commits[ref]
                else:
                    found = ref in files or any(p.startswith(ref.rstrip("/") + "/") for p in files)
                if not found:
                    raise ValueError
            records[name] = item
        except (ValueError, RecursionError):
            blockers.add("scope_change_unresolved")
    return records, len(paths)


def _paths(row, field, allowed):
    values = row.get(field)
    if not isinstance(values, list) or not values or any(
        not isinstance(path, str) or not _PATH.fullmatch(path) or path not in allowed
        for path in values
    ):
        return []
    return sorted(set(values))


def _document(ref, documents):
    if isinstance(ref, str) and (m := re.fullmatch(r"([A-Za-z0-9_./-]+)#L([1-9][0-9]{0,7})", ref)):
        lines = documents.get(m[1], [])
        if int(m[2]) <= len(lines):
            return lines[int(m[2]) - 1].strip()
    return ""


def _deferred(issue_number, row, lines, version, documents):
    target, ref = row.get("deferred_to"), row.get("decision")
    if not isinstance(target, str) or len(target) > 32 or not git.VERSION.fullmatch(target):
        return False
    if tuple(map(int, target.split("."))) <= tuple(map(int, version.split("."))):
        return False
    if _number(ref):
        text = lines.get(ref, "")
    else:
        text = _document(ref, documents)
        if not re.search(rf"#{issue_number}(?!\d)", text):
            return False
    # 提案や否定を決定に読み替えない。自由形式の記録は判断を保留する。
    return bool(re.search(
        rf"(?<![0-9.])v?{re.escape(target)}\s*(?:に|へ)\s*(?:延期|持ち越し|先送り)"
        r"(?:する|した|します|しました|済み|とする)?[。.]?$", text,
    ))


def _labels(issue):
    labels = issue.get("labels")
    milestone = issue.get("milestone")
    names = [milestone.get("title") if isinstance(milestone, dict) else milestone]
    if isinstance(labels, list):
        names.extend(i.get("name") if isinstance(i, dict) else i for i in labels)
    return {name for name in names if isinstance(name, str)}


def _verification(row, sha):
    run = row.get("verification")
    if (isinstance(run, dict) and run.get("head_sha") == sha and _number(run.get("id"))
            and run.get("status") == "completed" and run.get("conclusion") == "success"):
        return run["id"]
    return None


def _issue(issue, row, links, *, version, sha, sources, tests, changed, records, documents):
    number = issue["number"]
    lines = dict(_markdown(issue.get("body")))
    requirements, pending = _requirements(lines)
    labels = _labels(issue)
    status = row.get("status")
    waiting = "device_pending" if "要実機作業" in labels else "owner_pending"
    errors = set()
    evidence = {"number": number, "requirements": sorted(requirements), "pulls": [
        {"number": n, "link": kind} for n, kind in sorted(links.items())
    ]}
    remaining = row.get("remaining")
    if (not isinstance(remaining, list)
            or not all(_number(line) and line in requirements for line in remaining)):
        errors.add("scope_remaining_unconfirmed")
        remaining = []
    remaining = pending | set(remaining)
    evidence["remaining"] = sorted(remaining)
    updated = issue.get("updated_at")
    if (not requirements or not isinstance(status, str) or status not in STATUSES
            or row.get("candidate_sha") != sha or not isinstance(updated, str)
            or not updated.strip() or row.get("issue_updated_at") != updated):
        errors.add("scope_review_missing_or_stale")
    if errors:
        status = waiting
    if status == "deferred":
        if remaining and _deferred(number, row, lines, version, documents):
            evidence.update(deferred_to=row["deferred_to"], decision=row["decision"])
        else:
            errors.add("scope_deferral_unconfirmed")
            status = waiting
    elif status in ("verified", "unverified", "partial"):
        code = _paths(row, "implementation", sources)
        checks = _paths(row, "tests", tests)
        changes = _paths(row, "changes", records)
        ids = {f"#{n}" for n in (number, *links)}
        if not code or not changed.intersection(code):
            errors.add("scope_implementation_unconfirmed")
            status = waiting
        elif not changes or not all(
                any(ref in ids or any(p == ref or p.startswith(ref.rstrip("/") + "/") for p in code)
                    for ref in records[path]["refs"])
                for path in changes):
            errors.add("scope_change_link_missing")
            status = waiting
        elif remaining:
            status = "partial"
        elif status == "partial":
            errors.add("scope_remaining_unconfirmed")
        elif status == "verified":
            run = _verification(row, sha)
            if not checks or not run:
                status = "unverified"
            else:
                evidence["run_id"] = run
        evidence.update(implementation=code, tests=checks, changes=changes)
    elif status == "required_missing" and not remaining:
        errors.add("scope_remaining_unconfirmed")
    versions = {label.removeprefix("v") for label in labels
                if git.VERSION.fullmatch(label.removeprefix("v"))}
    if status != "deferred":
        if versions - {version}:
            errors.add("scope_target_conflict")
        elif not (versions or "即時適用" in labels or links
                  or any(f"#{number}" in item["refs"] for item in records.values())):
            errors.add("scope_target_unconfirmed")
        if status == "verified" and errors:
            status = waiting
            evidence.pop("run_id", None)
    if status not in ("verified", "deferred"):
        errors.add(f"scope_{status}")
    evidence.update(status=status, classification=STATUSES[status], blockers=sorted(errors))
    return evidence


def _documents(repo, sha, version, files):
    paths = [p for p in files if p in {"README.md", "CHANGELOG.md", "SECURITY.md"}
             or p.endswith(".md") and p.startswith(("docs/guides/", "docs/specs/",
                                                    "docs/roadmap/", f"docs/releases/v{version}/"))]
    docs = {p: data.decode().splitlines() for p, data in git.blobs(repo, sha, paths).items()}
    # Preserve the line numbers and exclude every historical release from evidence.
    current = False
    for i, line in enumerate(docs.get("CHANGELOG.md", [])):
        if line.startswith("## ["):
            current = line.startswith(f"## [{version}]")
        if not current:
            docs["CHANGELOG.md"][i] = ""
    return docs


def _claim_lines(repo, base, documents, changed):
    """Collect review targets without repeating unchanged passages from older guides."""
    guides = {p for p in documents.keys() & changed if p.startswith(("docs/guides/", "docs/specs/"))
              or p == "SECURITY.md"}
    previous = git.blobs(repo, base, guides & git.files(repo, base)) if guides else {}
    for path, lines in sorted(documents.items()):
        if path not in guides and path not in {"README.md", "CHANGELOG.md"} and not path.startswith("docs/releases/"):
            continue
        old = Counter(previous.get(path, b"").decode().splitlines())
        for n, line in enumerate(lines, 1):
            if old[line]:
                old[line] -= 1
                continue
            for topic, pattern in TOPICS.items():
                if pattern.search(line) and _PATH.fullmatch(path):
                    yield topic, f"{path}#L{n}"


def _claims(rows, targets, *, sha, records, documents, sources, tests, blockers):
    reviewed = []
    if not isinstance(rows, list):
        rows = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(topic := row.get("topic"), str) or topic not in TOPICS:
            blockers.add("scope_invalid_claim")
            continue
        docs = row.get("documents")
        code = _paths(row, "implementation", sources)
        checks = _paths(row, "tests", tests)
        if (row.get("candidate_sha") != sha or not code or not checks
                or not isinstance(docs, list) or not docs
                or not all(TOPICS[topic].search(_document(ref, documents))
                           and not ref.startswith("docs/roadmap/") for ref in docs)):
            blockers.add("scope_claim_references_unconfirmed")
            continue
        if row.get("matches") is not True:
            blockers.add("scope_claim_mismatch" if row.get("matches") is False else "scope_claim_review_pending")
            continue
        reviewed.append({"topic": topic, "documents": sorted(set(docs)),
                         "implementation": code, "tests": checks})
    text = "\n".join(item[key] for item in records.values() for key in ("title", "summary", "upgrade"))
    needed = {key for key, pattern in TOPICS.items() if pattern.search(text)}
    covered = {(item["topic"], ref) for item in reviewed for ref in item["documents"]}
    outstanding = sorted(set(targets) - covered)
    pending = needed - {item["topic"] for item in reviewed}
    pending.update(topic for topic, _ in outstanding)
    if not reviewed or pending:
        blockers.add("scope_claim_review_pending")
    return {"reviewed": reviewed, "pending_topics": sorted(pending),
            "pending_references": [{"topic": key, "document": ref} for key, ref in outstanding]}


def check_scope(repo: Path, version: str, candidate_sha: str, facts: dict) -> dict:
    """照合対象は対象版の全 Issue・PR。目視記録と GitHub の読取結果は呼出元から受け取る。"""
    if not isinstance(facts, dict):
        facts = {}
    blockers = set()
    if facts.get("complete") is not True:
        blockers.add("scope_inventory_incomplete")
    issues = _index(facts.get("issues"), blockers)
    pulls = _index(facts.get("pulls"), blockers)
    reviews = _index(facts.get("reviews", []), blockers)
    if issues.keys() & pulls.keys() or reviews.keys() - issues.keys() or any(
            "pull_request" in row for row in issues.values()):
        blockers.add("scope_inventory_mismatch")
    sha, base = candidate_sha, facts.get("base_sha")
    if not (isinstance(version, str) and len(version) <= 32 and git.VERSION.fullmatch(version)
            and isinstance(sha, str) and git.SHA.fullmatch(sha)):
        return {"ok": False, "blockers": ["scope_candidate_unverified"]}
    try:
        git.commit(repo, sha)
        files = git.files(repo, sha)
        included, linked = _pull_links(repo, sha, pulls, issues, blockers)
        records, total = _changes(repo, version, sha, files, issues, included, blockers)
        documents = _documents(repo, sha, version, files)
    except ValueError:
        return {"ok": False, "blockers": ["scope_candidate_unverified"]}
    missing_pulls = []
    try:
        if (not isinstance(base, str) or not git.SHA.fullmatch(base)
                or base == sha or not git.is_ancestor(repo, git.commit(repo, base), sha)):
            raise ValueError
        changed = git.changed(repo, base, sha)
        required = _historical_pulls(repo, base, sha, facts.get("historical_references", []), issues, pulls, blockers)
        missing_pulls = sorted(required - included)
        if missing_pulls:
            blockers.add("scope_historical_pull_missing")
        if not included and not issues and changed:
            blockers.add("scope_inventory_empty")
    except ValueError:
        blockers.add("scope_base_unverified")
        changed = set()
    tree = git.tree(repo, sha)
    sources = {p for p in files if _SOURCE.fullmatch(p) and tree[p][2]}
    tests = {p for p in files if _TEST.fullmatch(p) and tree[p][2]}
    if not records and sources & changed:
        blockers.add("scope_changes_missing")
    evidence = dict(sha=sha, sources=sources, tests=tests, records=records, documents=documents)
    results = [_issue(issues[n], reviews.get(n, {}), linked.get(n, {}),
                      version=version, changed=changed, **evidence) for n in sorted(issues)]
    for result in results:
        blockers.update(result["blockers"])
    try:
        targets = list(_claim_lines(repo, base, documents, changed))
    except ValueError:
        blockers.add("scope_claim_sources_unverified")
        targets = []
    claims = _claims(facts.get("claims"), targets, blockers=blockers, **evidence)
    return {
        "ok": not blockers, "blockers": sorted(blockers), "issues": results,
        "counts": {s: sum(i["status"] == s for i in results) for s in STATUSES},
        "pulls": sorted(included), "missing_pulls": missing_pulls,
        "changes": {"total": total, "resolved": len(records)},
        "claims": claims,
    }
