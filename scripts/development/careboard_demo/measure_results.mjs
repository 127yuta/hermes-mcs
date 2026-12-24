// Keep server body counts separate from browser evidence of cache use.
const groups = ["seed", "map", "runtime", "ui"];

function groupOf(name) {
  if (name === "office.zip") return "seed";
  if (name === "kitakyushu.sqlite.gz") return "map";
  if (name.startsWith("pyodide.") || name === "pyodide-lock.json" || name === "python_stdlib.zip") return "runtime";
  return "ui";
}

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

export function traffic(entries, cacheEvents, files) {
  // An empty server log proves zero requests to this origin, but not a client cache hit.
  // A missing log, or an unfinished send, cannot establish a total number of bytes.
  const inventory = new Map(files.map(file => [file.path, file.sha256]));
  for (const entry of entries || []) {
    if (entry.name && (!inventory.has(entry.name) || entry.sha256)) inventory.set(entry.name, entry.sha256);
  }
  const assets = Array.from(inventory, ([name, sha256]) => {
    const rows = entries?.filter(entry => entry.name === name);
    const events = (cacheEvents || []).filter(event => event.name === name);
    return {
      name, sha256, group: groupOf(name), requests: rows?.length ?? null,
      deliveries: rows?.filter(transferred).length ?? null, bodyBytes: sum(rows, "bodyBytes"),
      statuses: rows?.map(row => row.status) ?? null, cache: cacheState(rows || [], events),
    };
  });
  const totals = Object.fromEntries(groups.map(group => {
    const rows = entries && assets.filter(asset => asset.group === group);
    return [group, {requests: sum(rows, "requests"), deliveries: sum(rows, "deliveries"), bodyBytes: sum(rows, "bodyBytes")}];
  }));
  return {assets, groups: totals, bodyBytes: sum(entries, "bodyBytes")};
}

function stats(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  const count = sorted.length, mid = Math.floor(count / 2);
  const median = !count ? null : count % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  return {count, median, max: sorted.at(-1) ?? null};
}

export function summarize(samples) {
  const metrics = ["workerReadyMs", "chatsMs", "interactiveMs", "mapReadyMs", "memoryBytes"];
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
      groups: Object.fromEntries(groups.map(group => [group, stats(rows.map(row => row.traffic?.groups?.[group]?.bodyBytes))])),
    }];
  }));
}
