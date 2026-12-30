"use strict";
const assert = require("node:assert/strict");
const {button, content, document, listeners, sandbox, settle, StubEvent} = require("./runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("./rx_support");

function comparison(status) {
  const comparable = status !== "uncomparable";
  const axes = Object.fromEntries(["packaging", "dates", "current_quantity", "old_packet_impact"].map(key => [key, {status}]));
  return {ok: true, data: {status, comparable, revision_changed: status === "changed",
    targets: comparable ? {4: {target_id: 4, status, axes}} : {}}};
}

async function checkSplitReturn() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord({lines: rxPreviousRecord().lines.slice(0, 2), rp_numbers: [1, 1], mixes: []});
  const form = h.run("rxForm")(1, rx, () => assert.fail("return must not save"));
  try {
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const grid = form.grid, [a, b] = grid.rows();
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    // B moves to the first row. The answer still belongs to A (original ordinal 1, stored position 4).
    const split = {inquiry_id: 14, expected_version: 5, days_by_line: [{position: 1, days: 21}]};
    const plan = {lines: [rx.lines[1], {...rx.lines[0], days: 21, ended_on: null, rp_no: 2}],
      trace: [{old_line: 2, line_no: 1, rp_no: 1}, {old_line: 1, line_no: 2, rp_no: 2}]};
    const evidence = grid.splitEvidence = h.run("residualSplitEvidence")(form, rx);
    const route = "pharmacy/prescription.recheck";
    const separate = async () => {
      h.writes[route] = () => ({ok: true, data: {status: "captured", recheck_id: "S".repeat(32)}});
      assert.ok(await evidence.capture({positions: [4, 8], revision: "c".repeat(64)}, split, "疑義照会14・第5版", () => true,
        () => grid.applyRpSplit(plan, split, grid.rpOf(a), a.inputs.amount, "疑義照会14")));
    };
    await separate();
    assert.equal(grid.rpOf(a).inputs.days.value, "21");
    assert.equal(grid.rpOf(b).inputs.days.value, "28");

    const guide = form.querySelector(".rx-entry-return"), back = button(guide, "編集に戻る");
    const notice = form.querySelector(".rx-evidence-status");
    const resume = () => {form.entryVisibility(true); return form.entryVisibility(false);};
    // A successful check still allows an unfinished product search. If the check
    // fails, the partially entered name cannot identify an independent drug.
    const name = b.inputs.drug_name;
    name.focus();
    h.type(form, "見本錠B編集中", name);
    assert.ok(b.editingProduct);
    for (const [status, composing] of [["unchanged", false], ["unchanged", true], ["changed", true], ["uncomparable", false]]) {
      name.focus();
      name.setSelectionRange(1, 4);
      if (composing) form.listeners.compositionstart({target: name});
      const approval = form.entryResume.approval();
      h.writes[route] = () => comparison(status);
      await resume();
      assert.equal(guide.hidden, status !== "unchanged");
      assert.equal(approval.current(), status === "unchanged");
      assert.equal(notice.hidden, status === "unchanged");
      assert.ok(document.activeElement === name && (form.rxComposing === name) === composing);
      if (composing) form.listeners.compositionend({target: name});
      if (status === "unchanged") {
        document.activeElement = document.body;
        name.setSelectionRange(0, 0);
        back.click();
        assert.ok(document.activeElement === name);
        assert.deepEqual([name.value, name.selectionStart, name.selectionEnd], ["見本錠B編集中", 1, 4]);
      }
    }
    button(b, "元の薬に戻す").click();
    assert.equal(name.value, rx.lines[1].drug_name);

    const control = name => grid.instructionPanel.querySelector(`[name="ix_${name}"]`);
    const openMemo = () => {
      grid.openInstruction("processing", b);
      control("status").value = "confirmed";
      control("status").onchange();
      control("proc_method").value = "crush";
      control("proc_method").onchange?.();
      return h.type(form, "合成の加工メモ", control("proc_note"));
    };
    const memo = openMemo();
    const leaveField = () => {document.activeElement = document.body; memo.setSelectionRange(0, 0);};
    const state = JSON.stringify(grid.collect());
    for (const status of ["unchanged", "changed", "uncomparable"]) {
      memo.focus();
      memo.setSelectionRange(1, 4);
      form.listeners.compositionstart({target: memo});
      const approval = form.entryResume.approval();
      h.writes[route] = () => comparison(status);
      await resume();
      assert.equal(approval.current(), status === "unchanged");
      assert.equal(notice.hidden, status === "unchanged");
      if (!notice.hidden) assert.match(content(notice), status === "changed" ? /回答・反映先に変更/ : /比較できません/);
      assert.ok(!guide.hidden && !back.hidden);
      assert.match(content(guide), /剤1・1薬目　加工の入力途中（未反映）/);
      assert.ok(form.rxComposing === memo && document.activeElement === memo);
      h.press(form, "Enter", {isComposing: true, keyCode: 229});
      form.listeners.compositionend({target: memo});
      leaveField();
      back.click();
      assert.ok(document.activeElement === memo && guide.hidden);
      assert.deepEqual([memo.value, memo.selectionStart, memo.selectionEnd], ["合成の加工メモ", 1, 4]);
      assert.equal(control("proc_method").value, "crush");
      assert.equal(JSON.stringify(grid.collect()), state);
    }

    // A browser scrolls the composing memo into view on blur. Only the validated
    // click may focus the link and end composition, never the press or release.
    memo.focus();
    form.listeners.compositionstart({target: memo});
    h.writes[route] = () => comparison("changed");
    await resume();
    const jump = notice.querySelector("button"), days = grid.rpOf(a).inputs.days;
    const drug = () => form.querySelector(".rx-evidence-drug");
    days.setAttribute("aria-describedby", "existing-note");
    const pointer = (type, pointerId) => Object.assign(new StubEvent(type, {bubbles: true, cancelable: true}),
      {button: 0, pointerId, pointerType: "touch"});
    const composing = () => assert.ok(document.activeElement === memo && form.rxComposing === memo);
    assert.equal(jump.dispatchEvent(pointer("pointerdown", 1)), false);
    listeners.pointercancel.at(-1)(pointer("pointercancel", 1));
    composing();
    for (const [key, value] of [["patient", 2], ["readOnly", true]]) {
      const original = h.model[key];
      assert.equal(jump.dispatchEvent(pointer("pointerdown", 2)), false);
      h.model[key] = value;
      listeners.pointerup.at(-1)(pointer("pointerup", 2));
      jump.click();
      composing();
      assert.ok(!drug());
      h.model[key] = original;
    }
    const focus = jump.focus;
    jump.focus = function() {
      composing();
      form.listeners.compositionend({target: memo});
      focus.call(this);
    };
    assert.equal(jump.dispatchEvent(pointer("pointerdown", 3)), false);
    listeners.pointerup.at(-1)(pointer("pointerup", 3));
    composing();
    jump.click();
    jump.focus = focus;
    assert.ok(document.activeElement === days && !form.rxComposing);
    assert.deepEqual([memo.value, memo.selectionStart, memo.selectionEnd], ["合成の加工メモ", 1, 4]);
    assert.equal(JSON.stringify(grid.collect()), state);
    const heading = grid.rpOf(a).head;
    assert.equal(heading.getAttribute("aria-label"), "剤2・1薬の要約");
    assert.equal(heading.scrollOptions?.block, "nearest", "include the Rp above the days field at high zoom");
    assert.equal(days.scrollOptions?.block, "nearest");
    assert.ok(heading.contains(drug()));
    assert.equal(content(drug()), rx.lines[0].drug_name);
    assert.equal(days.getAttribute("aria-describedby"), "existing-note " + drug().id);
    assert.ok(!grid.rpOf(b).head.querySelector(".rx-evidence-drug"));
    button(heading, "照合結果に戻る").click();
    assert.ok(document.activeElement === jump);
    assert.ok(!drug());
    assert.equal(days.getAttribute("aria-describedby"), "existing-note");
    assert.equal(jump.dispatchEvent(pointer("pointerdown", 4)), true);
    listeners.pointercancel.at(-1)(pointer("pointercancel", 4));
    jump.click();
    assert.equal(content(drug()), rx.lines[0].drug_name);
    assert.ok(drug().nextElementSibling === button(heading, "照合結果に戻る"));
    const recheck = evidence.compare(false);
    assert.ok(!drug() && button(heading, "照合結果に戻る").hidden);
    assert.equal(days.getAttribute("aria-describedby"), "existing-note");
    await recheck;
    jump.click();
    assert.ok(!drug(), "a replaced link cannot label the days field again");
    memo.focus();

    // A later interruption owns the comparison. A stale reply cannot hide its warning or revive the old cursor.
    let finish;
    h.writes[route] = () => new Promise(resolve => {finish = resolve;});
    const old = resume();
    await settle();
    assert.equal(typeof finish, "function");
    h.writes[route] = () => comparison("changed");
    leaveField();
    await resume();
    finish(comparison("unchanged"));
    await old;
    await settle();
    assert.match(content(notice), /回答・反映先に変更/);
    assert.ok(!guide.hidden && document.activeElement === document.body);
    const targets = grid.instructionPanel.querySelectorAll('[name="ix_target"]');
    targets[1].checked = true;
    back.click();
    assert.ok(guide.hidden && document.activeElement === document.body);
    memo.focus();
    await resume();
    assert.ok(guide.hidden, "the selection now includes the drug whose answer changed");
    targets[1].checked = false;

    const scopeChanges = [[h.model, "patient", 2], [h.model, "actor", 2], [h.model, "readOnly", true],
      [h.model.meta, "write_level", "nonclinical_write"], [rx, "version", 4]];
    for (const [owner, key, changed] of [...scopeChanges, [b.dataset, "key", "replacement"]]) {
      const original = owner[key];
      memo.focus();
      await resume();
      assert.ok(!guide.hidden, key);
      leaveField();
      owner[key] = changed;
      back.click();
      assert.ok(guide.hidden && document.activeElement === document.body, key);
      owner[key] = original;
    }
    // Finish the exercise without applying the draft instruction. The normal
    // confirmation still cannot save a split with an unverifiable answer.
    assert.equal(h.reviews.length, 0);
    assert.equal(memo.value, "合成の加工メモ");
    assert.equal(grid.instructions.length, 0);
    button(grid.instructionPanel, "やめる").click();
    h.writes[route] = () => comparison("uncomparable");
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.match(content(notice), /保存前の照合.*比較できません/);

    // A reception edit during the check discards the handle. Neither a late
    // success nor a subsequent interruption can restore that answer.
    button(form, "受付・処方元").click();
    const received = form.querySelector('[name="received_at"]');
    assert.equal(received.value, "2026-11-19T10:00");
    const rechecks = () => h.posts.filter(([path]) => path.endsWith(route)).map(([, body]) => body.action);
    received.focus();
    let resolveComparison;
    h.writes[route] = body => body.action === "compare" ? new Promise(resolve => {resolveComparison = resolve;}) :
      {ok: true, data: {status: "discarded"}};
    const checking = form.entryResume.approval();
    const pending = resume();
    await settle();
    const previous = rechecks();
    assert.equal(previous.at(-1), "compare");
    h.type(form, "2026-11-19T10:10", received);
    assert.deepEqual(rechecks(), [...previous, "discard"]);
    assert.ok(!notice.hidden && !notice.querySelector("button"));
    assert.match(content(notice), /中断後の照合.*比較できません/);
    resolveComparison(comparison("unchanged"));
    await pending;
    assert.ok(!checking.current() && guide.hidden && !notice.hidden);
    assert.match(content(notice), /中断後の照合.*比較できません/);
    assert.equal(received.value, "2026-11-19T10:10");
    button(form, "処方内容").click();
    const next = openMemo();
    next.focus();
    next.setSelectionRange(1, 4);
    form.listeners.compositionstart({target: next});
    const approval = form.entryResume.approval();
    await resume();
    assert.ok(!approval.current() && !guide.hidden && !back.hidden);
    assert.ok(!notice.hidden && !notice.querySelector("button"));
    assert.match(content(notice), /中断後の照合.*比較できません/);
    assert.doesNotMatch(content(notice), /疑義照会14|分離時/);
    assert.ok(form.rxComposing === next && document.activeElement === next);
    form.listeners.compositionend({target: next});
    document.activeElement = document.body;
    next.setSelectionRange(0, 0);
    back.click();
    assert.ok(document.activeElement === next);
    assert.deepEqual([next.value, next.selectionStart, next.selectionEnd], ["合成の加工メモ", 1, 4]);
    assert.equal(control("proc_method").value, "crush");
    button(grid.instructionPanel, "やめる").click();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 2);
    assert.match(content(notice), /保存前の照合.*比較できません/);
    assert.deepEqual(rechecks(), [...previous, "discard"]);

    // Restoring the reception allows undo, but cannot recover the discarded handle.
    button(form, "処方内容").click();
    const undo = button(form, "剤の分離を戻す"), bar = grid.history.bar;
    const reason = /受付日時が変わったため.*受付・処方元.*分離時の日時/;
    for (const [owner, key, changed] of scopeChanges) {
      const original = owner[key];
      owner[key] = changed;
      undo.click();
      assert.doesNotMatch(content(bar), reason);
      assert.equal(grid.rpSplit, split);
      owner[key] = original;
    }
    undo.click();
    undo.click();
    assert.match(content(bar), reason);
    assert.equal(content(bar).match(/受付日時が変わったため/g).length, 1);
    assert.equal(grid.rpSplit, split);
    assert.equal(received.value, "2026-11-19T10:10");
    assert.match(content(notice), /保存前の照合.*比較できません/);
    button(form, "受付・処方元").click();
    h.type(form, rx.received_at, received);
    assert.doesNotMatch(content(bar), reason);
    button(form, "処方内容").click();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 3);
    assert.match(content(notice), /保存前の照合.*比較できません/);
    const message = form.querySelectorAll(".state-note").find(field => /照会の回答か訂正元/.test(content(field)));
    assert.ok(message);
    button(form, "処方内容").click();
    undo.click();
    assert.ok(!grid.rpSplit && grid.rpOf(a) === grid.rpOf(b));
    assert.equal(grid.rpOf(a).inputs.days.value, "28");
    assert.ok(notice.hidden && !content(notice) && !content(message));
    const note = h.type(form, "合成の追記", form.querySelector('[name="note"]'));
    assert.ok(notice.hidden && !content(notice));
    assert.deepEqual(rechecks(), [...previous, "discard"]);

    h.type(form, rx.note, note);
    for (const [owner, key, changed] of [...scopeChanges, [a.dataset, "key", "replacement"], [a, "loadedPosition", 2],
      [a.inputs.drug_name, "value", rx.lines[1].drug_name], [a.inputs.drug_code, "value", rx.lines[1].drug_code],
      [a.inputs.code_system, "value", ""]]) {
      await separate();
      h.writes[route] = body => body.action === "compare" ? comparison("changed") :
        {ok: true, data: {status: "discarded"}};
      await resume();
      const currentDays = grid.rpOf(a).inputs.days, prior = owner[key];
      notice.querySelector("button").click();
      assert.equal(content(drug()), rx.lines[0].drug_name);
      owner[key] = changed;
      evidence.refresh();
      assert.ok(!drug() && !currentDays.getAttribute("aria-describedby"), key);
      assert.ok(!notice.querySelector("button") || notice.querySelector("button").disabled, key);
      owner[key] = prior;
      evidence.refresh();
      if (scopeChanges.some(([object, field]) => owner === object && key === field)) {
        assert.ok(!notice.querySelector("button"), key);
      } else assert.ok(!notice.querySelector("button").disabled, key);
      button(form, "剤の分離を戻す").click();
      assert.ok(!grid.rpSplit);
    }
    // A finished check still owns its warning. Changing the reception invalidates
    // the answer, and restoring the time cannot restore its link or approval.
    for (const [status, saving] of [["changed", false], ["uncomparable", false], ["changed", true]]) {
      await separate();
      h.writes[route] = body => body.action === "compare" ? comparison(status) :
        {ok: true, data: {status: "discarded"}};
      if (saving) await form.onsubmit({preventDefault() {}});
      else await resume();
      await settle();
      const oldJump = notice.querySelector("button"), context = saving ? "保存前の照合" : "中断後の照合";
      assert.equal(Boolean(oldJump), status === "changed");
      assert.ok(!notice.hidden && content(notice).includes(context));
      const calls = rechecks(), reviews = h.reviews.length;
      button(form, "受付・処方元").click();
      received.focus();
      for (const time of ["2026-11-19T10:10", rx.received_at]) {
        h.type(form, time, received);
        assert.ok(grid.rpSplit && !notice.hidden && content(notice).includes(context));
        assert.match(content(notice), /回答を比較できません/);
        assert.doesNotMatch(content(notice), /疑義照会14|分離時/);
        assert.ok(!notice.querySelector("button"));
        oldJump?.click();
        assert.ok(document.activeElement === received);
      }
      button(form, "処方内容").click();
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.match(content(notice), /保存前の照合.*比較できません/);
      assert.equal(h.reviews.length, reviews + 1);
      assert.deepEqual(rechecks(), [...calls, "discard"]);
      button(form, "処方内容").click();
      button(form, "剤の分離を戻す").click();
      assert.ok(!grid.rpSplit && notice.hidden && !content(notice));
    }

    // A late answer after undo cannot replace an unrelated error.
    await separate();
    let late;
    h.writes[route] = body => body.action === "compare" ? new Promise(resolve => {late = resolve;}) :
      {ok: true, data: {status: "discarded"}};
    const reading = resume();
    await settle();
    message.textContent = "入力欄を確認してください。";
    button(form, "剤の分離を戻す").click();
    assert.ok(!grid.rpSplit && notice.hidden);
    late(comparison("changed"));
    await reading;
    assert.equal(content(message), "入力欄を確認してください。");
    assert.ok(notice.hidden && !content(notice));

    // The form hides empty days for PRN, but keeps a conflicting entry editable.
    await separate();
    h.writes[route] = body => body.action === "compare" ? comparison("changed") :
      {ok: true, data: {status: "discarded"}};
    await resume();
    const rp = grid.rpOf(a), {days: count, form: kind} = rp.inputs;
    const link = () => notice.querySelector("button");
    const orig = kind.value;
    h.type(form, "21", count);
    link().click();
    assert.ok(document.activeElement === count && drug());
    {
      // The delayed comparison inserts its message above the focused days.
      const {scroller, readingEdge} = sandbox, panel = {scrollTop: 0, clientHeight: 700};
      const summary = form.querySelector(".rx-entry-summary"), port = grid.table.parentElement;
      const append = summary.append, initial = port.scrollTop;
      const height = () => content(summary).includes("照合できません") ? 101 : 0;
      try {
        sandbox.scroller = () => panel;
        sandbox.readingEdge = () => 86;
        // WebKit clamps the inner scroll until pagination realigns the grid.
        port.scrollTop = 391;
        summary.append = (...nodes) => {
          append.call(summary, ...nodes);
          port.scrollTop = 0;
        };
        count.getBoundingClientRect = () => ({top: 608 + height() - panel.scrollTop + 391 - port.scrollTop});
        h.writes["pharmacy/prescription.preview"] = () => {throw new Error("offline");};
        assert.equal(height(), 0);
        h.flush();
        await settle();
        assert.equal(height(), 101);
        assert.equal(port.scrollTop, 0);
        port.scrollTop = 391;
        assert.equal(count.getBoundingClientRect().top, 608);
        assert.ok(document.activeElement === count && drug());
      } finally {
        Object.assign(sandbox, {scroller, readingEdge});
        summary.append = append;
        port.scrollTop = initial;
        delete count.getBoundingClientRect;
        delete h.writes["pharmacy/prescription.preview"];
      }
    }
    h.type(form, "", count);
    kind.focus();
    h.type(form, "2", kind);
    const unavailable = () => {
      assert.ok(count.closest(".rx-days").hidden && link().disabled);
      assert.match(content(link()), /見本錠A.*日数欄なし/);
      assert.ok(!drug() && !count.getAttribute("aria-describedby"));
      assert.ok(button(rp.head, "照合結果に戻る").hidden);
      link().onclick();
      assert.ok(!drug() && document.activeElement !== count);
    };
    unavailable();
    await resume();
    unavailable();
    h.type(form, orig, kind);
    assert.ok(!link().disabled && !drug());
    button(form, "受付・処方元").click();
    evidence.refresh();
    assert.ok(!link().disabled);
    link().click();
    assert.ok(document.activeElement === count && drug());
    h.type(form, "21", count);
    h.type(form, "2", kind);
    assert.ok(!count.closest(".rx-days").hidden && !link().disabled && drug());
    h.type(form, orig, kind);
    button(rp.head, "照合結果に戻る").click();
    assert.ok(document.activeElement === link() && !drug());

    // A link belongs to the checked drug and its days field. Its displayed
    // numbers, unlike its original row identity, follow the current order.
    let original = link();
    const checkNumber = (group, index) => {
      assert.ok(link() === original && !link().disabled);
      assert.equal(content(link()), `剤${group} 薬剤${index} ${rx.lines[0].drug_name}の日数へ`);
      assert.equal(count.getAttribute("aria-label"), `剤${group} 日数`);
    };
    const unmatched = () => {
      assert.ok(original.disabled && !drug() && !count.getAttribute("aria-describedby"));
      assert.equal(content(original), "訂正元の" + rx.lines[0].drug_name + "（反映先を確認）");
      assert.doesNotMatch(content(original), /剤\d|日数へ|日数欄なし/);
      const focused = document.activeElement;
      original.onclick();
      assert.ok(document.activeElement === focused && !drug());
    };
    original.click();
    grid.removeRow(b);
    checkNumber(1, 1);
    assert.ok(drug() && count.getAttribute("aria-describedby") === drug().id);
    button(rp.head, "照合結果に戻る").click();
    assert.ok(document.activeElement === original);
    grid.undo();
    checkNumber(2, 1);
    grid.insertRow(rp, null, a);
    checkNumber(2, 2);
    button(grid.history.bar, "行の操作を戻す").click();
    checkNumber(2, 1);
    grid.moveRow(b, null);
    checkNumber(1, 1);
    button(grid.history.bar, "行の操作を戻す").click();
    checkNumber(2, 1);
    original.click();
    grid.removeRow(a);
    unmatched();
    grid.undo();
    checkNumber(2, 1);
    grid.moveRow(a, null);
    unmatched();
    button(grid.history.bar, "行の操作を戻す").click();
    checkNumber(2, 1);

    original.click();
    const product = a.inputs.drug_name;
    product.focus();
    product.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
    h.type(form, "合成薬の変換中", product);
    product.setSelectionRange(1, 3);
    unmatched();
    assert.ok(form.rxComposing === product && document.activeElement === product);
    assert.deepEqual([product.value, product.selectionStart, product.selectionEnd], ["合成薬の変換中", 1, 3]);
    product.value = rx.lines[0].drug_name;
    product.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
    checkNumber(2, 1);
    h.type(form, "合成の別薬", product);
    assert.ok(a.editingProduct);
    unmatched();
    h.type(form, "", count);
    h.type(form, "2", kind);
    unmatched();
    h.type(form, orig, kind);
    unmatched();
    button(a, "元の薬に戻す").click();
    checkNumber(2, 1);
    original.click();
    assert.ok(document.activeElement === count && content(drug()) === rx.lines[0].drug_name);
    button(rp.head, "照合結果に戻る").click();
    assert.ok(document.activeElement === original && !drug());

    // A comparison can finish while A is temporarily unidentifiable. Cancelling
    // the edit must restore that comparison's own link, without another read.
    for (const edit of ["compose", "remove", "move"]) {
      if (edit === "compose") {
        product.focus();
        product.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
        h.type(form, "合成薬の変換中", product);
        product.setSelectionRange(1, 3);
      } else if (edit === "remove") grid.removeRow(a);
      else grid.moveRow(a, null);
      const stale = original;
      await resume();
      original = link();
      assert.ok(original && original !== stale, edit);
      unmatched();
      const checks = rechecks();
      if (edit === "compose") {
        assert.ok(form.rxComposing === product && document.activeElement === product);
        assert.deepEqual([product.value, product.selectionStart, product.selectionEnd], ["合成薬の変換中", 1, 3]);
        product.value = rx.lines[0].drug_name;
        product.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
      } else if (edit === "remove") grid.undo();
      else button(grid.history.bar, "行の操作を戻す").click();
      checkNumber(2, 1);
      stale.onclick();
      assert.ok(!drug());
      original.click();
      assert.ok(document.activeElement === count && content(drug()) === rx.lines[0].drug_name);
      button(rp.head, "照合結果に戻る").click();
      assert.ok(document.activeElement === original && !drug());
      assert.deepEqual(rechecks(), checks);
    }

    // The validation message and the drug name can arrive and leave in either order.
    const description = () => count.getAttribute("aria-describedby");
    const issue = () => count.closest(".rx-days").querySelector(".field-problem");
    count.setAttribute("aria-describedby", "days-hint");
    h.type(form, "", count);
    await form.onsubmit({preventDefault() {}});
    assert.equal(description(), "days-hint " + issue().id);
    link().click();
    assert.equal(description(), "days-hint " + issue().id + " " + drug().id);
    rp.head.scrollOptions = count.scrollOptions = null;
    h.type(form, "21", count);
    assert.equal(rp.head.scrollOptions?.block, "nearest");
    assert.equal(count.scrollOptions?.block, "nearest");
    assert.equal(description(), "days-hint " + drug().id);
    assert.ok(!issue() && !count.getAttribute("aria-invalid"));
    button(rp.head, "照合結果に戻る").click();
    assert.equal(description(), "days-hint");

    link().click();
    count.scrollOptions = null;
    h.type(form, "", count);
    assert.equal(description(), "days-hint " + drug().id + " " + issue().id);
    assert.equal(issue().scrollOptions?.block, "nearest");
    assert.equal(count.scrollOptions?.block, "nearest");
    assert.ok(document.activeElement === count && drug());
    // Automatic updates and a late comparison must not pull the user back.
    count.scrollOptions = null;
    h.run("rxNotify")(count);
    assert.equal(count.scrollOptions, null);
    h.flush();
    await settle();
    assert.equal(count.scrollOptions, null);
    button(rp.head, "照合結果に戻る").click();
    assert.equal(description(), "days-hint " + issue().id);
    count.focus();
    rp.head.scrollOptions = null;
    h.type(form, "21", count);
    assert.equal(rp.head.scrollOptions, null, "the hidden return button no longer owns this edit");
    assert.equal(description(), "days-hint");
    assert.ok(!issue() && !drug());

    b.inputs.amount.focus();
    h.answers["hc/pharmacy/prescriptions"] = {items: [{...rx, version: 4}]};
    await resume();
    assert.ok(back.hidden && !form.entryResume.ready());
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

module.exports = checkSplitReturn;
