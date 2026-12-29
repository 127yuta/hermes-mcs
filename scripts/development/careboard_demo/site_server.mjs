// Answer for a staged site the way Workers static assets do. Checks run on it without an account or cf.
import {once} from "node:events";
import {createServer} from "node:http";
import {mediaType, readSite, sha256, siteBase} from "./site.mjs";

const revalidate = "public, max-age=0, must-revalidate";
const token = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;

/** Rules in the order Cloudflare applies them: by pattern, not by position in the file. */
export function parseHeaders(text) {
  const rules = new Map();
  let rule;
  for (const raw of text.split(/\r?\n/)) {
    if (raw.length > 2000) throw new Error("Header rule is too long");
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    if (line.startsWith("/")) {
      // Placeholders and more than one wildcard are not needed here, so refuse them instead of guessing.
      if (/[\s:]/.test(line) || line.split("*").length > 2) throw new Error("Unsupported header pattern");
      if (!rules.has(line)) rules.set(line, {pattern: line, unset: [], set: []});
      rule = rules.get(line);
      continue;
    }
    const removed = /^! +(\S+)$/.exec(line)?.[1], colon = line.indexOf(":");
    const name = removed ?? line.slice(0, colon).trim(), value = line.slice(colon + 1).trim();
    if (!rule || !token.test(name) || (!removed && (colon < 1 || !value))) throw new Error("Invalid header rule");
    if (removed) rule.unset.push(name.toLowerCase());
    else rule.set.push([name.toLowerCase(), value]);
  }
  if (rules.size > 100) throw new Error("Too many header rules");
  return [...rules.values()].sort((a, b) => Buffer.compare(Buffer.from(a.pattern), Buffer.from(b.pattern)));
}

function matches(pattern, path) {
  const [start, end] = pattern.split("*");
  return end === undefined ? path === pattern
    : path.length >= start.length + end.length && path.startsWith(start) && path.endsWith(end);
}

/** The first rule replaces a default value. Later rules for the same name are joined to it. */
export function applyHeaders(rules, path, defaults) {
  const headers = {...defaults}, touched = new Set();
  for (const rule of rules) {
    if (!matches(rule.pattern, path)) continue;
    for (const name of rule.unset) delete headers[name];
    for (const [name, value] of rule.set) {
      headers[name] = touched.has(name) && headers[name] !== undefined ? headers[name] + ", " + value : value;
      touched.add(name);
    }
  }
  return headers;
}

function contentType(name) {
  const type = mediaType(name);
  return type?.startsWith("text/") ? type + "; charset=utf-8" : type;
}

// `/index.html`, `/index`, doubled slashes and needless escapes all lead to one canonical address.
function resolvePath(site, path) {
  let decoded;
  try { decoded = decodeURIComponent(path); } catch { return {}; }
  const plain = decoded.replace(/\/{2,}/g, "/");
  const canonical = plain === "/index.html" || plain === "/index" ? "/" : plain;
  const name = canonical === "/" ? "index.html" : canonical.slice(1);
  if (name === "_headers" || !site.files.has(name)) return {};
  return canonical === path ? {name} : {name, redirect: canonical};
}

/** One response. `path` excludes the base path, because the staged rules are written for the site root. */
export function respond(site, {method, path, search = "", base = "/", ifNoneMatch}) {
  const {name, redirect} = resolvePath(site, path);
  const reply = (status, defaults = {}, body = Buffer.alloc(0)) =>
    ({name, status, body, headers: applyHeaders(site.rules, path, defaults)});
  if (!name) return reply(404);
  if (method !== "GET" && method !== "HEAD") return reply(405);
  if (redirect) return reply(307, {location: base + redirect.slice(1) + search});
  const etag = site.etags.get(name);
  const defaults = {"content-type": contentType(name), etag, "cache-control": revalidate};
  // The staged page already has COOP: same-origin. Opt in only on the two measurement entry points.
  if (site.measurementWorker && (name === "index.html" || name === site.measurementWorker)) {
    defaults["cross-origin-embedder-policy"] = "require-corp";
  }
  // Only a single validator is compared. A list or `*` gets the full response, as on Cloudflare.
  if (ifNoneMatch?.replace(/^W\//, "") === etag) return reply(304, defaults);
  return reply(200, defaults, method === "GET" ? site.files.get(name) : undefined);
}

/** Add what every response needs once, instead of on each request. */
export function prepare(source, {measureMemory = false} = {}) {
  const site = typeof source === "string" ? readSite(source) : source;
  const rules = parseHeaders(site.files.get("_headers").toString());
  let measurementWorker;
  if (measureMemory) {
    const cache = applyHeaders(rules, "/", {})["cache-control"];
    if (site.files.get("index.html").includes('data-preview="true"') || /\b(?:private|no-store)\b/i.test(cache)) {
      throw new Error("A private preview cannot measure public cache traffic");
    }
    const workers = [...site.assets.keys()].filter(name => /^assets\/worker\/[0-9a-f]{64}\/worker\.js$/.test(name));
    if (workers.length !== 1) throw new Error("Expected one measurement worker");
    [measurementWorker] = workers;
  }
  return {...site, measurementWorker, rules,
    etags: new Map([...site.files].map(([name, bytes]) => [name, `"${sha256(bytes).slice(0, 32)}"`]))};
}

/** The part of a request that `respond` understands, or null outside the base path. */
export function locate(target, base) {
  const [path, query] = target.split("?", 2);
  const search = query === undefined ? "" : "?" + query;
  return path.startsWith(base) ? {path: "/" + path.slice(base.length), search, base} : null;
}

export async function startServer(source, {port = 0, basePath, measureMemory = false} = {}) {
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error("Invalid HTTP port");
  const base = siteBase(basePath), entries = [], pending = new Set();
  const load = source => prepare(source, {measureMemory});
  let site = load(source);

  const server = createServer((req, res) => {
    const place = locate(req.url, base);
    const reply = place ? respond(site, {...place, method: req.method, ifNoneMatch: req.headers["if-none-match"]})
      : req.url === base.slice(0, -1) ? {status: 307, headers: {location: base}, body: Buffer.alloc(0)}
        : {status: 404, headers: {}, body: Buffer.alloc(0)};
    // Only known static names and outcomes are kept, never raw addresses, validators or request bodies.
    const entry = {name: reply.name ?? null, role: reply.name ? site.role(reply.name) : null,
      method: ["GET", "HEAD"].includes(req.method) ? req.method : "OTHER", status: reply.status,
      outcome: "pending", bodyBytes: null};
    entries.push(entry);
    const settled = new Promise(done => res.once("close", done));
    pending.add(settled);
    settled.then(() => {
      pending.delete(settled);
      if (entry.outcome === "pending") entry.outcome = "aborted";
    });
    // "finish" counts a complete server response, not proof of browser receipt. Partial sends stay unknown.
    res.once("finish", () => {
      entry.outcome = reply.status >= 400 ? "failed" : "completed";
      entry.bodyBytes = reply.body.length;
    });
    res.writeHead(reply.status, {...reply.headers,
      ...(reply.status === 304 || req.method === "HEAD" ? {} : {"content-length": reply.body.length})});
    res.end(reply.body);
  });
  server.listen(port, "127.0.0.1");
  await once(server, "listening");
  return {
    home: `http://127.0.0.1:${server.address().port}${base}`, entries,
    get site() { return site; },
    switchTo(next) { site = load(next); },
    async close() {
      if (!server.listening) return;
      const closed = once(server, "close");
      server.close();
      server.closeAllConnections();
      // Server close can precede the individual response close events after an interrupted transfer.
      await Promise.all([closed, ...pending]);
    },
  };
}
