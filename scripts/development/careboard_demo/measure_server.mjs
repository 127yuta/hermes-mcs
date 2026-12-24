// HTTP fixture for browser measurements. Serve a snapshot so each digest describes the bytes sent.
import {createHash} from "node:crypto";
import {once} from "node:events";
import {constants, lstatSync, readdirSync, readFileSync} from "node:fs";
import {createServer} from "node:http";
import {join, resolve} from "node:path";

const mimeTypes = JSON.parse(readFileSync(new URL("./artifact_files.json", import.meta.url), "utf8"));
const prefix = "/hermes-mcs/";
const cacheControl = "public, max-age=0, must-revalidate";

function asset(bytes) {
  const sha256 = createHash("sha256").update(bytes).digest("hex");
  return {bytes, sha256, etag: '"' + sha256 + '"'};
}

function snapshot(site) {
  if (!lstatSync(site).isDirectory()) throw new Error("Expected a regular site directory");
  const files = new Map();
  for (const file of readdirSync(site, {withFileTypes: true})) {
    if (!file.isFile() || !Object.hasOwn(mimeTypes, file.name)) throw new Error("Unexpected site entry");
    const bytes = readFileSync(join(site, file.name), {flag: constants.O_RDONLY | constants.O_NOFOLLOW});
    if (!bytes.length) throw new Error("Empty site file");
    files.set(file.name, asset(bytes));
  }
  if (!files.has("index.html")) throw new Error("Missing site index");
  return files;
}

// Only record known static names and outcomes, never raw URLs, validators, cookies or request bodies.
function serve(req, res, files, host, entries) {
  const path = req.url.split("?", 1)[0];
  const key = path.startsWith(prefix) ? path.slice(prefix.length) || "index.html" : null;
  const name = Object.hasOwn(mimeTypes, key) ? key : null;
  const method = ["GET", "HEAD"].includes(req.method) ? req.method : "OTHER";
  const file = req.headers.host === host && method !== "OTHER" && files.get(name);
  const condition = req.headers["if-none-match"];
  const matched = Boolean(file && condition?.split(",").some(value => {
    const tag = value.trim();
    return tag === "*" || tag.replace(/^W\//, "") === file.etag;
  }));
  const status = req.headers.host !== host ? 421 : method === "OTHER" ? 405 : !file ? 404 : matched ? 304 : 200;
  const entry = {
    name, method, status, outcome: "pending", bodyBytes: null,
    mime: file ? mimeTypes[name] : null, sha256: file ? file.sha256 : null,
    cacheControl: file ? cacheControl : "no-store", ifNoneMatch: condition !== undefined, matched,
  };
  entries.push(entry);
  // "finish" counts a complete server response, not proof of browser receipt. Partial sends stay unknown.
  const body = status === 200 && method === "GET" ? file.bytes : undefined;
  res.once("finish", () => {
    entry.outcome = status >= 400 ? "failed" : "completed";
    entry.bodyBytes = body?.length ?? 0;
  });
  res.once("close", () => {
    if (entry.outcome === "pending") entry.outcome = "aborted";
  });
  res.statusCode = status;
  res.setHeader("Cache-Control", entry.cacheControl);
  if (file) {
    res.setHeader("ETag", file.etag);
    res.setHeader("Content-Type", entry.mime);
    if (!matched) res.setHeader("Content-Length", file.bytes.length);
  } else {
    if (status === 405) res.setHeader("Allow", "GET, HEAD");
    res.setHeader("Content-Length", 0);
  }
  res.end(body);
}

export async function startServer(site, {port = 0} = {}) {
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error("Invalid HTTP port");
  const files = snapshot(resolve(site)), entries = [];
  const css = files.get("workspace.css");
  const pending = new Set();
  const server = createServer((req, res) => {
    serve(req, res, files, host, entries);
    const settled = new Promise(done => res.once("close", done));
    pending.add(settled);
    settled.then(() => pending.delete(settled));
  });
  server.listen(port, "127.0.0.1");
  await once(server, "listening");
  const host = "127.0.0.1:" + server.address().port;
  return {
    home: "http://" + host + prefix, entries, cacheControl,
    get files() {
      return [...files].map(([path, file]) => ({path, sha256: file.sha256, bytes: file.bytes.length}));
    },
    updateUI() {
      if (!css) throw new Error("Missing workspace stylesheet");
      const changed = files.get("workspace.css") === css;
      files.set("workspace.css", changed ? asset(Buffer.concat([css.bytes, Buffer.from("\n/* UI update */\n")])) : css);
      return changed;
    },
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
