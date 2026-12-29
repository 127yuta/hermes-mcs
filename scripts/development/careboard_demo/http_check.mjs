// Compare what a server really delivers with the release it claims to be. Works on a local server and the public URL.
import {basename, dirname} from "node:path";
import {isDeepStrictEqual, parseArgs} from "node:util";
import {describe, essence, readSite, sha256, siteBase} from "./site.mjs";
import {startServer} from "./site_server.mjs";

export const AGENT = "hermes-mcs-demo-check/1.0";
const security = {
  "cross-origin-opener-policy": "same-origin", "cross-origin-resource-policy": "same-origin",
  "referrer-policy": "no-referrer", "x-content-type-options": "nosniff",
  "permissions-policy": "camera=(), display-capture=(), geolocation=(), microphone=(), payment=(), usb=()",
};
const framing = "frame-ancestors 'none'";
const workerPolicy = `default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; ${framing}`;
const revalidate = "public, max-age=0, must-revalidate";
const cacheRule = (role, name) => role !== "page" ? "public, max-age=31536000, immutable"
  : name === "index.html" ? revalidate + ", no-transform" : revalidate;
const directives = value => (value ?? "").toLowerCase().split(",").map(part => part.trim()).sort().join();
const retained = value => /(?:^|,)\s*(?:immutable\b|(?:s-maxage|max-age)\s*=\s*"?0*[1-9])/i.test(value ?? "");

// The network or the platform refused to answer. That says nothing about the release.
export class Undecided extends Error {}
export const refused = status => status === 403 || status === 429 || status >= 500;

export async function get(url, headers = {}, fetcher = fetch) {
  let reply, body;
  try {
    reply = await fetcher(url, {headers: {"User-Agent": AGENT, ...headers}, redirect: "manual", signal: AbortSignal.timeout(60000)});
    body = Buffer.from(await reply.arrayBuffer());
  } catch { throw new Undecided("unreachable"); }
  if (refused(reply.status)) throw new Undecided("refused");
  return {status: reply.status, headers: reply.headers, body};
}

/** Read the description of the release that is live at this address. */
export async function published(home, fetcher) {
  const version = await get(new URL("version.json", home), {}, fetcher);
  if (version.status !== 200) throw new Error("version");
  const name = JSON.parse(version.body).manifest;
  if (!/^assets\/manifest\/[0-9a-f]{64}\.json$/.test(name)) throw new Error("manifest");
  const manifest = await get(new URL(name, home), {}, fetcher);
  if (manifest.status !== 200) throw new Error("manifest");
  const site = describe(version.body, manifest.body);
  // The documented download starts from version.json, independently of the app's manifest.
  const {map, files, tag, generator} = site.version;
  const roads = site.assets.get(`assets/map/${map?.compressed_sha256}.sqlite.gz`);
  if (!isDeepStrictEqual(map, site.manifest.map) || map.format !== "gzip" || !roads ||
      roads.bytes !== map.compressed_bytes || roads.sha256 !== map.compressed_sha256) throw new Error("map");
  if (!Object.hasOwn(files, "NOTICE.txt") || !/^(?:HEAD|v\d+\.\d+\.\d+)$/.test(tag) ||
      !/^[0-9a-f]{40}$/.test(generator?.commit) || !/^[0-9a-f]{64}$/.test(generator?.inputs)) throw new Error("version");
  return {...site, versionBytes: version.body};
}

function missingFiles(site) {
  const absent = new Map([["api/x", "unknown api"],
    [`assets/ui/${"0".repeat(64)}/none.js`, "unknown asset"], ["_headers", "_headers"]]);
  // Probe inside every live digest folder too. A wildcard for that folder misses the all-zero probe.
  const folders = new Map([["", "unknown page"]]);
  for (const [name, {role}] of site.assets) {
    const folder = dirname(name);
    if (folder.split("/").length >= 3) folders.set(folder + "/", "missing " + role);
  }
  for (const [folder, label] of folders) {
    let leaf = "none.js";
    while (site.assets.has(folder + leaf) || Object.hasOwn(site.version.files, folder + leaf)) leaf = "_" + leaf;
    absent.set(folder + leaf, label);
  }
  return absent;
}

/** Check every file of the live release. `site` additionally fixes which release that has to be. */
export async function check(home, {site = null, fetcher = fetch} = {}) {
  const failures = [], undecided = new Set();
  const result = {schema: 1, state: "unknown", version: null, failures, requests: 0};
  const counted = (...args) => { result.requests++; return fetcher(...args); };
  const load = (name, headers) => get(new URL(name, home), headers, counted);
  // One refused file must not hide a real mismatch in the others.
  const attempt = async (name, work) => {
    try { await work((ok, code) => { if (!ok) failures.push({code, name}); }); }
    catch (error) {
      if (error instanceof Undecided) undecided.add(name);
      else failures.push({code: "invalid", name});
    }
  };
  const finish = () => {
    result.state = failures.length ? "failed" : undecided.size ? "unknown" : "passed";
    return result;
  };

  let live;
  await attempt("version.json", async expect => {
    live = await published(home, counted);
    const {tag, commit, manifest} = live.version;
    result.version = {tag, commit, manifest};
    expect(!site || live.versionBytes.equals(site.files.get("version.json")), "different_version");
  });
  if (!live || failures.length) return finish();

  const names = [...live.assets.keys(), ...Object.keys(live.version.files).filter(name => name !== "_headers"), "version.json"];
  for (const name of names) {
    const role = live.role(name), label = role === "page" ? name : `${role}/${basename(name).replace(/^[0-9a-f]{64}\./, "")}`;
    const asset = live.assets.get(name);
    const digest = asset?.sha256 ?? live.version.files[name] ?? sha256(live.versionBytes);
    await attempt(label, async expect => {
      const url = name === "index.html" ? "" : name;
      const {status, headers, body} = await load(url);
      if (status !== 200) return expect(false, "status");
      expect(sha256(body) === digest && (!asset || body.length === asset.bytes), "content");
      expect(essence(headers.get("content-type")) === live.type(name), "type");
      if (live.type(name) === "application/gzip") expect(!headers.get("content-encoding"), "content_encoding");
      const cache = directives(cacheRule(role, name));
      expect(directives(headers.get("cache-control")) === cache, "cache_control");
      expect(headers.get("content-security-policy") === (role === "worker" ? workerPolicy : framing), "content_security_policy");
      for (const [key, value] of Object.entries(security)) expect(headers.get(key) === value, key.replaceAll("-", "_"));
      const etag = headers.get("etag");
      expect(etag, "etag");
      if (etag) {
        const again = await load(url, {"If-None-Match": etag});
        expect(again.status === 304 && !again.body.length, "not_modified");
        if (again.status === 304 && again.headers.has("cache-control")) {
          expect(directives(again.headers.get("cache-control")) === cache, "cache_control");
        }
      }
    });
  }
  // A missing file must never look like a page or be remembered as missing.
  for (const [path, label] of missingFiles(live)) {
    await attempt(label, async expect => {
      const {status, headers, body} = await load(path);
      expect(status === 404, "status");
      expect(essence(headers.get("content-type")) !== "text/html" && !/<html|<!doctype/i.test(body.toString()), "html");
      expect(!retained(headers.get("cache-control")), "cache_control");
    });
  }
  await attempt("index.html", async expect => {
    const {status, headers} = await load("index.html");
    const location = headers.get("location")?.trim();
    expect(status === 307 && Boolean(location) && new URL(location, home).href === home, "redirect");
  });
  return finish();
}

export const exitCode = state => ({passed: 0, failed: 1})[state] ?? 75;

function options() {
  const {values, positionals} = parseArgs({allowPositionals: true, options: {
    site: {type: "string"}, server: {type: "string"}, "base-path": {type: "string"},
  }});
  const {server} = values;
  const basePath = values["base-path"] === undefined ? undefined : siteBase(values["base-path"]);
  if (server ? positionals.length || !["node", "cf"].includes(server) || !values.site || (server === "cf" && basePath && basePath !== "/")
    : positionals.length !== 1 || values["base-path"] !== undefined) throw new Error("Usage");
  if (!server) new URL(positionals[0]);
  return {server, site: values.site, basePath, url: positionals[0]};
}

async function main() {
  let parsed;
  try {
    parsed = options();
  } catch (error) {
    console.error("http_check: " + error.message);
    return 2;
  }
  const {server} = parsed;
  const site = parsed.site ? readSite(parsed.site) : null;
  let running;
  if (server === "node") {
    const {home, close} = await startServer(site, {basePath: parsed.basePath});
    running = {url: home, stop: close};
  } else if (server === "cf") {
    running = await (await import("./cloudflare/local.mjs")).serve(parsed.site);
  }
  try {
    // A trailing slash keeps relative names below a project path.
    const result = await check(new URL(running?.url ?? parsed.url).href.replace(/\/?$/, "/"), {site});
    console.log(JSON.stringify(result));
    return exitCode(result.state);
  } finally {
    await running?.stop();
  }
}

if (import.meta.main ?? process.argv[1] === import.meta.filename) {
  process.exitCode = await main().catch(error => {
    // Exit code 1 is reserved for a wrong release, because the deployment rolls back on it.
    console.error("http_check: " + error.message);
    return 75;
  });
}
