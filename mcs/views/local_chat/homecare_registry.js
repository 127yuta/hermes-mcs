"use strict";
// Shared home-care state, module/screen registries, lookups, audit metadata, scope guards and formatting helpers.
// Depends only on ui_kit.js so screens and occupation modules depend one-way on this foundation layer.

let closingSession = false;

// Navigation and screen callbacks populated by homecare.js and screen scripts so callers avoid mutual dependencies.
const hcNav = {};

// Cross-module audit metadata registered by occupation modules (read by staff.js auditOutput).
const AUDIT_FIELDSETS = {standard: "基本", address: "住所あり", contact: "連絡先あり", document: "書面",
  patient: "患者向け", message: "連絡文", facility: "施設向け", organization: "関係機関向け"};
const AUDIT_REPORTS = {"daily-visits": "その日の訪問の一覧",
  "schedule-patient": "訪問予定表", "schedule-facility": "訪問予定表",
  "schedule-organization": "訪問予定表", document: "文書", "contact-text": "相手に伝える文面"};
// A text to copy is recorded as print before the clipboard is used.
const AUDIT_COPIES = {"contact-text": rows => `文面: ${rows}行`};
const hcAuditOutputs = {reports: {}, copies: {}, fieldsets: {}};

// A whole-board search key names one owner's record type. Later registration must not replace another occupation.
const hcSearchSourceOwners = {};
function checkSearchSources(module, declaration) {
  if (!declaration || typeof declaration !== "object") return;
  for (const source of Object.keys(declaration)) {
    const owner = hcSearchSourceOwners[source];
    if (owner && owner !== module) throw new Error(`search source registered by two modules: ${source}`);
  }
}
function registerSearchSources(module, declaration) {
  if (!declaration || typeof declaration !== "object") return;
  checkSearchSources(module, declaration);
  for (const source of Object.keys(declaration)) hcSearchSourceOwners[source] = module;
}

// Global operations, error wording, compatibility tabs and audit display keys are contributions, not module-local
// hooks. The owner is registration data rather than a filename or a key prefix, so two occupations cannot silently
// replace each other; deliberate additions split across files of one occupation remain additive.
const hcContributionOwners = {errors: {}, deniedCodes: {}, operations: {}, legacyTabs: {},
  auditReports: {}, auditCopies: {}, auditFieldsets: {}};
function contributionKeys(value) {
  if (!value) return [];
  if (Array.isArray(value)) return value.flat().filter(key => typeof key === "string" && key);
  if (typeof value === "object") return Object.keys(value);
  return [];
}
function hasContribution(existing, key) {
  if (Array.isArray(existing)) return existing.some(part => part === key || hasContribution(part, key));
  return Boolean(existing?.has?.(key) || Object.hasOwn(existing || {}, key));
}
function checkContributions(module, group, keys, existing) {
  for (const key of keys) {
    const registered = hcContributionOwners[group][key];
    const owner = registered || (hasContribution(existing, key) ? "core" : null);
    if (owner && owner !== module) throw new Error(`${group} registered by two modules: ${key}`);
  }
}
function claimContributions(module, group, keys) {
  for (const key of keys) hcContributionOwners[group][key] = module;
}
function checkModuleContributions(module, hooks) {
  checkContributions(module, "errors", contributionKeys(hooks.errors), HC_ERRORS);
  checkContributions(module, "deniedCodes", contributionKeys(hooks.deniedCodes), hc.deniedCodes);
  checkContributions(module, "operations", contributionKeys(hooks.lookupOps), LOOKUPS);
  checkContributions(module, "operations", contributionKeys(hooks.datedOps), DATED_OPS);
  checkContributions(module, "legacyTabs", contributionKeys(hooks.legacyTabs), LEGACY_MODE_MAP);
  checkContributions(module, "auditReports", contributionKeys(hooks.auditReports), [hcAuditOutputs.reports, AUDIT_REPORTS]);
  checkContributions(module, "auditCopies", contributionKeys(hooks.auditCopyFormatters), [hcAuditOutputs.copies, AUDIT_COPIES]);
  checkContributions(module, "auditFieldsets", contributionKeys(hooks.auditFieldsets), [hcAuditOutputs.fieldsets, AUDIT_FIELDSETS]);
  if (Object.getOwnPropertyDescriptor(hooks, "search")?.value) checkSearchSources(module, hooks.search);
}
function registerOperationContribution(set, ops, owner) {
  const keys = contributionKeys(ops);
  checkContributions(owner, "operations", keys, set);
  for (const op of keys) {
    set.add(op);
    COUNTS_KEPT.add(op);
  }
  claimContributions(owner, "operations", keys);
}
function claimModuleContributions(module, hooks) {
  claimContributions(module, "errors", contributionKeys(hooks.errors));
  claimContributions(module, "deniedCodes", contributionKeys(hooks.deniedCodes));
  claimContributions(module, "operations", contributionKeys(hooks.lookupOps));
  claimContributions(module, "operations", contributionKeys(hooks.datedOps));
  claimContributions(module, "legacyTabs", contributionKeys(hooks.legacyTabs));
  claimContributions(module, "auditReports", contributionKeys(hooks.auditReports));
  claimContributions(module, "auditCopies", contributionKeys(hooks.auditCopyFormatters));
  claimContributions(module, "auditFieldsets", contributionKeys(hooks.auditFieldsets));
}

// Lookup/non-count-changing POST op sets. Occupation modules register their own ops through hc.registerModule; the direct methods remain for core compatibility.
const ROUTE_LOOKUPS = new Set(["route.map", "route.location", "route.background", "route.plan", "route.candidates", "route.suggest"]);
const LOOKUPS = new Set([...ROUTE_LOOKUPS, "visit-proposal.preview"]);
const DATED_OPS = new Set();
const COUNTS_KEPT = new Set(["session.signout", "inference.start", "inference.cancel", ...LOOKUPS,
  // A recording sends a piece every second; none of its writes changes a count.
  "audio.start", "audio.piece", "audio.stop"]);

const LEGACY_MODE_MAP = {
  mcs: {screen: "patients", view: "mcs"},
  day: {screen: "visits"}, staff: {screen: "office", section: "staff"},
};

// Selecting A after B starts a new turn even if a read from A's previous turn is still pending.
let careOperator = {id: null};
const hc = {
  enabled: false, notice: null, page: null, printSheet: null, routes: false, csrf: "", resident: false, user: null,
  get actor() {return careOperator.id;},
  set actor(id) {if (id !== careOperator.id) careOperator = {id};},
  meta: {qualifications: {}, roles: {}, visit_kinds: {}}, staff: [], patients: [], people: [], patient: null, patientIdentity: null,
  day: null, mode: "patients", patientView: "unified", patientSection: null, infoProject: null, request: 0, view: 0, linkRequest: 0,
  scope: "all", scopeResolved: null, officeWide: false,
  // Occupation modules register their own hooks via hc.registerModule(name, hooks).
  modules: {}, calendarMonth: null, navCounts: {today: null, visits: null}, navRequest: 0, navLoaded: false,
  openPatientVisits(patientId, visitId = null) {
    return setScreen("patients", {patient: patientId, tab: "visits", ...(visitId ? {section: {visit: visitId}} : {})});
  },
  registerModule(name, hooks = {}) {
    if (typeof name !== "string" || !name) throw new Error("module name required");
    // Refuse cross-occupation replacement before adding any hook from this registration. A dynamic search getter
    // stays live, so keys produced only later are checked again at each read.
    checkModuleContributions(name, hooks);
    // A chart tab can depend on the current screen. Keep accessors live across navigation.
    const descriptors = Object.getOwnPropertyDescriptors(hooks);
    delete descriptors.name;
    if (descriptors.search?.value) registerSearchSources(name, descriptors.search.value);
    else if (descriptors.search?.get) {
      const readSearch = descriptors.search.get;
      // Read the current declaration once for registration-time ownership, without freezing it. The installed
      // getter below still re-reads and validates later declarations because it can depend on the active screen.
      const previewBase = hc.modules[name] || {name};
      const preview = Object.create(null, Object.getOwnPropertyDescriptors(previewBase));
      Object.defineProperties(preview, descriptors);
      registerSearchSources(name, readSearch.call(preview));
      descriptors.search.get = function() {
        const declaration = readSearch.call(this);
        registerSearchSources(name, declaration);
        return declaration;
      };
    }
    const entry = Object.defineProperties(hc.modules[name] || {name}, descriptors);
    hc.modules[name] = entry;
    claimModuleContributions(name, hooks);
    if (hooks.errors) Object.assign(HC_ERRORS, hooks.errors);
    if (Array.isArray(hooks.deniedCodes)) {
      const existing = new Set(hc.deniedCodes || []);
      for (const code of hooks.deniedCodes) existing.add(code);
      hc.deniedCodes = [...existing];
    }
    if (hooks.lookupOps) registerOperationContribution(LOOKUPS, hooks.lookupOps, name);
    if (hooks.datedOps) registerOperationContribution(DATED_OPS, hooks.datedOps, name);
    if (hooks.legacyTabs) {
      for (const [key, target] of Object.entries(hooks.legacyTabs)) hc.registerLegacyTab(key, target, name);
    }
    if (hooks.auditReports || hooks.auditCopyFormatters || hooks.auditFieldsets) {
      hc.registerAuditOutputs({
        reports: hooks.auditReports,
        copies: hooks.auditCopyFormatters,
        fieldsets: hooks.auditFieldsets,
      }, name);
    }
    return entry;
  },
  moduleState(name) {
    if (!hc.modules[name]) return "unloaded";
    if (!Array.isArray(hc.meta?.modules)) return "meta_unfetched";
    return hc.meta.modules.some(module => module.name === name) ? "enabled" : "disabled";
  },
  enabledModuleDeclarations() {
    if (!Array.isArray(hc.meta?.modules)) return [];
    return hc.meta.modules.filter(module => hc.modules[module.name]);
  },
  enabledModules({allowUnloadedMeta = false} = {}) {
    if (Array.isArray(hc.meta?.modules)) {
      return hc.enabledModuleDeclarations().map(module => hc.modules[module.name]);
    }
    return allowUnloadedMeta ? Object.values(hc.modules).filter(Boolean) : [];
  },
  moduleForKind(kind) {
    if (typeof kind !== "string" || !kind.includes(".")) return null;
    const name = kind.slice(0, kind.indexOf("."));
    return hc.moduleState(name) === "enabled" ? hc.modules[name] : null;
  },
  visitModules(kind) {
    if (!Array.isArray(hc.meta?.modules) || !kind) return [];
    // Legacy core kinds predate the namespace separator. A non-empty unqualified kind is shared core data;
    // a missing kind is not a target at all.
    if (!kind.includes(".") || kind.startsWith("core.")) return hc.enabledModules();
    const owner = hc.moduleForKind(kind);
    return owner ? [owner] : [];
  },
  registerLookupOps(...ops) {
    registerOperationContribution(LOOKUPS, ops, "core");
  },
  registerDatedOps(...ops) {
    registerOperationContribution(DATED_OPS, ops, "core");
  },
  registerLegacyTab(key, target, owner = "core") {
    if (typeof key !== "string" || !key || !target) return;
    checkContributions(owner, "legacyTabs", [key], LEGACY_MODE_MAP);
    LEGACY_MODE_MAP[key] = target;
    claimContributions(owner, "legacyTabs", [key]);
  },
  registerAuditOutputs({reports = null, copies = null, fieldsets = null} = {}, owner = "core") {
    const groups = [
      ["auditReports", reports, hcAuditOutputs.reports, AUDIT_REPORTS],
      ["auditCopies", copies, hcAuditOutputs.copies, AUDIT_COPIES],
      ["auditFieldsets", fieldsets, hcAuditOutputs.fieldsets, AUDIT_FIELDSETS],
    ];
    for (const [group, values, target, core] of groups) {
      checkContributions(owner, group, contributionKeys(values), [target, core]);
    }
    for (const [group, values, target] of groups) {
      if (values) Object.assign(target, values);
      claimContributions(owner, group, contributionKeys(values));
    }
  },
  officeLabel() {
    return hc.meta?.office_label || hc.enabledModules().map(mod => mod.officeLabel).find(Boolean) || "事業所";
  },
};

// The server's names (meta.code_labels) replace these once the page has read them.
const VISIT_STATUS = {planned: "予定", done: "実施", cancelled: "中止"};
// Shared wording for collaboration tasks and the corresponding visit work states.
const TASK_STATUSES = {open: "未着手", in_progress: "進行中", done: "完了", cancelled: "取消"};
const TASK_PRIORITIES = {low: "低", normal: "通常", high: "高", urgent: "緊急"};
const ABSENCE_KINDS = {hospital: "入院", overnight: "外泊", short_stay: "短期入所", pause: "休止"};
// The open-item kinds (followup_items.kind) in one set of words, shared by the inbox, the patient and facility
// boards and the board marks. It mirrors local_chat_vocabulary.ITEM_KINDS for a server that sends no vocabulary.
const ITEM_KIND_LABELS = {urgent: "緊急", task: "依頼", mention: "宛先確認", own_unreacted: "自分の投稿の反応",
  rx_period: "処方期限", signal: "シグナル", notify_review: "通知レベルの見直し", loop: "未完了のやり取り候補"};
// A kind this version does not know is named generically: its internal name is never shown.
function itemKindLabel(kind) {
  return (typeof hc === "undefined" ? null : hc.vocabulary)?.item_kinds?.[kind] || ITEM_KIND_LABELS[kind] || "その他の確認項目";
}
// Enter in a select chooses from that control; it must not accidentally submit the long form around it.
document.addEventListener("keydown", event => {
  if (event.key === "Enter" && event.target instanceof HTMLSelectElement && event.target.form) event.preventDefault();
});
const CONTACTS = {patient: "本人", keyperson: "キーパーソン", facility: "施設", other: "その他"};
const KEYPERSON_ROLES = {urgent: "急ぎの連絡先", medication: "薬の受け取り・管理", payment: "支払い", cohabiting: "同居", contract: "契約や同意の相手"};
const KEYPERSON_FORM = [["name", "氏名（必須）"], ["relation", "続柄"], ["phone", "電話", "tel"],
  ["roles", "役割（複数選べます）", "keyperson-roles"], ["note", "連絡しやすい時間など"]];
const PATIENT_STATUS = {active: "利用中", suspended: "休止", ended: "終了"};
// 未登録は null のまま保存し、どちらかに決め込まない。
const PATIENT_SEX = {"": "未登録", male: "男性", female: "女性"};
// The patient form is grouped by meaning; the flat spec is what is read back and sent.
const PATIENT_GROUPS = [
  ["本人", [["name", "氏名（必須）"], ["kana", "フリガナ"], ["birth_date", "生年月日", "date"],
    ["sex", "性別", "select", PATIENT_SEX], ["status", "利用状態", "select", PATIENT_STATUS],
    ["care_started_on", "開始日", "date"], ["care_ended_on", "終了日", "date"]]],
  ["連絡先", [["phone", "本人電話", "tel"], ["preferred_contact", "優先連絡先", "select", CONTACTS],
    ["contact_phone", "優先連絡先の電話（施設・その他）", "tel"], ["contact_note", "連絡しやすい時間など"]]],
  ["訪問先", [["postal_code", "郵便番号"], ["address", "住所"], ["residence", "施設・部屋"],
    ["access_note", "訪問先へのアクセス", "textarea"], ["caution_note", "注意事項", "textarea"]]]];
const PATIENT_FORM = PATIENT_GROUPS.flatMap(([, fields]) => fields);
const HC_ERRORS = {screen_changed: screenChanged, version_conflict: "この記録はすでに更新されています。入力した内容は残しています。最新の記録を確認してください。",
  offboarding_changed: "退職前の残存状況が変わったため、保存していません。もう一度「保存」を押して最新の件数を確認してください。",
  already_linked: "この患者か MCS の患者は、すでに別の相手と対応付けられています。", identity_already_linked: "この外部の利用者IDは、すでに別の職員に登録されています。", not_linked: "対応付けが見つかりません。表示を更新してください。",
  already_assigned: "この職員はすでにこの役割の担当です。", admin_required: "この操作は管理者だけができます。",
  not_qualified: "この役割に必要な資格を持つ在籍中の職員を選んでください。", visit_cancelled: "取消しになった訪問には書けません。", role_not_allowed: "この役割は今は使えません。", still_assigned: "担当を持っています。先に担当を交代するか外してください。", team_changed: "ほかの人が先に担当を変えました。表示を更新してケアチームを確認してください。",
  auth_required: "この操作は常駐ログインが必要です",
  visit_not_qualified: "この種類の訪問を「実施」にできるのは、必要な資格を持つ職員だけです。記録する人と訪問した職員を確かめてください。",
  visit_not_planned: "この訪問は予定ではなくなっています。最新の予定を確認してください。",
  visit_warnings_changed: "注意事項が変わったため、保存していません。入力内容はそのままです。もう一度確認してください。",
  audio_not_allowed: "この訪問はいま録音できません。同意の記録と訪問の予定を確かめてください。手入力はこのまま使えます。",
  audio_out_of_order: "録音の途中で通信が途切れました。届いていない区間があります。",
  audio_too_long: "この訪問の録音は合わせて60分までです。",
  audio_busy: "ほかの訪問を録音しています。止めてから始めてください。",
  transcription_needs_diarization: "話者分離の同意がないか、設定が無効のため、この録音は文字にできません。管理者は「LLM稼働状況」の「構成切替」で使う構成を確認できます。訪問メモは入力できます。",
  transcription_config_unusable: "選んだ文字起こしの構成を使えないため、この録音は文字にできません。管理者は「LLM稼働状況」の「構成切替」で構成を確認してください。訪問メモは入力できます。",
  billing_on_hold: "保険請求と自己負担金の回収を保留しています。患者の保険情報と対象日を確認してください。",
  visit_settled: "請求や入金の記録があります。日付や種類の変更・中止の前に「用件・集金」で記録を確認してください。",
  event_crosses_midnight: "日付をまたぐ予定は1件では登録できません。その日の23:59までの予定と、翌日の00:00からの予定の2件に分けて登録してください。",
  mention_target: "メンション先を特定できません。@ に続けて氏名を入力し、職員IDを確認して候補を選び直してください。",
  actor_required: "操作者を選んでください。", actor_mismatch: "ログイン中の職員が画面の操作者と違います。画面を読み込み直してください。", invalid_fields: "入力を確認してください。", not_found: "記録が見つかりません。",
  bad_format: "このファイルは JPEG・PNG・PDF として読めません。形式を確かめてください。",
  file_too_large: "ファイルが大きすぎます。10MBまでにしてください。",
  pdf_document_only: "PDFは埋め込みの情報を落とせないため、区分「書類」だけで登録できます。",
  too_many_files: "1人に登録できるファイルは20件までです。いらないものを取り下げてください。",
  file_missing: "ファイルの実体が見つかりません。写しから戻す必要があるかもしれません。事業所の画面で件数を確かめてください。",
  upload_floor_invalid: "事業所の設定で「添付保存後に残す空き容量」を確認してください。",
  disk_full: "保存する場所の空きが足りません。いらないファイルを減らしてからやり直してください。",
  unknown_setting: "その設定はありません。",
  module_disabled: "その設定の機能はいま使われていません。",
  resident_required: "この画面では、この設定を変更できません。職員認証付きのまちそいを開いて変更するか、管理者に依頼してください。",
  reason_required: "理由を入力してください。",
  project_not_allowed: "この患者を見る権限がありません。必要なら管理者に担当の追加を依頼してください。",
  bad_request: "この操作は受け付けられませんでした。画面を更新してから、もう一度やり直してください。", bad_scope: "この範囲は選べません。",
  already_resident: "この患者はその日にほかの入居が続いています。先に退去を記録してください。",
  coverage_overlap: "別の期間と重なります。表示を更新して最新の記録の日付を確認してください。",
  coverage_migration_pending: "以前の記録の移行が済んでいないため、登録できません。",
  already_absent: "すでに登録されている不在期間と重なっています。開始日と最終日を確認してください。",
  already_decided: "この候補はすでに採用か不採用が決まっています。表示を更新してください。",
  adaptation_in_effect: "同じ範囲に適用中の表し方があります。先に停止してください。",
  no_open_absence: "終了日を移せる入院の期間が見つかりません。患者の入院の記録を確かめてください。",
  round_not_planned: "この巡回はすでに実施か取り消しになっています。表示を更新してください。",
  round_has_done_visits: "実施済みの訪問がある巡回は取り消せません。",
  round_under_way: "進行の記録がある訪問を含む巡回は、担当・時刻の変更と取り消しができません。先に訪問の進行状況を確認してください。",
  round_already_planned: "同じ施設・ユニット・日付・開始時刻の巡回がすでに登録されています。画面を更新して確かめてください。",
  round_has_no_visits: "この巡回の訪問はすべて中止になっているため、実施済みにできません。取り消すか、入居者を追加してください。",
  unit_in_use: "このユニットにはまだ入居者がいます。先にユニットを移すか退去を記録してください。",
  facility_in_use: "この施設にはまだ入居者がいます。先に退去を記録してください。",
  batch_stale: "確認のあとで予定が変わりました。表示を更新してから、もう一度確かめてください。",
  batch_already_reverted: "このまとめ操作は、すでに元に戻されています。",
  batch_revert_not_allowed: "このまとめ操作は元に戻せません。",
  batch_nothing_to_revert: "元に戻せる訪問予定が残っていません。表示を更新して確かめてください。",
  route_unavailable: "訪問ルートの設定を確認してください。", route_failed: "端末内で計算を完了できませんでした。訪問先を絞るか、移動時間を手入力してください。",
  route_busy: "ほかのルートを計算中です。少し待ってから、もう一度押してください。",
  route_timeout: "道路の計算が時間内に終わりませんでした。もう一度押すと、続きから計算します。",
  route_plan_expired: "案の出発時刻を過ぎました。入力した条件はそのままで、もう一度計算してください。",
  urgent_already_booked: "この患者には、この日の訪問予定がすでにあります。その予定の担当か時刻を変えてください。",
  payload_too_large: "対象の件数が多すぎます。職員か患者の範囲を絞ってください。",
  too_many_stops: "1日の訪問が多すぎてルートを作れません。職員ごとに分けてください。",
  keyperson_required: "優先連絡先がキーパーソンの患者では、連絡の順が1番の人に電話番号が要ります。先にキーパーソンを登録するか、優先連絡先を変えてください。",
  allergy_rows_exist: "この種類に登録があります。「確認してなし」は保存していません。表示を更新して最新の内容を確認してください。",
  too_many_keypersons: "キーパーソンは1人の患者につき10人までです。",
  output_unknown: "この帳票・形式・項目の組は出力できません。", output_unencodable: "選んだ文字コードでは表せない字があります。UTF-8を選ぶか、字を確かめてください。"};

const LOOKUP_FAILED = "読み込めませんでした。もう一度お試しください。";
const OUTPUT_FAILED = "出力できませんでした。", OUTPUT_UNKNOWN = "サーバーの応答を確かめられず、出力を確認できませんでした。";
// What a call says when the server gave no text of its own: [refused, result unknown].
const failureTexts = op => LOOKUPS.has(op) ? [LOOKUP_FAILED, LOOKUP_FAILED] : op === "output" ? [OUTPUT_FAILED, OUTPUT_UNKNOWN] :
  ["保存できませんでした。", "保存結果を確認できませんでした。画面を更新して、記録を確かめてください。"];

// A write whose outcome csrfPost cannot know is outcome_unknown: it may have been stored.
async function hcPost(op, body, {quiet = false, verify = null, signal = null} = {}) {
  const upload = op === "file.upload", view = hc.view, actor = hc.actor;
  // Only route lookups can be abandoned. Keep receiving receipts for saves and confirmed plans.
  const options = signal && ROUTE_LOOKUPS.has(op) ? {signal} : {binary: upload};
  const {ok, unknown, data, status} = await csrfPost(`api/hc/${op}`, upload ? body : {...body, actor: hc.actor}, hc.csrf, options);
  if (unknown || ok && ((upload && (!data.ok || !data.record?.file_id)) || (verify && !verify(data)))) {
    throw Object.assign(new Error(failureTexts(op)[1]),
      {code: "outcome_unknown", fields: []});
  }
  if (!ok) {
    if (upload && status === 413) data.error = "file_too_large";
    if (!upload && status === 413) throw Object.assign(new Error("入力の合計が上限を超えています。長いメモを短くして、もう一度保存してください。"),
      {code: "payload_too_large", fields: []});
    const code = data.error === "invalid_fields" && data.fields?.includes?.("mention_target") ? "mention_target" : data.error;
    const error = new Error(HC_ERRORS[code] || failureTexts(op)[0]);
    error.fields = Array.isArray(data.fields) ? data.fields : [];
    error.status = status;
    error.batchIndex = data.batch_index; error.code = data.error; error.requestKeyUnused = data.request_key_unused === true;
    throw error;
  }
  // A saved write replaces the note of the one before it; ``quiet`` callers show the warnings beside their own result.
  if (!quiet && view === hc.view && actor === hc.actor && !closingSession) {
    showNotice(warningText(data.record, data.warnings || []));
  }
  // Panning a map or trying another route must not supersede pending counts either.
  if (!COUNTS_KEPT.has(op)) navBadgesStale();
  return data;
}

// 保存に失敗したときの文。受け付けられたか分からない保存を「できていない」と言い切ると、二重に保存させてしまう。
const saveProblemText = (error, verb = "保存") => error?.code === "outcome_unknown"
  ? `${verb}できたか確認できません。もう一度送る前に、画面を更新して${verb}済みの内容を確かめてください。`
  : `${verb}できませんでした。${error?.message || ""}`;

// A saved write that overlaps a staff member's other plans is kept, and says so at the top of the screen: the form that
// saved closes or redraws, so the note lives on the page (and is re-attached when the screen is rebuilt) until closed.
const conflictingEvent = row => `${row.event_date ? dayLabel(row.event_date) + "の" : ""}「${row.title}」（${row.label}）`;
const WARNING_TEXT = {
  visit_overlap: row => `${row.visit_date ? dayLabel(row.visit_date) + " " : ""}${row.start_time || "時刻未定"}の訪問（${row.title}・${row.label}）と重なります`,
  staff_unavailable: row => `担当職員に${conflictingEvent(row)}が入っています`,
  patient_has_visit: row => `${row.patient_name}には、この日にほかの訪問も登録されています`};
function visitWarning(row) {
  if (Object.hasOwn(WARNING_TEXT, row.code)) return WARNING_TEXT[row.code](row);
  if (row.code === "over_daily_target") return `1日の目安${row.target}件に対し、予定が${row.count}件あります`;
  return row.label;
}
function warningText(record, warnings) {
  const day = record?.visit_date || record?.event_date || record?.round_date;
  const parts = warnings.map(visitWarning).filter(Boolean);
  return parts.length ? `${day ? dayLabel(day) + "の予定を" : ""}保存しました。${parts.join("。")}。時間を確かめてください。` : null;
}
function noticeBar() {
  const box = el("div", null, "hc-notice state-note"), close = el("button", "閉じる", "text-button"); close.type = "button";
  const notice = hc.notice, action = notice.action;
  box.dataset.tone = notice.tone;
  box.setAttribute("role", "status"); close.onclick = () => {hc.notice = null; box.remove();};
  box.append(el("span", notice.text));
  if (action?.current()) {
    const open = el("button", action.label, "text-button", {type: "button"});
    open.onclick = () => {
      if (box.isConnected && hc.notice === notice && action.current()) return action.run();
    };
    box.classList.add("has-action");
    box.append(open);
  }
  box.append(close);
  return box;
}
function showNotice(text, tone = "warn", action = null) {
  hc.notice = text ? {text, tone, action} : null;
  hc.page?.querySelector(".hc-notice")?.remove();
  if (text) hc.page?.prepend(noticeBar());
}

// ---------- Labels and dates ----------
const qualificationLabel = code => hc.meta.qualifications[code] || hc.meta.qualification_labels?.[code] || code;
// Without the office's own minutes, 60 is only a guide. The server applies the same order.
const visitDefault = () => hc.meta?.visit_default || {minutes: 60, source: "provisional"};
// The kinds of a module that is off now keep their names apart from those that can be chosen.
const visitKindName = kind => hc.meta?.visit_kinds?.[kind] || hc.meta?.visit_kind_labels?.[kind];
// A kind this version does not declare has no name; its code is never shown.
const kindLabel = kind => visitKindName(kind) || (kind && "訪問");
// These appointments share a destination or start from a previously agreed care plan.
function plannedVisitKinds() {
  const manual = new Set(hc.meta.manual_destinations || []);
  return Object.fromEntries(Object.entries(hc.meta.visit_kinds || {}).filter(([kind]) => !manual.has(kind)));
}
const roleLabel = role => hc.meta.roles[role]?.label || role;
const visitChip = visit => chip(VISIT_STATUS[visit.status] || visit.status, visit.status in VISIT_STATUS ? visit.status : "");
// The contact belongs to this appointment, never to the whole round or to the patient. No record is not "not told".
const VISIT_CONTACT = {none: ["連絡の記録なし", "muted"], in_progress: ["連絡中（未確定）", "warn"], changed: ["連絡後に変更あり", "warn"],
  confirmed: ["連絡済み", "info"], not_required: ["連絡不要", "muted"]};
function visitContactState(visit) {
  if (visit.status !== "planned") return null;
  const marked = visit.start_time && (visit.time_confirmed === 1 || visit.time_confirmed === true);
  const state = visit.kind?.includes(".task.") ? "" : visit.contact?.state;
  // An errand, and a kind that needs no contact, still shows the staff's own mark, in the same words as any other visit.
  const known = Object.hasOwn(VISIT_CONTACT, state || "");
  if (!known && !marked) return null;
  // A round's member from another day comes without its contacts: only the mark is known, not that nothing was recorded.
  if (marked && !visit.contact) return ["時刻連絡済み", "info"];
  const shown = !known || state === "not_required" && marked ? "confirmed" : state;
  return shown === "confirmed" && !visit.contact?.recorded ? ["連絡済み（記録なし）", "info"] : VISIT_CONTACT[shown];
}
const confirmedTimeLabel = visit => visitContactState(visit)?.[0] || "";
function appendConfirmedTime(container, visit) {
  const state = visitContactState(visit);
  if (state) container.append(chip(...state));
}
const WEEKDAYS = "日月火水木金土";
const WEEKDAY_LABELS = ["月", "火", "水", "木", "金", "土", "日"];
const dayOf = date => new Date(`${date}T00:00:00Z`);
// The office works in Japan time; dates are calendar days, so they are computed in UTC to avoid the browser's zone.
const siteDateTime = () => new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 16);
const siteToday = () => siteDateTime().slice(0, 10);
// A month of the patient calendar as the address carries it.
const CALENDAR_MONTH = /^(?:19|20)\d{2}-(?:0[1-9]|1[0-2])$/;
const shiftDay = (date, days) => {const day = dayOf(date); day.setUTCDate(day.getUTCDate() + days); return day.toISOString().slice(0, 10);};
function monthDates(date, step = 0) {
  const day = dayOf(date);
  day.setUTCMonth(day.getUTCMonth() + step, 1);
  const start = day.toISOString().slice(0, 10);
  day.setUTCMonth(day.getUTCMonth() + 1, 0);
  return {start, end: day.toISOString().slice(0, 10)};
}
// Short dates name the year only when it is not this year (in Japan time), so older records are not ambiguous.
const dayLabel = date => {
  const day = dayOf(date), year = day.getUTCFullYear() === Number(siteToday().slice(0, 4)) ? "" : `${day.getUTCFullYear()}/`;
  return `${year}${day.getUTCMonth() + 1}/${day.getUTCDate()}(${WEEKDAYS[day.getUTCDay()]})`;
};
const longDay = date => {const day = dayOf(date); return `${day.getUTCFullYear()}年${day.getUTCMonth() + 1}月${day.getUTCDate()}日(${WEEKDAYS[day.getUTCDay()]})`;};
const visitWhen = visit => `${dayLabel(visit.visit_date)}${visit.start_time ? " " + visit.start_time : ""}`;
function age(birth) {
  const now = dayOf(siteToday()), born = dayOf(birth);
  if (Number.isNaN(born.getTime())) return null;
  const years = now.getUTCFullYear() - born.getUTCFullYear();
  return now.getUTCMonth() * 100 + now.getUTCDate() < born.getUTCMonth() * 100 + born.getUTCDate() ? years - 1 : years;
}
// Only a value that is one plain number becomes a tel: link; free text (内線, two numbers, notes) stays text as entered.
function telLink(phone) {
  const digits = phone.replace(/\D/g, "");
  const plain = /^\+?[\d\-()]+$/.test(phone.trim()) || /^\+[\d\-() ]+$/.test(phone.trim());
  if (!plain || digits.length < 3 || digits.length > 15) return el("span", phone);
  const link = el("a", phone, "tel"); link.href = `tel:${phone.trim().startsWith("+") ? "+" : ""}${digits}`;
  return link;
}
// A label followed by its number, for the contact list on the visit sheet; a missing number reads 未登録.
function withPhone(text, phone) {
  const node = el("span", null, "hc-contact");
  node.append(el("span", text), phone ? telLink(phone) : el("span", "電話未登録", "hc-quiet"));
  return node;
}
function ledgerIdentity(name, id) {
  const label = name || "氏名未取得";
  return id == null ? label : `${label}（患者ID ${id}）`;
}
// In one list, two patients of one name carry their patient IDs; everyone else is named alone.
function sameNameLabels(rows, nameOf = row => row.name) {
  const first = new Map(), shared = new Set();
  for (const row of rows) {
    const name = nameOf(row);
    if (!first.has(name)) first.set(name, row.patient_id);
    else if (first.get(name) !== row.patient_id) shared.add(name);
  }
  return row => shared.has(nameOf(row)) ? ledgerIdentity(nameOf(row), row.patient_id) : nameOf(row) || "氏名未取得";
}
// A patient whose care ended may still hold planned visits; they are shown, never silently dropped.
function endedPatientVisits(status, count) {
  return status === "ended" && count ? el("p", "利用終了の患者に予定が残っています。予定を中止するか確かめてください。", "state-note") : null;
}
const facilityRef = facility => ["施設", `${facility.name}（施設ID ${facility.facility_id}）`];
const visitIdentity = visit => ledgerIdentity(visit.patient_name, visit.patient_id);
function visitPurposeText(visit) {
  return [...(visit.purposes || []).map(code => hc.meta.purpose_labels?.[code] || hc.meta.visit_purposes?.[code] || code),
    visit.purpose_note].filter(Boolean).join("、") || "目的は未記入";
}

function patientRef(patient) {return ["患者", ledgerIdentity(patient.name, patient.patient_id)];}
const personText = (name, relation) => name ? `${name}${relation ? `（${relation}）` : ""}` : "";
const emptyRow = (text, span) => {const row = el("tr", null, "hc-empty"), cell = el("td", text); cell.colSpan = span; row.append(cell); return row;};
const clipped = text => text ? el("span", text.split("\n")[0], "hc-clip") : "";
// One select of ``[value, label]`` pairs, the first entry chosen.
const pickList = pairs => {const select = el("select"); for (const [value, text] of pairs) {const option = el("option", text); option.value = String(value); select.append(option);} return select;};
// A facility group room is shared by its residents: it is never drawn as one person's own room.
const groupLabel = residents => Number.isSafeInteger(residents) ? `施設グループ（入居者${residents}名）` : "施設グループ";
// A room whose MCS name has not been read yet is still named, never shown as "null".
const roomName = room => room?.patient_name || "名称を確認できない部屋";

const LEDGER_SEARCH_LIMIT = 100;
const PATIENT_OUT_OF_SCOPE = "いまの範囲に入らない患者です。";
const hcViewReads = sectionRuntime(hc, "view");
const badgeReads = sectionRuntime(hc, "navRequest");
function hcTurn() {
  const {current, signal} = hcViewReads.begin();
  hc.patientIdentity = null;
  // Only reads tied to this view opt into cancellation. Writes keep their receipts.
  return Object.assign(current, {signal});
}
function notifEnabled() {
  return Boolean(hc.enabled && hc.actor && !hc.readOnly && !closingSession);
}
function canDraftClinical() {
  return !hc.readOnly && ["clinical_draft", "clinical_confirm"].includes(hc.meta?.write_level);
}
// Incremented as soon as a scope switch is requested, before the range is resolved.
let scopeRequest = 0, settledScopeRequest = 0;
function careRangeGuard() {
  const {scope, scopeResolved, user, enabled, readOnly, assignmentRevision, meta} = hc;
  const moduleKeyOf = () => Array.isArray(hc.meta?.modules) ?
    JSON.stringify(hc.meta.modules.map(module => module.name)) : "unfetched";
  const moduleKey = moduleKeyOf();
  return () => !closingSession && hc.user === user && hc.scope === scope &&
    hc.scopeResolved === scopeResolved && hc.enabled === enabled && hc.readOnly === readOnly &&
    hc.assignmentRevision === assignmentRevision && hc.meta === meta && moduleKeyOf() === moduleKey;
}
function careActorPermissionKey(actor) {
  const person = actor == null ? null : hc.staff.find(row => row.staff_id === actor);
  return JSON.stringify([person?.active, person?.admin, person?.version, person?.qualifications || []]);
}
function careScopeGuard() {
  const {actor} = hc, range = careRangeGuard();
  return () => hc.actor === actor && range();
}
// A saved return destination can belong to the same operator again. An in-flight read cannot.
function careOperatorReadGuard() {
  const operator = careOperator, range = careRangeGuard(), permissionKey = careActorPermissionKey(operator.id),
    writeLevel = hc.meta?.write_level;
  return () => careOperator === operator && careActorPermissionKey(operator.id) === permissionKey &&
    hc.meta?.write_level === writeLevel && range();
}
function canFocusCareTarget({allowPanel = false} = {}) {
  const active = document.activeElement;
  return !document.hidden && (active === document.body || active === $("patient-name") ||
    (allowPanel && active === $("timeline-panel")));
}
function scopeAllowsProject(project) {
  return !hc.enabled || hc.scope === "all" || Boolean(hc.scopeResolved?.projects.includes(Number(project)));
}
function scopeAllowsPatient(patient) {
  return !hc.enabled || hc.scope === "all" || Boolean(hc.scopeResolved?.patients.includes(Number(patient)));
}
function explainPatientScope(row, patient, below = null) {
  if (scopeAllowsPatient(patient)) return false;
  const note = [...row.children].find(node => node.matches(".chat-open-note")) ||
    el("small", null, "chat-open-note", {role: "status"});
  if (below) below.after(note);
  else if (!note.parentNode) row.append(note);
  note.textContent = PATIENT_OUT_OF_SCOPE + "「患者の範囲」を「全体」にすると開けます。";
  note.scrollIntoView({block: "nearest", inline: "nearest"});
  return true;
}
function scopedRows(rows, key) {
  if (!hc.enabled || hc.scope === "all") return rows;
  return rows.filter(row => key === "project" ? scopeAllowsProject(row.project_id) : scopeAllowsPatient(row.patient_id));
}
function patientFilter() {
  return hc.enabled && hc.scope !== "all" ? {patient_scope: hc.scope} : {};
}
function scopeLabel() {
  if (!hc.enabled || hc.scope === "all") return "全体";
  return [...$("hc-scope").options].find(option => option.value === hc.scope)?.textContent || "範囲を選択";
}
function patientWriteGuard(patientId) {
  const inScope = careScopeGuard();
  return () => inScope() && hc.patient === patientId && scopeAllowsPatient(patientId);
}
// An attempted scope change invalidates work in progress even if the person stays on this page.
// A new press on the retained form takes a fresh snapshot.
function documentIntent(patientId, selection = () => null) {
  const allowed = patientWriteGuard(patientId), request = scopeRequest, view = hc.view, selected = selection();
  // A cancelled switch still invalidates success. A refusal or a stale revision applies to the retained screen.
  const sameScreen = () => allowed() && view === hc.view;
  return Object.assign(() => sameScreen() && request === scopeRequest && selected === selection(), {sameScreen});
}
const WRITE_GUARD_MOVED = "表示する患者や範囲が変わったため、操作を止めました。変更はありません。";
function patientScopeDenied(error) {
  return ["bad_scope", "project_not_allowed"].includes(error?.code);
}
// A denied read retires the patient data already on screen, even if the response body was cut off.
// A failed write alone does not establish that the operator lost read access.
function patientReadDenied(error) {
  return patientScopeDenied(error) || [401, 403].includes(error?.status) ||
    ["auth_required", "actor_required", "actor_mismatch", "staff_inactive", "role_not_allowed",
      "forbidden", "session_expired"].includes(error?.code);
}
const ledgerPatients = () => hc.enabled && hc.mode === "patients"
  ? hc.people.filter(person => person.patient_id != null) : hc.patients;
function ledgerPatient(id) {
  if (!scopeAllowsPatient(id)) return null;
  if (hc.patient === id && hc.patientIdentity?.patient_id === id) return hc.patientIdentity;
  return ledgerPatients().find(row => row.patient_id === id);
}
const ledgerPatientScreen = () => hc.mode.includes(".") || (hc.mode === "patients" && hc.patientView !== "mcs");
function todayReloadGuard(next) {
  if (next !== "today" || hc.mode !== "today") return () => true;
  const page = hc.page, inScope = careScopeGuard();
  return () => page === hc.page && hc.mode === "today" && inScope() && !page?.querySelector(".hc-today")?.holdForRecord?.();
}

// ---------- Screen registry ----------
const hcScreens = {
  items: {},
  navGroups: new Map([
    ["care", ["訪問・在宅連携", "visits"]],
    ["office", ["事業所・配信・運用", "office"]],
  ]),
  register(key, definition) {
    if (this.items[key]) throw new Error(`duplicate screen: ${key}`);
    this.items[key] = {nav: true, available: () => true, listKind: "none", ...definition, key};
  },
  definition(key) {
    const definition = this.items[key];
    if (!definition) return null;
    try {return definition.available() ? definition : null;} catch {return null;}
  },
  visible() {
    return Object.values(this.items).filter(definition => definition.nav && this.definition(definition.key))
      .sort((a, b) => a.order - b.order || a.key.localeCompare(b.key));
  },
};

// Navigation entry points bound by homecare.js; kept as function declarations so tests can stub them cleanly.
function setScreen(...args) {return hcNav.setScreen(...args);}
function openPatient(...args) {return hcNav.openPatient(...args);}
function openPatientTab(...args) {return hcNav.openPatientTab(...args);}
function openLinkedPatient(...args) {return hcNav.openLinkedPatient(...args);}
function openLinkedMessage(...args) {return hcNav.openLinkedMessage(...args);}
function openMenuScreen(...args) {return hcNav.openMenuScreen(...args);}
function writeScreenHash(...args) {return hcNav.writeScreenHash(...args);}
function markPatient(...args) {return hcNav.markPatient(...args);}
function loadHcPatients(...args) {return hcNav.loadHcPatients(...args);}
function updateAccountMenu(...args) {return hcNav.updateAccountMenu(...args);}
function renderNavBadges(...args) {return hcNav.renderNavBadges(...args);}
function restoreScreenFromHash(...args) {return hcNav.restoreScreenFromHash(...args);}
function openRoomInfo(...args) {return hcNav.openRoomInfo(...args);}
function readPatientRoom(...args) {return hcNav.readPatientRoom(...args);}
function linkedRoom(...args) {return hcNav.linkedRoom(...args);}
function hcMain(...args) {return hcNav.hcMain(...args);}
function hcScreen(...args) {return hcNav.hcScreen(...args);}
function navBadgesStale(...args) {return hcNav.navBadgesStale?.(...args);}
function focusOperator(...args) {return hcNav.focusOperator(...args);}
function chooseOperator(...args) {return hcNav.chooseOperator(...args);}
function operatorPrompt(...args) {return hcNav.operatorPrompt(...args);}
function patientHeading(...args) {return hcNav.patientHeading(...args);}
function linkedPatientHeader(...args) {return hcNav.linkedPatientHeader(...args);}
function showHcPatient(...args) {return hcNav.showHcPatient(...args);}
function invalidatePatient(...args) {return hcNav.invalidatePatient(...args);}
function recordActions(...args) {return hcNav.recordActions(...args);}
function downloadBlob(...args) {return hcNav.downloadBlob(...args);}
function applyScope(...args) {return hcNav.applyScope(...args);}
function syncScopeName(...args) {return hcNav.syncScopeName(...args);}
function scopeChoices(...args) {return hcNav.scopeChoices(...args);}
function boardDay(...args) {return hcNav.boardDay(...args);}
function boardHeader(...args) {return hcNav.boardHeader(...args);}
function boardStatus(...args) {return hcNav.boardStatus(...args);}
function appendBoardCoverage(...args) {return hcNav.appendBoardCoverage(...args);}
function boardReadScope(...args) {return hcNav.boardReadScope(...args);}
function sharedBoardRead(...args) {return hcNav.sharedBoardRead(...args);}
function showFollowupCount(...args) {return hcNav.showFollowupCount(...args);}
function continuePatientRows(...args) {return hcNav.continuePatientRows(...args);}
function awaitingChartReturn(...args) {return hcNav.awaitingChartReturn(...args);}
function refreshAfterWrite(...args) {return hcNav.refreshAfterWrite(...args);}
function registerRecord(...args) {return hcNav.registerRecord(...args);}
function registerCard(...args) {return hcNav.registerCard(...args);}
function registerSection(...args) {return hcNav.registerSection(...args);}
function historyPages(...args) {return hcNav.historyPages(...args);}
function copyOrSelect(...args) {return hcNav.copyOrSelect(...args);}
function expandRow(...args) {return hcNav.expandRow(...args);}
function canFocusCareReturn(...args) {return hcNav.canFocusCareReturn(...args);}
function showPrintSheet(...args) {return hcNav.showPrintSheet(...args);}
function showPrintPreview(...args) {return hcNav.showPrintPreview(...args);}
function closePrintSheet(...args) {return hcNav.closePrintSheet?.(...args);}
function printSheet(...args) {return hcNav.printSheet(...args);}
function hcOutput(...args) {return hcNav.hcOutput(...args);}
function readLinkedPost(...args) {return hcNav.readLinkedPost(...args);}
function openMcs(...args) {return hcNav.openMcs(...args);}
function openPatientRoom(...args) {return hcNav.openPatientRoom(...args);}
function openNewHcPatient(...args) {return hcNav.openNewHcPatient(...args);}
function defaultPatientTab(...args) {return hcNav.defaultPatientTab(...args);}
function modulePatientTabs(...args) {return hcNav.modulePatientTabs(...args);}
function focusPatientTab(...args) {return hcNav.focusPatientTab(...args);}
function patientTabs(...args) {return hcNav.patientTabs(...args);}
function loadNotification(...args) {return hcNav.loadNotification(...args);}
function refreshNavBadges(...args) {return hcNav.refreshNavBadges(...args);}
function invalidateNavBadges(...args) {return hcNav.invalidateNavBadges(...args);}
function setMode(...args) {return hcNav.setMode(...args);}
function scopeLeavePending(...args) {return hcNav.scopeLeavePending(...args);}
function sameReader(...args) {return hcNav.sameReader(...args);}
function showLinkedHomecarePatient(...args) {return hcNav.showLinkedHomecarePatient(...args);}
// Backward-compatibility alias for existing callers/tests.
function showLinkedPharmacyPatient(...args) {return showLinkedHomecarePatient(...args);}
