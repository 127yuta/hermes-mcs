// A tiny, fully synthetic site-v2 release for the tests in this folder. It has no tests of its own.
import {canonical, mediaType, sha256} from "./site.mjs";

const folders = {
  ui: {"workspace.js": "ui()", "workspace.css": "body {}", "img/icon.png": "icon"},
  shell: {"demo.js": "demo()", "demo.css": "p {}", "demo.svg": "<svg/>"},
  worker: {"worker.js": "work()", "asset_store.js": "store()", "request_gate.js": "gate()", "operations.js": "operations()"},
  runtime: {"pyodide.mjs": "load()", "pyodide.asm.wasm": "wasm", "python_stdlib.zip": "stdlib"},
};
const single = {office: ["code", "zip"], seed: ["ledger", "sqlite.gz"], map: ["roads", "sqlite.gz"]};
const keep = "Cache-Control: public, max-age=31536000, immutable";
const revalidate = "Cache-Control: public, max-age=0, must-revalidate";
const workerPolicy = ["  ! Content-Security-Policy",
  "  Content-Security-Policy: default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; frame-ancestors 'none'"];

/** `contents` replaces the text of a role, `edit` can spoil the finished documents before they are addressed. */
export function release({tag = "HEAD", contents = {}, edit = () => {}} = {}) {
  const files = new Map(), assets = {}, places = {};
  const add = (role, name, text) => {
    const bytes = Buffer.from(text);
    files.set(name, bytes);
    assets[name] = {role, sha256: sha256(bytes), bytes: bytes.length, type: mediaType(name)};
  };
  for (const [role, defaults] of Object.entries(folders)) {
    const members = {...defaults, ...contents[role]};
    places[role] = `assets/${role}/${sha256(canonical(Object.fromEntries(Object.entries(members).map(([name, text]) => [name, sha256(text)]))))}/`;
    for (const [name, text] of Object.entries(members)) add(role, places[role] + name, text);
  }
  for (const [role, [text, extension]] of Object.entries(single)) {
    const value = contents[role] ?? text;
    places[role] = `assets/${role}/${sha256(value)}.${extension}`;
    add(role, places[role], value);
  }
  const roads = assets[places.map];
  const map = {edition: "2026-12-23", center: [130.8738, 33.8805], radius: 25, bytes: 5, format: "gzip",
    compressed_bytes: roads.bytes, compressed_sha256: roads.sha256};
  const manifest = {format: "site-v2", assets, map};
  edit(manifest);
  const manifestText = canonical(manifest) + "\n", manifestName = `assets/manifest/${sha256(manifestText)}.json`;
  files.set(manifestName, Buffer.from(manifestText));
  const page = {
    "index.html": `<html><link href="${places.ui}workspace.css"><script data-manifest="${manifestName}"></script></html>`,
    "NOTICE.txt": "notice", "mcs-reactions.png": "reactions",
    "_headers": ["/*", "  Content-Security-Policy: frame-ancestors 'none'", "  Cross-Origin-Opener-Policy: same-origin",
      "  Cross-Origin-Resource-Policy: same-origin",
      "  Permissions-Policy: camera=(), display-capture=(), geolocation=(), microphone=(), payment=(), usb=()",
      "  Referrer-Policy: no-referrer", "  X-Content-Type-Options: nosniff",
      "/", "  " + revalidate + ", no-transform",
      ...["version.json", "NOTICE.txt", "mcs-reactions.png"].flatMap(name => ["/" + name, "  " + revalidate]),
      ...[...files.keys()].flatMap(name => ["/" + name, "  " + keep, ...(name.startsWith(places.worker) ? workerPolicy : [])]),
      ""].join("\n"),
  };
  for (const [name, text] of Object.entries(page)) files.set(name, Buffer.from(text));
  const version = {format: "site-v2", tag, commit: "a".repeat(40), generator: {commit: "b".repeat(40), inputs: "c".repeat(64)},
    manifest: manifestName, map, files: Object.fromEntries(Object.entries(page).map(([name, text]) => [name, sha256(text)]))};
  files.set("version.json", Buffer.from(canonical(version) + "\n"));
  return files;
}
