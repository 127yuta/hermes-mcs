// Both browser checks use the same staged bytes and public names. Never resolve a request as a disk path.
import {constants, lstatSync, readdirSync, readFileSync} from "node:fs";
import {extname, join, resolve} from "node:path";

const legacy = JSON.parse(readFileSync(new URL("./artifact_files.json", import.meta.url)));
const legacyUI = new Set(["workspace.js", "workspace.css", "mcs-reactions.png"]);
const groups = ["application", "seed", "map", "map_metadata", "runtime", "shell"];
// Mirrors ui_assets.media_type. The page itself always belongs to the fixed files.
const media = {
  ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
  ".png": "image/png", ".svg": "image/svg+xml", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
  ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif", ".ico": "image/x-icon",
  ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
};
const segment = /^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/;
const restricted = /^(developer|admin|enroll)([._-]|$)/i;
const record = value => value !== null && typeof value === "object" && !Array.isArray(value);

export function assetTypes(version) {
  if (!record(version)) throw new Error("Invalid site version");
  if (!Object.hasOwn(version, "bundle")) return new Map(Object.entries(legacy));
  const bundle = version.bundle;
  if (!record(bundle) || Object.keys(bundle).length !== 3 || bundle.format !== "office-v1" ||
      !record(bundle.ui) || !Object.hasOwn(bundle.ui, "workspace.js") ||
      !record(bundle.hashes) || Object.keys(bundle.hashes).length !== groups.length ||
      !groups.every(key => typeof bundle.hashes[key] === "string" && /^[0-9a-f]{64}$/.test(bundle.hashes[key]))) {
    throw new Error("Invalid site bundle");
  }
  const types = new Map(Object.entries(legacy).filter(([name]) => !legacyUI.has(name)));
  const files = new Set([...types.keys()].map(name => name.toLowerCase())), directories = new Set();
  for (const [name, mime] of Object.entries(bundle.ui)) {
    const key = name.toLowerCase();
    if (typeof mime !== "string" || media[extname(key)] !== mime ||
        name.split("/").some(part => !segment.test(part) || restricted.test(part))) {
      throw new Error("Invalid UI asset");
    }
    // A file cannot also be another file's directory, regardless of order or filesystem case rules.
    if (files.has(key) || directories.has(key)) throw new Error("Conflicting UI asset");
    for (let i = key.indexOf("/"); i !== -1; i = key.indexOf("/", i + 1)) {
      const parent = key.slice(0, i);
      if (files.has(parent)) throw new Error("Conflicting UI asset");
      directories.add(parent);
    }
    files.add(key);
    types.set(name, mime);
  }
  return types;
}

export function siteBase(path = "/hermes-mcs/") {
  if (path !== "/" && path !== "/hermes-mcs/") throw new Error("Invalid site base path");
  return path;
}

export function assetName(url, home, types) {
  if (!url.startsWith(home)) return null;
  const name = url.slice(home.length).split("?", 1)[0] || "index.html";
  return types.has(name) ? name : null;
}

function readAsset(path) {
  const stat = lstatSync(path);
  if (!stat.isFile() || stat.nlink !== 1) throw new Error("Unexpected site entry");
  const bytes = readFileSync(path, {flag: constants.O_RDONLY | constants.O_NOFOLLOW});
  if (!bytes.length) throw new Error("Empty site file");
  return bytes;
}

// Measurements need the version before creating their report. Defer the full snapshot until server start.
export function stagedSite(site) {
  const root = resolve(site);
  if (!lstatSync(root).isDirectory()) throw new Error("Expected a regular site directory");
  const path = join(root, "version.json");
  const metadata = lstatSync(path, {throwIfNoEntry: false}) && readAsset(path);
  const version = metadata && JSON.parse(metadata);
  const types = assetTypes(metadata ? version : {});
  function snapshot() {
    const files = new Map(), pending = [""];
    while (pending.length) {
      const prefix = pending.pop();
      for (const entry of readdirSync(join(root, prefix), {withFileTypes: true})) {
        const name = prefix + entry.name;
        if (entry.isDirectory() && [...types.keys()].some(file => file.startsWith(name + "/"))) {
          pending.push(name + "/");
          continue;
        }
        if (!entry.isFile() || !types.has(name)) throw new Error("Unexpected site entry");
        files.set(name, name === "version.json" ? metadata : readAsset(join(root, name)));
      }
    }
    if (!files.has("index.html")) throw new Error("Missing site index");
    if (version && files.size !== types.size) throw new Error("Missing site file");
    return files;
  }
  return {version, types, snapshot};
}
