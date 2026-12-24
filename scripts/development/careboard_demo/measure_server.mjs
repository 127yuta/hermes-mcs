// HTTP fixture for browser measurements. Serve a snapshot so each digest describes the bytes sent.
import {createHash} from "node:crypto";
import {once} from "node:events";
import {createServer} from "node:http";
import {assetName, siteBase, stagedSite} from "./asset_types.mjs";

const cacheControl = "public, max-age=0, must-revalidate";

function asset(bytes) {
  const sha256 = createHash("sha256").update(bytes).digest("hex");
  return {bytes, sha256, etag: '"' + sha256 + '"'};
}

// Only record known static names and outcomes, never raw URLs, validators, cookies or request bodies.
function serve(req, res, {files, types, prefix, host, entries}) {
  const name = assetName(req.url, prefix, types);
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
    mime: file ? types.get(name) : null, sha256: file ? file.sha256 : null,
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

export async function startServer(site, {port = 0, basePath} = {}) {
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error("Invalid HTTP port");
  const prefix = siteBase(basePath), {version, types, snapshot} = stagedSite(site);
  const files = new Map(), entries = [];
  for (const [name, bytes] of snapshot()) files.set(name, asset(bytes));
  // Only change the release UI, never the fixed demo.css wrapper.
  const stylesheet = files.has("workspace.css") ? "workspace.css"
    : Object.keys(version?.bundle?.ui ?? {}).find(name => types.get(name) === "text/css");
  const css = files.get(stylesheet);
  const pending = new Set();
  const server = createServer((req, res) => {
    serve(req, res, {files, types, prefix, host, entries});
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
      const changed = files.get(stylesheet) === css;
      files.set(stylesheet, changed ? asset(Buffer.concat([css.bytes, Buffer.from("\n/* UI update */\n")])) : css);
      return changed;
    },
    uiDownloaded(requests) {
      const updated = files.get(stylesheet);
      return updated !== css && requests.some(entry => entry.name === stylesheet && entry.sha256 === updated.sha256 &&
        entry.outcome === "completed" && entry.status === 200 && entry.method === "GET" && entry.bodyBytes === updated.bytes.length);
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
