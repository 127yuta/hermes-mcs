"use strict";
// Multi-profession extensibility proof: registers a synthetic second profession ("nursing")
// exclusively via hc.registerModule(...) and verifies that core JS modules (homecare_registry,
// homecare, patient_sheet, visit_run, document_review, document_editor, patient_profile,
// statistics, staff) operate without pharmacy JS loaded and without editing core files.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, document, sandbox, content, button, tick, settle, reply, pharmacyLoaded} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function withSyntheticNursing(body) {
  const run = code => vm.runInContext(code, sandbox);
  const hc = run("hc");
  const saved = {
    modules: {...hc.modules},
    meta: hc.meta,
    actor: hc.actor,
    patient: hc.patient,
    scope: hc.scope,
    officeWide: hc.officeWide,
    resident: hc.resident,
    enabled: hc.enabled,
    readOnly: hc.readOnly,
    todayPlaces: hc.todayPlaces,
    mode: hc.mode,
    view: hc.view,
    csrf: hc.csrf,
    staff: hc.staff,
    deniedCodes: hc.deniedCodes && [...hc.deniedCodes],
    api: sandbox.api,
    patientApi: sandbox.patientApi,
    hcPost: sandbox.hcPost,
    fetch: sandbox.fetch,
    lookups: new Set(run("LOOKUPS")),
    datedOps: new Set(run("DATED_OPS")),
    countsKept: new Set(run("COUNTS_KEPT")),
    legacyModes: {...run("LEGACY_MODE_MAP")},
    errors: {...run("HC_ERRORS")},
    auditReports: {...run("hcAuditOutputs.reports")},
    auditCopies: {...run("hcAuditOutputs.copies")},
    auditFieldsets: {...run("hcAuditOutputs.fieldsets")},
    searchOwners: {...run("hcSearchSourceOwners")},
    contributions: Object.fromEntries(Object.entries(run("hcContributionOwners")).map(([group, owners]) => [group, {...owners}])),
  };
  const host = document.createElement("div");
  document.body.append(host);
  try {
    // Isolate hc.modules completely so even in full mode, NO pharmacy module is present.
    hc.modules = {};
    hc.meta = {
      modules: [{name: "nursing", label: "訪問看護"}],
      qualifications: {"core.nurse": "看護師"},
      roles: {"nursing.primary_nurse": {label: "主担当看護師"}},
      visit_kinds: {"nursing.home_visit": "訪問看護", "core.other": "その他の訪問"},
      visit_purposes: {"core.purpose.check": "状態観察"},
      purpose_labels: {"core.purpose.check": "状態観察"},
      drafters: {"nursing.visit_report": "訪問看護報告書"},
      write_level: "clinical_confirm",
    };
    hc.enabled = true;
    hc.readOnly = false;
    hc.todayPlaces = new Map();
    hc.actor = 1;
    hc.patient = 701;
    hc.scope = "all";
    hc.officeWide = true;
    hc.resident = true;
    hc.csrf = "synthetic-nursing";
    hc.staff = [{staff_id: 1, name: "合成 看護", active: true, qualifications: ["core.nurse"]}];
    return await body({hc, run, host, pharmacy: saved.modules.pharmacy});
  } finally {
    host.remove();
    hc.modules = saved.modules;
    hc.meta = saved.meta;
    hc.actor = saved.actor;
    hc.patient = saved.patient;
    hc.scope = saved.scope;
    hc.officeWide = saved.officeWide;
    hc.resident = saved.resident;
    hc.enabled = saved.enabled;
    hc.readOnly = saved.readOnly;
    hc.todayPlaces = saved.todayPlaces;
    hc.mode = saved.mode;
    hc.view = saved.view;
    hc.csrf = saved.csrf;
    hc.staff = saved.staff;
    hc.deniedCodes = saved.deniedCodes;
    sandbox.api = saved.api;
    sandbox.patientApi = saved.patientApi;
    sandbox.hcPost = saved.hcPost;
    sandbox.fetch = saved.fetch;
    for (const [name, original] of [["LOOKUPS", saved.lookups], ["DATED_OPS", saved.datedOps], ["COUNTS_KEPT", saved.countsKept]]) {
      const set = run(name);
      set.clear();
      for (const item of original) set.add(item);
    }
    for (const [name, original] of [
      ["LEGACY_MODE_MAP", saved.legacyModes],
      ["HC_ERRORS", saved.errors],
      ["hcAuditOutputs.reports", saved.auditReports],
      ["hcAuditOutputs.copies", saved.auditCopies],
      ["hcAuditOutputs.fieldsets", saved.auditFieldsets],
    ]) {
      const target = run(name);
      for (const key of Object.keys(target)) delete target[key];
      Object.assign(target, original);
    }
    for (const [name, original] of [["hcSearchSourceOwners", saved.searchOwners]]) {
      const target = run(name);
      for (const key of Object.keys(target)) delete target[key];
      Object.assign(target, original);
    }
    for (const [group, original] of Object.entries(saved.contributions)) {
      const target = run("hcContributionOwners")[group];
      for (const key of Object.keys(target)) delete target[key];
      Object.assign(target, original);
    }
  }
}

async function checkRegistryAndAuditHooks() {
  await withSyntheticNursing(async ({hc, run}) => {
    const el = sandbox.el;
    hc.registerModule("nursing", {
      label: "訪問看護",
      officeLabel: "訪問看護ステーション",
      errors: {nursing_order_missing: "訪問看護指示書が未登録です。"},
      deniedCodes: ["nursing_order_missing"],
      lookupOps: ["nursing/care.preview"],
      datedOps: ["nursing/report.issue"],
      legacyTabs: {nursing: {screen: "patients"}},
      auditReports: {"nursing.report": "訪問看護報告書"},
      auditCopyFormatters: {nursing_vital: v => `バイタル: ${v}`},
      auditFieldsets: {nursing_plan: [["goal", "看護目標"]]},
    });

    assert.deepEqual(hc.enabledModules().map(m => m.name), ["nursing"]);
    assert.equal(hc.moduleForKind("nursing.home_visit")?.name, "nursing");
    assert.equal(hc.moduleForKind("nursing.visit_report")?.name, "nursing");
    assert.equal(hc.moduleForKind("other.visit"), null);
    assert.equal(hc.visitModules("nursing.home_visit").map(m => m.name).join(","), "nursing");
    assert.equal(hc.visitModules("core.home_visit").map(m => m.name).join(","), "nursing");
    assert.equal(hc.visitModules("care").map(m => m.name).join(","), "nursing");
    assert.equal(hc.visitModules("clinic.home_visit").length, 0);
    assert.equal(hc.visitModules(undefined).length, 0);
    assert.equal(hc.moduleState("nursing"), "enabled");
    assert.equal(hc.moduleState("clinic"), "unloaded");
    const enabledMeta = hc.meta;
    hc.meta = {};
    assert.equal(hc.moduleState("nursing"), "meta_unfetched");
    assert.equal(hc.moduleForKind("nursing.home_visit"), null);
    assert.equal(hc.enabledModules().length, 0);
    hc.meta = {modules: []};
    assert.equal(hc.moduleState("nursing"), "disabled");
    assert.equal(hc.moduleForKind("nursing.home_visit"), null);
    hc.meta = enabledMeta;
    assert.equal(hc.officeLabel(), "訪問看護ステーション");
    assert.equal(run('LOOKUPS.has("nursing/care.preview")'), true);
    assert.equal(run('COUNTS_KEPT.has("nursing/care.preview")'), true);
    assert.equal(run('DATED_OPS.has("nursing/report.issue")'), true);
    assert.equal(run('COUNTS_KEPT.has("nursing/report.issue")'), true);
    assert.deepEqual(run('LEGACY_MODE_MAP.nursing'), {screen: "patients"});
    assert.equal(run('HC_ERRORS.nursing_order_missing'), "訪問看護指示書が未登録です。");
    assert.equal(run('hcAuditOutputs.reports["nursing.report"]'), "訪問看護報告書");
    assert.equal(run('hcAuditOutputs.copies.nursing_vital("36.5℃")'), "バイタル: 36.5℃");

    const collisions = [
      ["errors", {errors: {nursing_order_missing: "別の文"}}],
      ["deniedCodes", {deniedCodes: ["nursing_order_missing"]}],
      ["operations", {lookupOps: ["nursing/care.preview"]}],
      ["operations", {datedOps: ["nursing/report.issue"]}],
      ["legacyTabs", {legacyTabs: {nursing: {screen: "office"}}}],
      ["auditReports", {auditReports: {"nursing.report": "別の帳票"}}],
      ["auditCopies", {auditCopyFormatters: {nursing_vital: v => String(v)}}],
      ["auditFieldsets", {auditFieldsets: {nursing_plan: [["other", "別の項目"]]}}],
    ];
    for (const [index, [group, hooks]] of collisions.entries()) {
      const name = `synthetic_collision_${index}`;
      assert.throws(() => hc.registerModule(name, hooks), new RegExp(`${group} registered by two modules`));
      assert.equal(hc.modules[name], undefined, `${group} collision does not partially register the module`);
    }
    assert.throws(() => hc.registerModule("synthetic_core_collision", {errors: {bad_request: "別の文"}}),
      /errors registered by two modules/);
    assert.equal(hc.modules.synthetic_core_collision, undefined);
    const coreAuditCollisions = [
      [{auditReports: {"daily-visits": "別の帳票"}}, /auditReports registered by two modules/],
      [{auditCopyFormatters: {"contact-text": rows => String(rows)}}, /auditCopies registered by two modules/],
      [{auditFieldsets: {standard: [["other", "別の項目"]]}}, /auditFieldsets registered by two modules/],
    ];
    for (const [index, [hooks, pattern]] of coreAuditCollisions.entries()) {
      const name = `synthetic_core_audit_${index}`;
      assert.throws(() => hc.registerModule(name, hooks), pattern);
      assert.equal(hc.modules[name], undefined);
    }
    assert.equal(run('HC_ERRORS.nursing_order_missing'), "訪問看護指示書が未登録です。");
    assert.deepEqual(run('LEGACY_MODE_MAP.nursing'), {screen: "patients"});

    // The legacy variadic core registration API stays available to existing core callers and still participates
    // in ownership tracking.
    hc.registerLookupOps("core_legacy_lookup");
    assert.equal(run('LOOKUPS.has("core_legacy_lookup")'), true);
    assert.throws(() => hc.registerModule("synthetic_legacy_collision", {lookupOps: ["core_legacy_lookup"]}),
      /operations registered by two modules/);
    assert.equal(hc.modules.synthetic_legacy_collision, undefined);

    // Dynamic search declarations stay live, while ownership of the currently declared keys is still checked
    // before registration. Reversing the two registrations fails in the same way.
    hc.registerModule("nursing", {get search() {
      return {nursing_dynamic_orders: {label: "動的看護指示", section: "orders", records: {order_id: "看護指示"}}};
    }});
    assert.throws(() => hc.registerModule("synthetic_dynamic_collision", {get search() {
      return {nursing_dynamic_orders: {label: "別の動的指示", section: "orders", records: {order_id: "指示"}}};
    }}), /search source registered by two modules/);
    assert.equal(hc.modules.synthetic_dynamic_collision, undefined);
    hc.registerModule("synthetic_reverse_first", {errors: {reverse_collision: "先に登録した文"}});
    assert.throws(() => hc.registerModule("synthetic_reverse_second", {errors: {reverse_collision: "後から置き換える文"}}),
      /errors registered by two modules/);
    assert.equal(hc.modules.synthetic_reverse_second, undefined);

    // Additions split across files of the same occupation may repeat the same owner, but never replace another owner.
    hc.registerModule("nursing", {errors: {nursing_order_missing: "訪問看護指示書が未登録です。"},
      lookupOps: ["nursing/care.preview"], auditReports: {"nursing.report": "訪問看護報告書"}});

    // Without officeLabel override on module or meta, default is neutral "事業所".
    delete hc.modules.nursing.officeLabel;
    assert.equal(hc.officeLabel(), "事業所");
    assert.ok(el);
  });
}

async function checkPatientSheetAndPrevisitHooks() {
  await withSyntheticNursing(async ({hc, run, host}) => {
    const el = sandbox.el;
    const calls = [];
    hc.registerModule("nursing", {
      label: "訪問看護",
      sheetJumpLabel: "看護記録",
      sheet(part) {
        calls.push(["sheet", part.order_status]);
        return el("section", `看護指示状況: ${part.order_status}`, "nursing-sheet");
      },
      stateReview(patientId) {
        calls.push(["stateReview", patientId]);
        return el("button", "看護状態を照合", "button", {type: "button"});
      },
      evidenceSources: {nursing_record: "看護記録"},
      evidenceSearch: {placeholder: "看護記録・MCS投稿を検索", prompt: "看護記録とMCS投稿から探します。"},
      sectionSummary(data) {
        calls.push(["sectionSummary", data.kind]);
        return el("p", "看護サマリー: 異常なし", "nursing-summary");
      },
      stateBrief(patientId, comparison) {
        calls.push(["stateBrief", patientId, comparison.summary]);
        return el("p", `看護比較: ${comparison.summary}`, "nursing-state-brief");
      },
      deferBriefDigest(box, data) {
        calls.push(["deferBriefDigest", data.digest_state]);
        box.append(el("p", `看護ダイジェスト: ${data.digest_state}`, "nursing-digest"));
      },
      onsiteChecks(patient, visit) {
        calls.push(["onsiteChecks", patient.patient_id, visit.visit_id]);
        return el("div", "看護確認項目: 創部観察", "onsite-checks nursing-checks");
      },
      outcomeSection(patientId, _current, carryoverIds) {
        calls.push(["outcomeSection", patientId, carryoverIds.length]);
        return el("p", `看護フォロー結果 (${carryoverIds.length}件)`, "nursing-outcome");
      },
      previsit(patientId) {
        calls.push(["previsit", patientId]);
        return {
          title: "訪問看護の事前確認",
          nodes: [el("p", "指示書期限: 有効")],
          check: el("p", "バイタル変動なし"),
          carry: el("p", "前回からの継続処置あり"),
        };
      },
    });

    // 1. patient_sheet: sheetOverview + completeSheet integrate sheetJumpLabel, sheet, stateReview, evidenceSearch.
    const sheetData = {
      patient: {patient_id: 701, name: "合成 看護太郎", status: "active", version: 1, conditions: [], allergies: {items: [], none: {}}},
      mcs: {}, team: [], keypersons: [], visits: [], next_visits: [], recent_visits: [], absences: [], files: [], file_rules: {limit: 5},
      modules: {nursing: {order_status: "有効（今月末まで）"}},
    };
    const shell = run("sheetOverview")(sheetData, () => true);
    run("completeSheet")(shell, sheetData, () => true, {on_hold: 0}, null);
    host.append(shell.grid);
    await tick();
    const sheetText = content(shell.grid);
    assert.match(sheetText, /看護記録/);
    assert.match(sheetText, /看護指示状況: 有効（今月末まで）/);
    assert.match(sheetText, /看護状態を照合/);
    assert.match(sheetText, /この患者の記録を検索/);

    // 2. patient_sheet: previsitCheck integrates previsit, onsiteChecks, stateBrief, deferBriefDigest, outcomeSection.
    const briefCard = key => ({key, title: `合成 — ${key}`, items: [], notes: [], page: 0, pages: 1,
      total: 0, shown: 0, empty: "該当なし"});
    sandbox.patientApi = async kind => {
      if (kind === "hc/sheet-brief") {
        return {
          patient_id: 701,
          mcs: {project_id: 901, kind: "patient_room", since: 1793490000, comparison_visit: {visit_id: 88, version: 1}},
          data: {
            since: 1793490000,
            snapshot: {generation_id: "g1", generated_at: 1793491200},
            sections: [briefCard("changes"), briefCard("replies"), briefCard("signals")],
            state_comparison: {summary: "SpO2安定"},
            digest: [{id: 1}],
            digest_state: "ready",
          },
        };
      }
      if (kind === "hc/visit-carryovers") {
        return {items: [
          {carryover_id: 55, patient_id: 701, state: "open", from_visit_id: 4, from_visit_date: "2026-12-20",
            body: "褥瘡処置を確認", target_id: 88, target_version: 1, order: "earlier"},
        ]};
      }
      return {items: []};
    };
    sandbox.api = sandbox.patientApi;
    const pre = run("previsitCheck")(
      {patient_id: 701, name: "合成 看護太郎"},
      {visit_id: 88, patient_id: 701, kind: "nursing.home_visit", visit_date: "2026-12-28", version: 1},
      901, () => true, "訪問前の確認", null,
    );
    host.append(pre);
    pre.open = true;
    await pre.ontoggle();
    await settle();
    const preText = content(pre);
    assert.match(preText, /訪問看護の事前確認/);
    assert.match(preText, /指示書期限: 有効/);
    assert.match(preText, /看護確認項目: 創部観察/);
    assert.match(preText, /看護比較: SpO2安定/);
    assert.match(preText, /看護ダイジェスト: ready/);
    assert.match(preText, /看護フォロー結果 \(1件\)/);
    assert.ok(calls.some(([k]) => k === "stateReview"));
    assert.ok(calls.some(([k]) => k === "onsiteChecks"));
    assert.ok(calls.some(([k]) => k === "outcomeSection"));
  });
}

async function checkVisitRunDynamicResolution() {
  await withSyntheticNursing(async ({hc, run, host}) => {
    const el = sandbox.el;
    const hooksHit = [];
    hc.registerModule("other", {visitRun: {open: () => {throw new Error("unrelated visit");}}});
    hc.meta.modules.unshift({name: "other"});
    hc.registerModule("nursing", {
      label: "訪問看護",
      visitRun: {
        className: "visit-run-nursing",
        panes: [["events", "到着・確認"], ["care", "看護処置"], ["notes", "申し送り"]],
        defaultPane: "care",
        paneForTarget(target) {
          if (target?.closest(".visit-run-events")) return "events";
          return "care";
        },
        handoff(_person, row) {
          hooksHit.push(["handoff", row.visit_id]);
          return el("p", "看護申し送り: バイタル測定優先", "nursing-handoff");
        },
        onsiteChecks(_patient, row) {
          hooksHit.push(["onsiteChecks", row.visit_id]);
          return el("div", "看護現場チェック: バルーン確認", "onsite-checks nursing-onsite-checks");
        },
        async open(row) {
          hooksHit.push(["open", row.kind]);
          return {
            initial: "prepare",
            steps: [["prepare", "出発前"], ["onsite", "訪問中"], ["followup", "終了"]],
            stage(slot) {
              if (slot === "onsite") return el("div", "看護到着チェック", "visit-run-events");
              return null;
            },
            after(slot) {
              if (slot === "onsite") return el("div", "看護追加所見", "visit-run-extras");
              return null;
            },
            shown() {},
            saving: () => false,
            sending: () => false,
            progressed: () => false,
            incomplete: () => false,
            depart: () => false,
            next: () => null,
            bindFinish() {},
            completed: () => el("p", "完了"),
          };
        },
        onsite(row) {
          hooksHit.push(["onsite", row.visit_id]);
          return el("div", "看護ケア入力欄", "nursing-care-form");
        },
      },
    });
    sandbox.patientApi = async () => ({earlier: [], unknown: [], items: []});
    sandbox.api = sandbox.patientApi;

    const wrap = el("div", null, "visit-wrap");
    const visit = {
      visit_id: 901, patient_id: 701, patient_name: "合成 看護太郎",
      kind: "nursing.home_visit", visit_date: "2026-12-28", start_time: "10:00",
      status: "planned", staff_id: 1, version: 1, created_at: 1793491200,
    };
    const start = run("visitRunButton")(visit, () => {}, {patient_id: 701, name: "合成 看護太郎"});
    wrap.append(start);
    host.append(wrap);

    await start.onclick();
    await tick();
    const root = wrap.querySelector(".visit-run");
    assert.ok(root, "visit-run root rendered");
    assert.ok(root.classList.contains("visit-run-nursing"), "applies module-declared className");
    assert.match(content(root), /看護申し送り: バイタル測定優先/);

    // Advance from prepare -> onsite step and verify module-declared panes + onsiteChecks + onsite body.
    const nextBtn = button(root, "訪問中へ");
    assert.ok(nextBtn, "advance button present");
    await nextBtn.onclick();
    await tick();
    const onsiteText = content(root);
    assert.match(onsiteText, /看護現場チェック: バルーン確認/);
    assert.match(onsiteText, /看護ケア入力欄/);
    assert.match(onsiteText, /到着・確認/);
    assert.match(onsiteText, /看護処置/);
    assert.match(onsiteText, /申し送り/);
    assert.ok(hooksHit.some(([k, v]) => k === "open" && v === "nursing.home_visit"));
    assert.ok(hooksHit.some(([k]) => k === "handoff"));
    assert.ok(hooksHit.some(([k]) => k === "onsiteChecks"));
  });
}

async function checkDocumentReviewAndEditorHooks() {
  await withSyntheticNursing(async ({hc, run, host}) => {
    const el = sandbox.el;
    let removalArgs = null;
    hc.registerModule("nursing", {
      label: "訪問看護",
      reviewImpactPanel(record, _current, removals) {
        return [el("section", `看護報告書照合: 文書#${record.document_id} (removals=${Boolean(removals)})`, "nursing-impact-panel")];
      },
      editorRemovals(_form, record) {
        removalArgs = record.kind;
        return {removed: () => []};
      },
    });
    sandbox.api = async () => ({digest: "b".repeat(64), notices: [], unread_dates: 0, issues: []});

    const record = {
      document_id: 42, patient_id: 701, kind: "nursing.visit_report",
      status: "draft", version: 1, generated: true, current: true,
      digest: "合成看護版", form: [{item: "memo", label: "看護経過"}], values: {memo: "合成の看護記録"},
      header: {patient: {name: "合成 看護太郎"}, recipient: {organization: "合成クリニック"}},
    };
    const removals = hc.moduleForKind(record.kind).editorRemovals(el("form"), record);
    assert.equal(removalArgs, "nursing.visit_report");
    const panel = run("documentReview").draft(record, () => true, removals);
    host.append(panel);
    await tick();
    assert.match(content(panel), /看護報告書照合: 文書#42 \(removals=true\)/);
  });
}

async function checkProfileExtrasAndStatisticsHooks() {
  await withSyntheticNursing(async ({hc, run, host}) => {
    const el = sandbox.el;
    let guardChecked = false;
    hc.registerModule("nursing", {
      label: "訪問看護",
      profileExtras(patient) {
        const panel = el("details", null, "nursing-profile-extra",
          el("summary", "看護特記を閉じる"),
          el("p", `看護指示メモ: 患者#${patient.patient_id}`));
        return {page: "living", label: "看護特記を編集", node: panel};
      },
      statisticsGuard(data) {
        guardChecked = Boolean(data?.date);
        return guardChecked;
      },
      statisticsCard(data) {
        return el("section", `訪問看護統計 (${data.date})`, "hc-card nursing-stats-card");
      },
    });

    // 1. patient_profile: patientEditor mounts profileExtras on the "living" tab.
    const schema = {
      pages: [
        {key: "basic", title: "基本", groups: [
          {title: "依頼元", rows: [[{key: "requester_phone", label: "依頼元の電話", kind: "tel"}]]},
        ]},
        {key: "living", title: "生活・療養", groups: []},
      ],
    };
    const editor = run("patientEditor")(
      {patient_id: 701, name: "合成 看護太郎", version: 1, status: "active", profile: {}, conditions: [], allergies: {items: [], none: {}}},
      schema, () => true, "living",
    );
    host.append(editor);
    const openExtra = button(editor, "看護特記を編集");
    assert.ok(openExtra, "nursing profileExtras button mounted on living tab");
    openExtra.onclick();
    const extraPanel = editor.querySelector(".nursing-profile-extra");
    assert.ok(extraPanel && !extraPanel.hidden, "nursing profileExtras panel opens on click");
    assert.match(content(extraPanel), /看護指示メモ: 患者#701/);

    // 2. statistics: overviewCards invokes statisticsGuard & statisticsCard.
    const cards = run("overviewCards")({
      date: "2026-12-28",
      visits: {}, patients: {}, records: {}, outputs: {}, notices: {}, staff_load: {}, collaboration: {},
    });
    assert.equal(guardChecked, true);
    assert.ok(cards.some(node => /訪問看護統計 \(2026-12-28\)/.test(content(node))), "nursing statistics card appended");
  });
}

const nursing = {name: "nursing", label: "訪問看護"}, pharmacy = {name: "pharmacy", label: "薬局"};
const patient = {patient_id: 701, name: "合成 花子", status: "active"};

async function checkWorklistHooks() {
  await withSyntheticNursing(async ({hc, run, host}) => {
    const seen = [], day = run("siteToday()");
    const visit = {kind: "nursing.home_visit", visit_id: 21, patient_id: 701, patient_name: patient.name,
      visit_date: day, version: 1, staff_id: 1, status: "planned", progress: {phase: "planned", version: 1}};
    hc.registerModule("nursing", {
      todayChangeWork() {
        return {box: sandbox.el("section", "合成の確認作業"), load: date => seen.push(date),
          visit: (row, item) => seen.push(["today", item.visit_id])};
      },
      appendScheduleWork: (parent, item) => seen.push(["schedule", item.visit_id]),
    });
    const apiCalls = [], read = sandbox.api;
    sandbox.api = async (route, ...args) => {
      apiCalls.push(route);
      return read(route, ...args);
    };
    for (const active of [[nursing], []]) {
      hc.meta.modules = active;
      const board = sandbox.todayBoard(null, async () => {}, null);
      host.replaceChildren(board.box);
      await board.start();
      board.show([visit], day);
      sandbox.appendVisitShortcuts(host, visit, sandbox.el("button"));
      assert.equal(content(host).includes("合成の確認作業"), !!active.length);
      assert.deepEqual(seen.splice(0), active.length ? [day, ["today", 21], ["schedule", 21]] : []);
      if (!active.length) {
        assert.doesNotMatch(content(host), /処方|調剤|残薬/);
        assert.equal(apiCalls.filter(route => String(route).includes("pharmacy")).length, 0);
      }
    }
  });
}

async function checkActiveEntries() {
  await withSyntheticNursing(async ({hc, run, pharmacy: loaded}) => {
    hc.mode = "patients";
    if (loaded) hc.modules.pharmacy = loaded;
    hc.staff[0].qualifications.push("pharmacy.pharmacist");
    hc.registerModule("nursing", {
      get patientTab() {
        return hc.mode === "nursing.chart" ? {key: hc.mode, label: "看護記録", render: () => sandbox.el("div")} : null;
      },
      search: {nursing_notes: {label: "看護記録", section: "nursing_notes"}},
      evidenceSources: {nursing_notes: "看護記録"},
      contactTopicHandoffs: () => [{label: "看護記録へ", open() {}}],
    });
    hc.registerModule("nursing", {label: nursing.label});
    const options = [[], [nursing], ...(loaded ? [[pharmacy], [nursing, pharmacy], [pharmacy, nursing]] : [])];
    for (const active of options) {
      hc.meta.modules = active;
      assert.equal(hc.enabledModules().some(mod => !!mod.todayChangeWork), active.includes(pharmacy));
      if (loaded) assert.equal(sandbox.canReadChangeWork(), active.includes(pharmacy));
      else assert.equal(typeof sandbox.canReadChangeWork, "undefined");
      for (const [mode, module] of [["nursing.chart", nursing], ["pharmacy.episode", pharmacy], ["patients", null]]) {
        hc.mode = mode;
        assert.equal(run("defaultPatientTab()"), active.includes(module) ? mode : "sheet");
      }
      const buttons = sandbox.topicHandoffButtons({patient, place: "form"}).map(content);
      assert.ok(buttons.includes("訪問前の連絡画面を開く"));
      assert.equal(buttons.includes("処方箋の受取画面を開く"), active.includes(pharmacy));
      assert.equal(buttons.includes("看護記録へ"), active.includes(nursing));
      const sources = content(sandbox.patientEvidenceSection(patient, () => true, () => {}).box.querySelector("select"));
      assert.equal(sources.includes("訪問記録"), active.includes(pharmacy));
      assert.equal(sources.includes("処方行"), active.includes(pharmacy));
      assert.doesNotMatch(sources, /薬学的課題/);
      assert.equal(sources.includes("看護記録"), active.includes(nursing));
      assert.ok(sources.includes("MCS投稿"));
      const groups = sandbox.careSearchGroups();
      assert.equal(groups.includes("prescriptions"), active.includes(pharmacy));
      assert.equal(groups.includes("nursing_notes"), active.includes(nursing));
    }
    hc.meta.modules = [];
    hc.meta.evidence_sources = {"clinic.orders": "診療指示"};
    const declared = content(sandbox.patientEvidenceSection(patient, () => true, () => {}).box.querySelector("select"));
    assert.ok(declared.includes("診療指示"));
    assert.ok(declared.includes("MCS投稿"));
    delete hc.meta.evidence_sources;
  });
}

async function checkVisitOwners() {
  await withSyntheticNursing(async ({hc, host, run, pharmacy: loaded}) => {
    const day = run("siteToday()"), visits = ["pharmacy.home_visit", "nursing.home_visit"].map((kind, i) => ({
      kind, patient_id: 701, visit_id: 21, visit_date: day, version: 1, staff_id: 1, status: "done",
    }));
    const moves = [], marks = {record: "confirmed", report: "confirmed", provided: "recorded"};
    hc.meta.visit_kinds[visits[0].kind] = "薬局の訪問";
    hc.meta.done_requires = Object.fromEntries(visits.map(row => [row.kind, ["core.nurse"]]));
    hc.registerModule("nursing", {visitWork: {historyMarks: "hc/nursing/marks", missingMarks: "hc/nursing/missing",
      advance: (row, to) => moves.push(["nursing", row.visit_id, to])}});
    hc.modules.pharmacy = loaded;
    sandbox.hcPost = async (op, body) => {moves.push([op, body.visit, body.to]); return {};};
    sandbox.api = async () => ({items: []});
    for (const active of [[pharmacy, nursing], [nursing, pharmacy]]) {
      hc.meta.modules = active;
      const calls = [];
      await sandbox.patientVisits(host, patient, () => {}, () => true, true, "", async () => {}, async (path, query) => {
        if (path === "hc/visits") return {items: visits};
        calls.push([path, query.visits]);
        if (path === "hc/nursing/marks") throw new Error("合成の照会失敗");
        return {items: {21: marks}};
      });
      assert.deepEqual(calls.sort(), [["hc/nursing/marks", "21"], ["hc/pharmacy/visit-marks", "21"]]);
      assert.match(content(host), /記録 確定/);
      assert.match(content(host), /印を確認できませんでした/);
      assert.ok(button(host, "訪問看護の印が欠けている訪問だけ"));
      assert.ok(button(host, "薬局の印が欠けている訪問だけ"));
      const board = sandbox.todayBoard(null, async () => {}, null);
      host.replaceChildren(board.box);
      for (const visit of visits) {
        board.show([{...visit, patient_name: patient.name, patient_version: 8, status: "planned", progress: {phase: "departed", version: 1}}], day);
        await button(board.box, "到着を記録").onclick();
        await settle();
      }
      assert.deepEqual(moves.splice(0), [["pharmacy/visit-run.progress", 21, "onsite"], ["nursing", 21, "onsite"]]);
    }
  });
}

// The shared DOM stub has no :disabled inheritance, bare data attributes or select-only options.
function visitDraftControls(form) {
  const fields = [...form.querySelectorAll("input, select, textarea")].filter(field =>
    field.type !== "checkbox" || field.getAttribute("data-draft-choice") !== null);
  for (const field of fields) if (field.tagName !== "select") Object.defineProperty(field, "options", {value: undefined});
  for (const node of [...fields, ...form.querySelectorAll("fieldset, option")]) {
    node.matches = selector => {
      if (selector === "fieldset:disabled") return node.tagName === "fieldset" && node.disabled;
      if (selector === ":disabled") return Boolean(node.disabled || node.closest("fieldset:disabled"));
      if (selector.endsWith(":enabled")) return !node.matches(":disabled") &&
        (selector === ":enabled" || node.matches(selector.slice(0, -8)));
      if (selector.endsWith("[data-draft-change]") && !selector.includes(",")) {
        return node.getAttribute("data-draft-change") !== null &&
          (selector.startsWith("select") ? node.tagName === "select" : node.type === "checkbox");
      }
      return Element.prototype.matches.call(node, selector);
    };
  }
  return fields;
}

async function checkNewVisitDraft() {
  await withSyntheticNursing(async ({hc, host, pharmacy: loaded}) => {
    hc.registerModule("nursing", {visitWork: {}});
    const kinds = {...hc.meta.visit_kinds, "pharmacy.home_visit": "定期の訪問", "pharmacy.task.collection": "集金のみ"};
    if (loaded) hc.modules.pharmacy = loaded;
    for (const modules of [[nursing], ...loaded ? [[pharmacy], [nursing, pharmacy]] : []]) {
      hc.meta.modules = modules;
      hc.meta.visit_kinds = Object.fromEntries(Object.entries(kinds).filter(([key]) =>
        key === "core.other" || modules.some(mod => key.startsWith(mod.name + "."))));
      const form = sandbox.patientVisitForm(patient, null, () => assert.fail("a draft cannot register a visit"), "2026-12-28");
      host.replaceChildren(form);
      const fields = visitDraftControls(form), field = name => fields.find(f => f.name === name);
      const read = values => sandbox.draftRestoreValues(form, fields,
        Object.entries(values).map(([key, value]) => [fields.indexOf(field(key)), value]));
      const save = values => {
        assert.ok(read(values));
        assert.equal(field("note").value, "", "preflight changes nothing");
        assert.ok(sandbox.applyDraftValues(form, read(values), () => true, () => read(values), action => action === "restore"));
        assert.equal(field("note").value, values.note);
      };
      const note = "合成の申し送り";
      if (!modules.includes(pharmacy)) {
        assert.equal(form.querySelector(".visit-task-create"), null);
        save({kind: "nursing.home_visit", note});
        continue;
      }
      const values = {kind: "pharmacy.home_visit", note, collect_money: true, method: "cash", amount_yen: "1250"};
      assert.equal(read({...values, kind: "nursing.home_visit"}), null);
      assert.equal(read({...values, status: "cancelled"}), null);
      assert.equal(read({...values, collect_money: false}), null);
      assert.equal(read({kind: values.kind, note, collect_money: "cash"}), null, "old method slot cannot check a box");
      assert.equal(read({...values, service_on: "2026-12-22"}), null);
      assert.equal(read({...values, method: "obsolete"}), null);
      const cash = field("method").options.find(o => o.value === "cash");
      cash.disabled = true;
      assert.equal(read(values), null, "an independently locked method cannot be restored");
      cash.disabled = false;
      assert.ok(field("method").matches(":disabled"));
      const collect = field("collect_money");
      const lock = () => {if (collect.checked) field("amount_yen").disabled = true;};
      collect.addEventListener("change", lock);
      assert.equal(sandbox.applyDraftValues(form, read(values), () => true, () => read(values), () => assert.fail()), false);
      assert.equal(field("kind").value, "", "a late lock rolls back the whole draft");
      assert.equal(collect.checked, false);
      collect.removeEventListener("change", lock);
      save(values);
      assert.ok(field("collect_money").checked);
      assert.equal(field("method").value, "cash");
      assert.equal(field("amount_yen").value, "1250");
      assert.ok(field("amount_yen").matches(":enabled"));
    }
  });
}

async function checkVisitDraftWithRestrictedStatus() {
  await withSyntheticNursing(async ({hc, run, host, pharmacy: loaded}) => {
    hc.modules.pharmacy = loaded;
    const kind = "pharmacy.home_visit", qualification = "pharmacy.pharmacist";
    hc.meta.modules = [pharmacy];
    const errands = {"pharmacy.delivery": "配薬のみ", "pharmacy.task.collection": "集金のみ",
      "pharmacy.task.contract": "契約", "core.other": "その他の訪問"};
    hc.meta.visit_kinds = {[kind]: "定期の訪問", ...errands};
    hc.meta.done_requires = {[kind]: [qualification]};
    hc.meta.transitions = {"core.visit": {planned: ["done", "cancelled"]}};
    const prior = {crypto: sandbox.crypto, AbortController: sandbox.AbortController,
      TextEncoder: sandbox.TextEncoder, csrfPost: sandbox.csrfPost};
    const focus = document.activeElement, {user, editorDrafts} = hc;
    const emit = (field, type) => field.dispatchEvent(new StubEvent(type, {bubbles: true}));
    const selector = run("draftSelector"), calls = [], keys = [];
    let value;
    async function open(defaults = {}, record = null) {
      host.firstChild?.remove();
      const form = sandbox.patientVisitForm(patient, record, () => assert.fail("draft registered a visit"), "2026-12-28", {defaults});
      const controls = visitDraftControls(form);
      // Emulate the compound selector and attribute presence missing from the DOM stub.
      for (const control of controls) control.hasAttribute = key => control.getAttribute(key) !== null;
      form.matches = s => s === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : Element.prototype.matches.call(form, s);
      form.querySelectorAll = s => s === selector ? controls : Element.prototype.querySelectorAll.call(form, s);
      host.append(form);
      const field = name => controls.find(control => control.name === name);
      field("kind").focus();
      emit(field("kind"), "focusin");
      await settle();
      return {form, field, done: field("status").options.find(o => o.value === "done")};
    }
    async function saveInputs({form, field}, input) {
      for (const [name, text] of Object.entries(input)) {
        const control = field(name);
        assert.ok(control.matches(":enabled"), name);
        if (control.type === "checkbox") control.checked = text;
        else control.value = text;
        emit(control, "input");
        emit(control, "change");
      }
      emit(field("note"), "focusout");
      await settle();
      assert.match(content(form), /一時保存済み（未登録）/);
      assert.equal(calls.at(-1).op, "save");
      const fields = sandbox.draftFields(form);
      assert.deepEqual(Object.fromEntries(JSON.parse(value).map(([index, text]) => [fields[index].name, text])), input);
    }
    async function restoreInputs({form, field}, input) {
      const restore = button(form, "下書きを復元");
      assert.equal(restore.disabled, false, input.kind);
      restore.click();
      await settle();
      assert.equal(new Set(calls.map(call => call.key)).size, 1);
      for (const [name, text] of Object.entries(input)) {
        const control = field(name);
        assert.equal(control.type === "checkbox" ? control.checked : control.value, text, name);
      }
    }
    async function checkEdit(next) {
      const record = {patient_id: patient.patient_id, visit_id: 217, version: 1, visit_date: "2026-12-28",
        kind, status: "planned", staff_id: hc.actor, start_time: "10:00", note: ""};
      const edit = () => open({}, record);
      value = null;
      calls.length = 0;
      const first = await edit();
      assert.ok(first.done.disabled && first.done.hidden);
      const input = {kind: next, status: "done", actual_start_time: "10:05", actual_end_time: "10:35", note: "合成の申し送り"};
      await saveInputs(first, input);
      assert.ok(!first.done.disabled && !first.done.hidden);
      const reopened = await edit();
      assert.ok(reopened.done.disabled && reopened.done.hidden, "preflight does not release the original lock");
      const fields = sandbox.draftFields(reopened.form), entries = JSON.parse(value);
      const read = () => sandbox.draftRestoreValues(reopened.form, fields, entries);
      assert.ok(read());
      const option = reopened.field("kind").options.find(o => o.value === next);
      const disabled = option.disabled;
      option.disabled = true;
      assert.equal(read(), null, "a locked destination kind remains unavailable");
      option.disabled = disabled;
      // The stub does not implement optgroup selectors.
      reopened.done.closest = s => s === "optgroup[disabled]" ? {} : Element.prototype.closest.call(reopened.done, s);
      assert.equal(read(), null, "an optgroup lock still applies to the dynamic option");
      delete reopened.done.closest;
      hc.meta.done_requires[next] = [qualification];
      assert.equal(read(), null, "a replacement kind can itself require a signed-in pharmacist");
      delete hc.meta.done_requires[next];
      await restoreInputs(reopened, input);
      assert.ok(!reopened.done.disabled && !reopened.done.hidden);
      assert.ok(reopened.field("actual_start_time").matches(":enabled"));
      const relocked = await edit();
      relocked.field("status").addEventListener("change", () => {relocked.done.disabled = true;});
      button(relocked.form, "下書きを復元").click();
      await settle();
      assert.equal(relocked.field("kind").value, kind, "a lock during restore rolls back all inputs");
      assert.equal(relocked.field("status").value, "planned");
      assert.equal(relocked.field("actual_start_time").value, "");
      assert.equal(relocked.field("note").value, "");
      // With no proposed kind this would complete the original, restricted visit.
      value = JSON.stringify(entries.filter(([i]) => fields[i].name !== "kind"));
      const denied = await edit();
      assert.ok(button(denied.form, "下書きを復元").disabled);
      assert.equal(denied.field("status").value, "planned");
      assert.equal(denied.field("note").value, "");
    }
    try {
      hc.editorDrafts = true;
      Object.assign(sandbox, {AbortController, TextEncoder, crypto: {subtle: {digest: async (_, bytes) => {
        keys.push(JSON.parse(Buffer.from(bytes).toString()));
        return require("node:crypto").createHash("sha256").update(bytes).digest();
      }}}, csrfPost: async (route, body) => {
        assert.equal(route, "api/hc/editor-draft");
        calls.push(body);
        if (body.op === "save") value = body.value;
        return {ok: true, data: {version: "a".repeat(64), value}};
      }});
      for (const guest of [true, false]) {
        hc.user = guest ? null : {staff_id: hc.actor};
        hc.meta.write_level = guest ? "nonclinical_write" : "clinical_confirm";
        hc.staff[0].qualifications = guest ? [qualification] : [];
        value = null;
        calls.length = 0;
        const first = await open();
        const {form, field, done} = first;
        assert.equal(done.disabled, false);
        const input = {kind, note: "合成の申し送り", collect_money: true, method: "cash", amount_yen: "1250"};
        await saveInputs(first, input);
        assert.ok(done.disabled && done.hidden);
        const saved = JSON.parse(value);
        const fields = sandbox.draftFields(form);
        const reopened = await open();
        await restoreInputs(reopened, input);
        assert.ok(reopened.done.disabled && reopened.done.hidden);
        value = JSON.stringify([...saved, [fields.indexOf(field("status")), "done"]]);
        const denied = await open();
        assert.ok(button(denied.form, "下書きを復元").disabled);
        assert.equal(denied.field("status").value, "planned");
        assert.equal(denied.field("note").value, "");
        value = null;
        const preset = await open({kind});
        const status = JSON.parse(keys.at(-1).at(-2)).find(entry => entry[2] === "status");
        assert.equal(status.at(-1).find(([code]) => code === "done")[1], true, "preserve a pre-locked draft key");
        preset.field("status").options.find(o => o.value === "cancelled").disabled = true;
        emit(preset.field("note"), "input");
        assert.match(content(preset.form), /入力欄が変わりました/, "a separate lock still changes the structure");
        for (const next of Object.keys(errands)) await checkEdit(next);
      }
    } finally {
      Object.assign(sandbox, prior);
      Object.assign(hc, {user, editorDrafts});
      document.activeElement = focus;
      host.firstChild?.remove();
    }
  });
}

async function checkVisitTaskSwitch() {
  await withSyntheticNursing(async ({hc, host, pharmacy: loaded}) => {
    hc.meta.visit_kinds["pharmacy.home_visit"] = "薬局の訪問";
    hc.registerModule("nursing", {visitWork: {}});
    hc.modules.pharmacy = loaded;
    hc.meta.modules = [nursing, pharmacy];
    const old = {reviewAction: sandbox.reviewAction, visitPreview: sandbox.visitPreview, recordForm: sandbox.recordForm};
    let editor;
    sandbox.recordForm = (...args) => {editor = args[4]; return old.recordForm(...args);};
    sandbox.reviewAction = async () => true;
    sandbox.visitPreview = async () => ({warnings: [], same_day: []});
    const coverage = [];
    sandbox.api = async (route, {patient, date}) => {
      if (route === "hc/visit-carryovers") return {items: []};
      coverage.push([route, patient, date]);
      return {billing: {no_claim: false}};
    };
    try {
      const form = sandbox.patientVisitForm(patient, null, () => {}, "2026-12-28");
      host.append(form);
      const kind = form.querySelector('[name="kind"]'), section = form.querySelector(".visit-task-create");
      const claim = section.querySelector('[name="record_claim"]');
      assert.equal(section.hidden, true);
      const selections = ["pharmacy.home_visit", "nursing.home_visit", "core.other", "pharmacy.home_visit"];
      for (const [i, selected] of selections.entries()) {
        kind.value = selected;
        kind.dispatchEvent(new StubEvent("change", {bubbles: true}));
        const allowed = selected !== "nursing.home_visit";
        assert.equal(section.hidden, !allowed);
        assert.equal(section.disabled, !allowed);
        if (i === 0) claim.checked = true;
        assert.ok(claim.checked);
        const values = {visit_date: "2026-12-28", kind: selected, status: "planned"}, reviewed = {};
        assert.ok(await editor.review(values, null, form));
        const body = editor.request(null, values).body;
        assert.equal(body.visit_tasks?.module, allowed ? "pharmacy" : undefined);
        assert.equal(body.visit_tasks?.values.claim, allowed ? "pending" : undefined);
        // A stale task value from before the switch is rejected even if a provider supplies one.
        const tasks = {text: "保険請求", request: {module: "pharmacy", values: {claim: "pending"}}};
        assert.ok(await sandbox.reviewPatientVisit(patient, values, null, form, reviewed, tasks));
        assert.equal(reviewed.visit_tasks, allowed ? tasks.request : undefined);
        const lookup = ["hc/pharmacy/coverage-on", patient.patient_id, values.visit_date];
        assert.deepEqual(coverage.splice(0), allowed ? [lookup, lookup] : []);
      }
    } finally {Object.assign(sandbox, old);}
  });
}

async function checkAfterReturnGuidance() {
  await withSyntheticNursing(async ({hc, run, pharmacy}) => {
    assert.equal(run('typeof fitPrescriptionReview'), pharmacyLoaded ? "function" : "undefined",
      "the common-only page does not carry the prescription pager");
    assert.equal(run('afterReturnMessage({event: "absence.end", kind: "hospital", patient_id: 701})'),
      "確かめること：次の訪問の予定。");
    hc.registerModule("nursing", {
      afterReturnChecks(context) {
        assert.equal(context.event, "absence.end");
        return ["バイタル確認", "バイタル確認", 7, ""];
      },
    });
    assert.equal(run('afterReturnMessage({event: "absence.end", kind: "hospital", patient_id: 701})'),
      "確かめること：バイタル確認、次の訪問の予定。");
    if (pharmacy) {
      hc.modules.pharmacy = pharmacy;
      hc.meta.modules.push({name: "pharmacy", label: "薬局"});
      assert.equal(run('afterReturnMessage({event: "absence.end", kind: "hospital", patient_id: 701})'),
        "確かめること：バイタル確認、持参薬、処方の変更、次の訪問の予定。",
        "combined professions concatenate declarations without editing core");
      delete hc.modules.pharmacy;
      hc.meta.modules.pop();
    }
    const nursing = hc.modules.nursing;
    nursing.afterReturnChecks = () => {throw new Error("synthetic module failure");};
    assert.equal(run('afterReturnMessage({event: "absence.end", kind: "hospital", patient_id: 701})'),
      "確かめること：次の訪問の予定。", "a failing module does not break the shared guidance");
    nursing.afterReturnChecks = "バイタル確認";
    assert.equal(run('afterReturnMessage({event: "absence.end", kind: "hospital", patient_id: 701})'),
      "確かめること：次の訪問の予定。", "a non-array contribution is ignored");
    if (pharmacy) {
      assert.equal(pharmacy.afterReturnChecks({event: "absence.end"}).join("、"), "持参薬、処方の変更");
    }
  });
}

module.exports = [
  collected("today and schedule read work only from enabled modules", checkWorklistHooks),
  collected("active chart tabs, contact actions and late search declarations", checkActiveEntries),
  whenPharmacy(collected("visit progress and history stay with their profession in either order", checkVisitOwners)),
  collected("new visit drafts restore only the selected profession's editable tasks", checkNewVisitDraft),
  whenPharmacy(collected("scheduled visit drafts survive the dynamic completion lock", checkVisitDraftWithRestrictedStatus)),
  whenPharmacy(collected("a new visit cannot carry a different profession's tasks", checkVisitTaskSwitch)),
  collected("multi_profession registry and audit hooks", checkRegistryAndAuditHooks),
  collected("return guidance is core plus enabled-module declarations", checkAfterReturnGuidance),
  collected("multi_profession patient_sheet and previsit hooks", checkPatientSheetAndPrevisitHooks),
  collected("multi_profession visit_run dynamic resolution", checkVisitRunDynamicResolution),
  collected("multi_profession document_review and editor hooks", checkDocumentReviewAndEditorHooks),
  collected("multi_profession profileExtras and statistics hooks", checkProfileExtrasAndStatisticsHooks),
];
