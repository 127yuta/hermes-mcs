"use strict";
// How a suite lists its checks. A suite exports an array of entries; the runner runs them in array order.
// direct: a failure ends its suite, whose later checks start from what it left. The other suites still run.
// collected: a failure is reported by its ID and the later checks of its suite still run.
// whenPharmacy: runs only when the pharmacy scripts are loaded.
const direct = run => ({id: run.name, run, collect: false, pharmacy: false});
const collected = (id, run) => ({id, run, collect: true, pharmacy: false});
const whenPharmacy = entry => ({...entry, pharmacy: true});

// Every failure prints its name at once and is collected. main() fails the whole run at its end when any was.
// The suites share one page, so a failure after the first may be only what the first one left: fix them in order.
const collectedFailures = [];
async function collectCheck(name, check) {
  try {
    await check();
  } catch (error) {
    reportFailure(name, error);
  }
}
function reportFailure(name, error) {
  collectedFailures.push(name);
  const text = String(error?.stack || error), where = text.split("\n").filter(line => /^\s+at /.test(line)).slice(0, 4);
  console.error([`DOM check failed: ${name}`, text.slice(0, 1200), ...(text.length > 1200 ? where : [])].join("\n"));
}

module.exports = {direct, collected, whenPharmacy, collectedFailures, collectCheck, reportFailure};
