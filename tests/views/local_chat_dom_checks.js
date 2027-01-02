"use strict";
// Dependency-free DOM contract checks, run by the Python test when Node is available.
//   node local_chat_dom_checks.js <page scripts in load order>             every suite
//   node local_chat_dom_checks.js --suite=chat_units,collab [<scripts>]    these suites and what they need
//   node local_chat_dom_checks.js --list [--suite=...] [<scripts>]         suite, kind, condition and check ID; runs nothing
// With an option, the scripts default to the ones index.html loads. The Python test also passes the label
// tables in MCS_LOCAL_CHAT_VOCABULARY; without them checkVocabularyFallbacks compares nothing.
// A check belongs to the suite of its feature under local_chat_dom/suites/, listed in that file's exports.
const fs = require("node:fs"), path = require("node:path"), assert = require("node:assert/strict");

// Suites share one page in this order. Between suites only the body and implicit page roots
// keep their subtrees indexed by ID. Reinserting a detached subtree restores its IDs.
const SUITES = [
  "staff_enrollment", "timeline_detail", "patient_selection", "chat_screen", "chat_workflow", "chat_channels",
  "chat_defects", "chat_units", "chat_periods", "chat_focus", "visits", "facilities", "resident_session",
  "stamps_requests", "register_prescriptions", "today_notifications", "cooperation", "coordination", "professional_review",
  "patient_board", "patient_records", "operations_ux", "rx_paper", "rx_reception", "rx_copy_usage", "rx_periods_rows",
  "rx_prep", "rx_preparation_routes", "rx_read_review", "rx_scan", "rx_defaults", "rx_entry_stats", "rx_marks",
  "rx_upcoming", "rx_starts", "rx_dose_table", "rx_mixture_view", "rx_injection_view",
  "rx_pagination", "rx_confirmation_pages", "rx_stages", "rx_drug_picker", "rx_usage_flow", "rx_keyboard",
  "rx_visit_comparison", "rx_issue_history", "rx_read_matches", "rx_registration", "rx_read_focus",
  "rx_batches", "rx_residual_evidence", "rx_day_groups", "rx_previous_do", "rx_u09_u12", "rx_pca_fields",
  "dispensing", "rx_review", "rx_undo_sources", "rx_saving", "rx_drug_timeline", "rx_change_impact", "rx_change_reasons", "rx_outcomes", "rx_onsite_checks", "rx_visit_handoff", "rx_visit_effort", "rx_matching", "rx_problems", "rx_problem_candidates", "rx_wishes", "rx_goals", "rx_rounds", "rx_interventions",   "rx_hearings", "rx_reuse", "pharmacy_transcript_followup", "pharmacy_transcript_clinical", "hearing_organization", "patient_evidence", "pharmacy_clinical", "report_checklist", "plan_recheck", "collab", "model_runs", "audio_ops", "audio_manager",
  "notice_outbox", "sheet_pipeline", "pharmacy_state", "pharmacy_life", "pharmacy_life_timeline", "pharmacy_home_observations", "contacts", "contact_topics", "visit_task_reviews", "day_overview", "today_board", "change_worklist", "month_calendar", "visit_companions", "duty", "shifts", "external_ids", "import_status", "period_outputs", "round_returns", "referrals", "disasters", "building_counts", "patient_tags", "patient_coverages", "route_planning", "visit_run", "record_checklist", "previsit_sheet",   "visit_audio", "visit_transcript", "visit_audio_review", "pharmacy_transcript_candidates", "documents", "document_review", "report_outputs", "meetings", "multi_profession", "visit_links",
];
// What a suite needs from an earlier one when --suite runs it without the rest (page state its checks start from).
// Chat checks restore the screen's stubbed patient list when they leave the deck.
// Without it their cleanup waits for the low-level fetch stub indefinitely.
const chatPrerequisites = ["patient_selection", "chat_screen"];
const NEEDS = {
  visits: ["patient_selection"], visit_companions: ["patient_selection"],
  chat_workflow: chatPrerequisites, chat_channels: chatPrerequisites, chat_defects: chatPrerequisites,
  chat_units: chatPrerequisites, chat_periods: chatPrerequisites, chat_focus: chatPrerequisites,
  stamps_requests: ["patient_selection", "facilities"], patient_board: ["patient_selection"],
  patient_records: ["facilities"], collab: ["patient_selection"],
};

function defaultScripts() {
  const assets = path.join(__dirname, "../../mcs/views/local_chat");
  const markup = fs.readFileSync(path.join(assets, "index.html"), "utf8");
  return [...markup.matchAll(/<script src="([^"]+)" defer><\/script>/g)].map(match => path.join(assets, match[1]));
}

// Options leave process.argv before the runtime loads: the runtime and some checks read the script paths from it.
function takeOptions() {
  const given = process.argv.slice(2), options = given.filter(value => value.startsWith("--"));
  let scripts = given.filter(value => !value.startsWith("--")), names = null, list = false;
  for (const option of options) {
    if (option === "--list") list = true;
    else if (option.startsWith("--suite=")) names = [...(names || []), ...option.slice("--suite=".length).split(",")];
    else throw new Error(`unknown option: ${option}`);
  }
  const unknown = (names || []).filter(name => !SUITES.includes(name));
  if (unknown.length) throw new Error(`unknown suite: ${unknown.join(", ")} (known: ${SUITES.join(", ")})`);
  if (options.length && !scripts.length) scripts = defaultScripts();
  process.argv.splice(2, Infinity, ...scripts);
  const wanted = names && new Set(names.flatMap(name => [...(NEEDS[name] || []), name]));
  return {list, partial: names !== null, selected: SUITES.filter(name => !wanted || wanted.has(name))};
}

const {list, partial, selected} = takeOptions();
const {pharmacyLoaded, releaseDetachedIds, resetAudioParts, storageUses, timers} = require("./local_chat_dom/runtime");
const {collectCheck, collectedFailures, reportFailure} = require("./local_chat_dom/registry");
const suites = selected.map(name => ({name, checks: require(`./local_chat_dom/suites/${name}`)}));

async function main() {
  for (const {name, checks} of suites) {
    for (const {id, run, collect, pharmacy} of checks) {
      if (pharmacy && !pharmacyLoaded) continue;
      if (collect) await collectCheck(id, run);
      else {
        // A synchronous check is not awaited, so it adds no turn between its neighbours.
        try {
          const pending = run();
          if (pending) await pending;
        } catch (error) {
          reportFailure(`${name}/${id}`, error);
          break;
        }
      }
    }
    timers.splice(0);
    resetAudioParts();
    releaseDetachedIds();
  }
  assert.deepEqual(collectedFailures, [], "collected DOM checks failed");
  assert.deepEqual(storageUses, [], "browser storage used");
  console.log(partial ? `local chat DOM contracts passed for: ${selected.join(", ")}` : "local chat DOM contracts passed");
}

if (list) {
  for (const {name, checks} of suites) {
    for (const {id, collect, pharmacy} of checks) {
      console.log([name, collect ? "collected" : "direct", pharmacy ? "pharmacy" : "always", id].join("\t"));
    }
  }
} else {
  // Node can exit while a stubbed request is still pending and no handles are live.
  process.exitCode = 1;
  main().then(() => {process.exitCode = 0;}, error => {console.error(error);});
}
