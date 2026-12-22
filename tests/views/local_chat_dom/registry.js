"use strict";
// How a suite lists its checks. A suite exports an array of entries; the runner runs them in array order.
// direct: a failure stops the whole run. collected: a failure is reported by its ID and the later checks still run.
// whenPharmacy: runs only when the pharmacy scripts are loaded.
const direct = run => ({id: run.name, run, collect: false, pharmacy: false});
const collected = (id, run) => ({id, run, collect: true, pharmacy: false});
const whenPharmacy = entry => ({...entry, pharmacy: true});

// The chat wave-0 checks (A4-1〜A4-7) run through collectCheck: a failure prints its name at once
// and is collected, the later checks still run, and main() fails the whole run at its end when
// any was collected. The earlier checks keep their plain awaits.
const collectedFailures = [];
async function collectCheck(name, check) {
  try {
    await check();
  } catch (error) {
    collectedFailures.push(`${name}: ${error?.message || error}`);
    console.error(`DOM check failed: ${name}\n${error?.stack || error}`);
  }
}

module.exports = {direct, collected, whenPharmacy, collectedFailures, collectCheck};
