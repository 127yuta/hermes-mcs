// Keep server body counts separate from browser evidence of cache use.
import {roles} from "./site.mjs";

function sum(rows, key) {
  if (!rows || rows.some(row => !Number.isFinite(row[key]))) return null;
  return rows.reduce((total, row) => total + row[key], 0);
}

function transferred(row) {
  return row.outcome === "completed" && row.method === "GET" && row.status === 200 && row.bodyBytes > 0;
}

function cacheState(rows, events) {
  if (rows.some(row => row.outcome === "aborted" || row.outcome === "pending")) return "incomplete";
  if (rows.some(row => row.outcome === "failed")) return "failed";
  const sent = rows.some(transferred);
  if (rows.some(row => row.status === 304)) return sent ? "mixed" : "revalidated";
  const hit = events.some(event => event.disk) ? "disk" : events.some(event => event.cached) ? "cached" : null;
  if (sent) return hit ? "mixed" : "transferred";
  return hit || "unobserved";
}

export function traffic(entries, cacheEvents, site) {
  // An empty server log proves zero requests to this origin, but not a client cache hit.
  // A missing log, or an unfinished send, cannot establish a total number of bytes.
  const names = [...site.files.keys()].filter(name => name !== "_headers");
  const assets = names.map(name => {
    const rows = entries?.filter(entry => entry.name === name);
    const events = (cacheEvents || []).filter(event => event.name === name);
    return {
      name, role: site.role(name), requests: rows?.length ?? null,
      deliveries: rows?.filter(transferred).length ?? null, bodyBytes: sum(rows, "bodyBytes"),
      statuses: rows?.map(row => row.status) ?? null, cache: cacheState(rows || [], events),
    };
  });
  const totals = Object.fromEntries(roles.map(role => {
    const rows = entries && assets.filter(asset => asset.role === role);
    return [role, {requests: sum(rows, "requests"), deliveries: sum(rows, "deliveries"), bodyBytes: sum(rows, "bodyBytes")}];
  }));
  return {assets, roles: totals, bodyBytes: sum(entries, "bodyBytes")};
}

function stats(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  const count = sorted.length, mid = Math.floor(count / 2);
  const median = !count ? null : count % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  return {count, median, max: sorted.at(-1) ?? null};
}

/** What one visit cost, by role: bodies sent, answers of "unchanged", and files the browser did not ask for. */
export function usage(entries, site) {
  const {assets, roles: totals} = traffic(entries, [], site);
  return Object.fromEntries(roles.map(role => {
    const rows = assets.filter(asset => asset.role === role);
    return [role, {bodyBytes: totals[role].bodyBytes, sent: totals[role].deliveries,
      unchanged: rows.flatMap(asset => asset.statuses).filter(status => status === 304).length,
      reused: rows.filter(asset => !asset.requests).length}];
  }));
}

export function summarize(samples) {
  const metrics = ["workerReadyMs", "chatsMs", "interactiveMs", "mapMs", "memoryBytes", "mapPeakMemoryBytes"];
  return Object.fromEntries([...new Set(samples.map(sample => sample.scenario))].map(scenario => {
    const rows = samples.filter(sample => sample.scenario === scenario);
    return [scenario, {
      trials: rows.length,
      startupSuccesses: rows.filter(row => row.startup === "ready").length,
      mapSuccesses: rows.filter(row => row.map === "ready").length,
      successes: rows.filter(row => row.startup === "ready" && row.map === "ready" &&
        (row.scenario !== "ui-only" || row.uiDownloaded === true)).length,
      ...Object.fromEntries(metrics.map(key => [key, stats(rows.map(row => row[key]))])),
      bodyBytes: stats(rows.map(row => row.traffic?.bodyBytes)),
      roles: Object.fromEntries(roles.map(role => [role, stats(rows.map(row => row.traffic?.roles?.[role]?.bodyBytes))])),
    }];
  }));
}
