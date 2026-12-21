"use strict";
// Helpers of the resident-screen suites (signed-in session, request form).
const vm = require("node:vm");
const {document, timers, sandbox, settle} = require("./runtime");

function residentSession() {
  vm.runInContext('hc.resident = true; hc.user = {staff_id: 1, name: "合成 職員"}; hc.stamps = true; hc.csrf = "synthetic"; hc.vocabulary = {}', sandbox);
  timers.splice(0);
}
function requestForm() {
  const view = document.getElementById("panel-view"), form = view.querySelector("form");
  const [title, reason] = form.querySelectorAll("textarea"), submit = form.querySelector("button");
  return {form, title, reason, submit, outcome: form.querySelector(".request-outcome"),
    send: async () => {form.onsubmit({preventDefault() {}}); await settle();}};
}

module.exports = {residentSession, requestForm};
