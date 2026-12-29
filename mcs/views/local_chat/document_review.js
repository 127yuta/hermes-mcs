"use strict";
// Keep the review beside the confirmed version. Nothing here is part of the printed paper or a saved draft.
const documentReview = (() => {
  const labels = {party: "宛先・患者", source_changed: "元の記録", drug: "薬の名前",
    amount: "規格・用量・日数", date: "日付・曜日", required: "報告の記録"};
  const failed = "出力前の点検を読み込めませんでした。";
  const changed = "確認中に内容が変わりました。出力していません。";

  const validDigest = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
  const failure = (error, fallback) => error?.code === "evidence_missing" ?
    "この版は共有できません。元の記録と引用の共有範囲を確認してください。" : fallback;

  async function stillCurrent(versions, checks) {
    // The server binds the edition, header, recipient, evidence and checked issues in one snapshot.
    const bundle = versions.map(v => v.document_id + "." + v.confirmed_version).join(",");
    const {digests} = await api("hc/document-review", {bundle});
    return Array.isArray(digests) && digests.length === versions.length &&
      versions.every((_, i) => validDigest(digests[i]) && digests[i] === checks[i]);
  }

  async function readCheck(version, read = api, target = {confirmed_version: version.confirmed_version}) {
    const result = await read("hc/document-review", {id: version.document_id, ...target});
    if (!validDigest(result?.digest) || !Array.isArray(result.issues) || !Array.isArray(result.notices) ||
        result.issues.some(issue => !Object.hasOwn(labels, issue.kind) || typeof issue.found !== "string" ||
          (issue.kind === "required" && (!issue.row || !Array.isArray(issue.choices) || !issue.choices.length)))) {
      throw new Error(failed);
    }
    return result;
  }

  function excerpt(record, issue) {
    const {start, end, found} = issue, value = record.values?.[issue.item];
    const mark = el("mark", found || "未記入");
    if (typeof value !== "string" || !Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start) return [mark];
    // Python counts Unicode code points. UTF-16 offsets would move the mark after an emoji.
    const chars = [...value];
    if (end > chars.length || chars.slice(start, end).join("") !== found) return [mark];
    const before = chars.slice(0, start).join("").split(/\r\n?|\n/);
    const after = chars.slice(end).join("").split(/[\r\n]/, 1)[0];
    const left = [...before.at(-1)], right = [...after];
    return [el("span", before.length + "行目　" + (left.length > 36 ? "…" : "") + left.slice(-36).join("")),
      mark, el("span", right.slice(0, 36).join("") + (right.length > 36 ? "…" : ""))];
  }

  function sources(record, current, removals) {
    const mod = hc.moduleForKind(record.kind);
    return mod?.reviewImpactPanel?.(record, current, removals) || [];
  }

  // A review can report a changed source in a successful response, without changing the document version.
  function checkSource(result, onReadError) {
    if (result.issues.some(issue => issue.kind === "source_changed")) onReadError?.({code: "source_changed"});
  }

  function draft(record, here, removals, {intent = () => documentIntent(record.patient_id), onReadError} = {}) {
    const panel = el("div", null, "document-checks", {"aria-live": "polite"});
    const actor = hc.actor;
    const current = () => panel.isConnected && here() && actor === hc.actor;
    async function refresh() {
      const active = intent();
      try {
        const result = await readCheck(record, api, {expected_version: record.version});
        if (!current() || !active.sameScreen()) return;
        checkSource(result, onReadError);
        if (!active()) return;
        panel.replaceChildren();
        if (result.issues.length) panel.append(el("details", null, "",
          el("summary", "保存した下書きの照合の指摘 " + result.issues.length + "件"), ...findings(record, result)));
        panel.append(...notes(result), ...sources(record, current, removals));
      } catch (error) {
        if (!current() || !active.sameScreen() || onReadError?.(error) || !active()) return;
        panel.replaceChildren(readProblem("下書きの照合結果を読み込めませんでした。", null, refresh));
      }
    }
    refresh();
    return panel;
  }

  function details(version, result, answers = null, panel = null) {
    return [...findings(version, result, answers, panel), ...notes(result)];
  }

  function notes(result) {
    const nodes = result.notices.map(note => el("p", note, "hc-quiet"));
    if (result.unread_dates) nodes.push(el("p", `読み取れなかった日付が${result.unread_dates}件あります。`, "hc-quiet"));
    return nodes;
  }

  function findings(version, result, answers = null, panel = null) {
    const nodes = [];
    for (const [kind, label] of Object.entries(labels)) {
      const issues = result.issues.filter(issue => issue.kind === kind);
      if (!issues.length) continue;
      const group = el("section", null, "document-check", el("strong", label));
      for (const issue of issues) {
        if (kind === "required") {
          const items = issue.missing_items ?? [issue.item];
          const fields = version.form?.filter(entry => items.includes(entry.item) && entry.label && entry.paper !== "none") || [];
          // A missing-items message already names each blank. The answer still belongs to the row.
          const prefix = !issue.missing_items && fields.length ? fields[0].label + "　" : "";
          group.append(el("p", prefix + issue.found));
          if (answers) {
            const select = el("select", null, "", {required: true}, el("option", "回答を選ぶ", "", {value: ""}),
              issue.choices.map(([value, text]) => el("option", text, "", {value})));
            group.append(reviewField(issue.against, select));
            answers.push({input: select, row: issue.row});
          } else {
            group.append(el("p", issue.against, "hc-quiet"));
            if (!documentFinal(version)) continue;
            const links = panel && documentKinds[version.kind]?.workspace?.recipientLinks?.(panel, version, issue);
            if (links) group.append(links);
            for (const field of fields) {
              group.append(el("details", null, "output-breakdown", el("summary", "確定版の「" + field.label + "」を見る"),
                el("p", documentValueText(field, version.values?.[field.item], version), "document-value")));
            }
          }
        } else if (kind === "source_changed") group.append(el("p", issue.found));
        else {
          const field = version.form?.find(entry => entry.item === issue.item);
          const comparison = kind === "party" ? issue.against : "台帳　" + issue.against;
          group.append(el("p", null, "output-filters",
            el("span", (field?.label || label) + "の文面　", "", ...excerpt(version, issue)),
            el("span", comparison, "hc-quiet")));
        }
      }
      if (answers && kind !== "required") {
        const input = el("input", null, "", {type: "checkbox", required: true});
        group.append(el("label", null, "review-reason document-check-mark", el("span", label + "を確かめました"), input));
        answers.push({input, kind});
      }
      nodes.push(group);
    }
    return nodes;
  }

  function single(record, action, print, readVersion, onReadError) {
    const panel = el("div", null, "document-checks", {"aria-live": "polite"});
    action.box.append(panel);
    const reads = sectionRuntime({generation: 0}, "generation");
    async function refresh(version) {
      const active = documentIntent(record.patient_id);
      const same = () => panel.isConnected && active.sameScreen();
      const {current} = reads.begin(same);
      try {
        if (!version) {
          version = await readVersion();
          if (!current() || !active()) return null;
          if (!version) throw new Error(failed);
        }
        const result = await readCheck(version);
        if (same()) checkSource(result, onReadError);
        if (!current() || !active()) return null;
        const nodes = details(version, result, null, panel);
        if (result.issues.length) nodes.unshift(el("h5", `確定 第${version.confirmed_version}版を確かめてください`));
        panel.replaceChildren(...nodes, ...sources(version, current));
        return result;
      } catch (error) {
        // readVersion reports its own errors. Only the check of an obtained version is ours.
        if (version && same() && onReadError?.(error)) return null;
        if (current() && active()) {
          panel.replaceChildren(readProblem(failure(error, failed), null, () => refresh(version)));
        }
        return null;
      }
    }
    // A correction holds draft values. Its excerpts must come from the same confirmed version as the issues.
    refresh(record.status === "correcting" ? null : record);
    const prepare = async (version, makeRequest) => {
      const result = await refresh(version);
      if (!result) return {notice: "出力していません。点検結果の表示を更新してください。"};
      const request = makeRequest(result.digest);
      request.cancelFocus = print;
      request.onReviewChanged = async () => {
        await refresh();  // a newer confirmed version may be what was refused
        return changed;
      };
      return withChecks(version, result, request);
    };
    return {prepare, refresh};
  }

  // Bind the displayed check even when it found no differences. A later change still invalidates the preview.
  function withChecks(version, result, request) {
    const answers = [];
    const controls = details(version, result, answers);
    const body = {...request.body, expected_check: result.digest};
    const review = {...request.review, controls: [...controls, ...request.review.controls]};
    if (!result.issues.length) return {...request, body, review};
    request.body = checked => ({...body, checked});
    request.review = {...review, title: "出力の前に確かめてください", accept: "確かめて印刷へ",
      collect(problems) {
        const missing = answers.filter(({input, row}) => row ? !input.value : !input.checked);
        if (problems.show(missing.map(({input, row}) => ({input, text: row ? "回答を選んでください。" : "確かめた項目に印を付けてください。"})))) return null;
        return {kinds: answers.filter(a => a.kind).map(a => a.kind),
          rows: Object.fromEntries(answers.filter(a => a.row).map(a => [a.row, a.input.value]))};
      }};
    return request;
  }

  // These rows have no editable text. Match by visit, not by position or any other visit on the same day.
  async function schedule(shown, panel, request, read = api) {
    const {month, recipient_type, recipient_id, scope} = request.body;
    const current = careScopeGuard();
    if (scope !== hc.scope) return {notice: WRITE_GUARD_MOVED, stale: true};
    const fresh = await read("hc/recipient-schedule", scopeParams({month, recipient_type, recipient_id, preview: "1"}));
    if (!panel.isConnected || !current()) return {notice: WRITE_GUARD_MOVED, stale: true};
    if (fresh.partial || !fresh.recipient?.active || !fresh.revision || !Array.isArray(fresh.schedule)) {
      return {notice: "予定表の相手と閲覧範囲を確かめてください。発行していません。", stale: true};
    }
    const issues = [];
    if (shown.recipient.name !== fresh.recipient.name) {
      issues.push({kind: "party", found: shown.recipient.name, against: "台帳の宛先　" + fresh.recipient.name});
    }
    const visits = new Map(fresh.schedule.map(row => [row.visit_id, row]));
    shown.schedule.forEach((row, i) => {
      const now = visits.get(row.visit_id);
      if (!now || row.date !== now.date || row.cancelled !== now.cancelled || row.time_band !== now.time_band) {
        issues.push({kind: "date", found: (i + 1) + "行目　" + dayLabel(row.date) + " " + row.time_band,
          against: now ? dayLabel(now.date) + " " + now.time_band : "この月の予定に見つかりません。"});
      }
      if (now && row.resident !== now.resident) {
        issues.push({kind: "party", found: (i + 1) + "行目　" + row.resident, against: "台帳の患者　" + now.resident});
      }
    });
    if (!issues.length && fresh.revision === shown.revision) return request;
    panel.replaceChildren(...details({}, {issues, notices: []}));
    return {notice: "予定表の記録が変わりました。発行していません。画面を更新してください。", stale: true};
  }

  async function bundle(versions, read, print, prepare, onReadError) {
    const describe = v => [documentPaperTitle(v), documentRecipientText(v.header?.recipient), `文書 ${v.document_id}`].filter(Boolean).join(" ・ ");
    const active = documentIntent(versions[0].patient_id);
    const current = () => print.isConnected && active.sameScreen();
    async function partition() {
      // One failed read must not hide a later refusal of another document in the same bundle.
      const results = await Promise.all(versions.map(async version => {
        try {
          const result = await readCheck(version, read);
          if (current()) checkSource(result, onReadError);
          return result;
        } catch (error) {
          if (current()) onReadError?.(error);
          throw error;
        }
      }));
      const keep = [], separate = [], checks = [];
      versions.forEach((v, i) => {
        if (results[i].issues.length) separate.push(v);
        else {keep.push(v); checks.push(results[i].digest);}
      });
      return {keep, separate, checks};
    }
    const retry = failed + "もう一度まとめて印刷のボタンを押してください。";
    const explain = rows => "次の文書は1件ずつ開いて確かめてください。" + rows.map(describe).join("、");
    let selection;
    try {selection = await partition();} catch (error) {return {notice: failure(error, retry)};}
    if (!print.isConnected || !active()) return {notice: WRITE_GUARD_MOVED, stale: true};
    const {keep, separate} = selection;
    if (!keep.length) return {notice: explain(separate)};
    const request = prepare(keep, selection.checks);
    request.cancelFocus = print;
    if (separate.length) {
      request.review.title = `個別に確かめる${separate.length}件を外して印刷しますか`;
      request.review.fields.push(["今回印刷しない文書", explain(separate)]);
      request.review.accept = `残り${keep.length}件を記録して印刷画面へ`;
    }
    request.onReviewChanged = async () => {
      try {
        const fresh = await partition();
        if (!print.isConnected || !active()) return WRITE_GUARD_MOVED;
        return changed + (fresh.separate.length ? explain(fresh.separate) : "文書の表示を更新してください。");
      } catch (error) {return changed + failure(error, retry);}
    };
    return request;
  }
  return {single, bundle, readCheck, stillCurrent, failure, details, draft, schedule, withChecks};
})();
