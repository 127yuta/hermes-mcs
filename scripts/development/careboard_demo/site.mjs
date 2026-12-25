// Read a site-v2 folder once and refuse anything its manifest and version do not describe.
import {createHash} from "node:crypto";
import {constants, lstatSync, readdirSync, readFileSync} from "node:fs";
import {extname, join, resolve} from "node:path";

const single = {office: "zip", seed: "sqlite.gz", map: "sqlite.gz", manifest: "json"};
const folders = ["ui", "shell", "worker", "runtime"];
export const roles = ["page", "manifest", ...folders, "office", "seed", "map"];
const media = {
  ".html": "text/html", ".txt": "text/plain", ".json": "application/json", ".js": "text/javascript",
  ".mjs": "text/javascript", ".css": "text/css", ".wasm": "application/wasm", ".zip": "application/zip",
  ".gz": "application/gzip", ".png": "image/png", ".svg": "image/svg+xml", ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif",
  ".ico": "image/vnd.microsoft.icon", ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
};
const hash = /^[0-9a-f]{64}$/;
const segment = /^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/;
const address = /^assets\/([a-z]+)\/([0-9a-f]{64})(?:\.([a-z.]+)|\/(.+))$/;
const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
const need = (condition, reason) => { if (!condition) throw new Error(reason); };

export const sha256 = bytes => createHash("sha256").update(bytes).digest("hex");
// The same bytes as the generator's json.dumps(sort_keys=True, separators=(",", ":")). All keys are ASCII.
export const canonical = value => JSON.stringify(value, (_, item) => record(item)
  ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : 1)) : item)
  .replace(/[\u007f-\uffff]/g, c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));

export function siteBase(path = "/") {
  need(path === "/" || path === "/hermes-mcs/", "Invalid site base path");
  return path;
}

export const mediaType = name => media[extname(name).toLowerCase()];
export const essence = type => String(type ?? "").split(";", 1)[0].trim().toLowerCase();

// Asset names are generated. Anything that does not follow the scheme is not ours to serve or trust.
function parse(name) {
  const [, role, digest, extension, path] = address.exec(name) ?? [];
  const known = single[role] ? extension === single[role]
    : folders.includes(role) && path?.split("/").every(part => segment.test(part));
  need(known, "Unexpected asset name");
  return {role, digest, path};
}

/** Names, roles and types of one release, from the two documents that describe it. */
export function describe(versionBytes, manifestBytes) {
  const version = JSON.parse(versionBytes);
  need(record(version) && version.format === "site-v2" && typeof version.tag === "string" &&
    /^[0-9a-f]{40}$/.test(version.commit) && record(version.files) && Object.hasOwn(version.files, "index.html"),
  "Invalid site version");
  const {role, digest} = parse(version.manifest);
  need(role === "manifest" && sha256(manifestBytes) === digest, "Invalid manifest address");
  const manifest = JSON.parse(manifestBytes);
  need(record(manifest) && manifest.format === "site-v2" && record(manifest.assets) && record(manifest.map),
    "Invalid site manifest");

  const assets = new Map([[version.manifest,
    {role: "manifest", sha256: digest, bytes: manifestBytes.length, type: "application/json"}]]);
  const members = new Map(), found = new Set();
  for (const [name, asset] of Object.entries(manifest.assets)) {
    const {role, digest, path} = parse(name);
    need(record(asset) && asset.role === role && role !== "manifest" && hash.test(asset.sha256) &&
      Number.isSafeInteger(asset.bytes) && asset.bytes > 0 && essence(asset.type) === mediaType(name),
    "Invalid manifest asset");
    if (single[role]) need(!found.has(role) && asset.sha256 === digest, "Invalid asset digest");
    else {
      const folder = `assets/${role}/${digest}`;
      if (!members.has(folder)) members.set(folder, {digest, files: {}});
      members.get(folder).files[path] = asset.sha256;
    }
    found.add(role);
    assets.set(name, asset);
  }
  need(["office", "seed", "map", ...folders].every(role => found.has(role)), "Missing site asset");
  for (const {digest, files} of members.values()) need(sha256(canonical(files)) === digest, "Invalid folder digest");
  for (const [name, digest] of Object.entries(version.files)) {
    need(name.split("/").every(part => segment.test(part)) && hash.test(digest) &&
      !["version.json", "assets", "_redirects"].includes(name.split("/", 1)[0]) &&
      (name === "_headers" || mediaType(name)), "Invalid page file");
  }
  return {
    version, manifest, assets,
    role: name => assets.get(name)?.role ?? "page",
    type: name => essence(assets.get(name)?.type ?? mediaType(name)),
  };
}

function read(path) {
  const stat = lstatSync(path);
  need(stat.isFile() && stat.nlink === 1, "Unexpected site entry");
  return readFileSync(path, {flag: constants.O_RDONLY | constants.O_NOFOLLOW});
}

function list(root, prefix = "") {
  return readdirSync(join(root, prefix), {withFileTypes: true}).flatMap(entry =>
    entry.isDirectory() ? list(root, prefix + entry.name + "/") : [prefix + entry.name]);
}

/** Every file is held in memory, so a check and the server it drives always use the same bytes. */
export function readSite(site) {
  const root = resolve(site);
  need(lstatSync(root).isDirectory(), "Expected a regular site directory");
  return fromFiles(new Map(list(root).map(name => [name, read(join(root, name))])));
}

export function fromFiles(files) {
  need(files.has("version.json"), "Missing site version");
  const manifest = JSON.parse(files.get("version.json")).manifest;
  need(files.has(manifest), "Missing site manifest");
  const site = describe(files.get("version.json"), files.get(manifest));
  const expected = new Map([...site.assets].map(([name, asset]) => [name, asset.sha256]));
  for (const [name, digest] of Object.entries(site.version.files)) expected.set(name, digest);
  need(expected.has("_headers"), "Missing site headers");
  need(files.size === expected.size + 1, "Unexpected or missing site file");
  for (const [name, digest] of expected) need(files.has(name) && sha256(files.get(name)) === digest, "Damaged site file: " + name);
  for (const [name, asset] of site.assets) need(files.get(name).length === asset.bytes, "Invalid asset size");
  return {...site, files};
}

/** The same release with one more comment in its stylesheet, addressed as the generator would. */
export function withStyle(site) {
  const {version, manifest} = structuredClone({version: site.version, manifest: site.manifest});
  const files = new Map(site.files);
  const names = Object.keys(manifest.assets).filter(name => manifest.assets[name].role === "ui");
  const style = names.find(name => name.endsWith(".css"));
  need(style, "Missing workspace stylesheet");
  const bytes = Buffer.concat([files.get(style), Buffer.from("\n/* UI update */\n")]);
  files.set(style, bytes);
  Object.assign(manifest.assets[style], {sha256: sha256(bytes), bytes: bytes.length});
  const old = parse(style).digest;
  const digest = sha256(canonical(Object.fromEntries(names.map(name => [parse(name).path, manifest.assets[name].sha256]))));
  for (const name of names) {
    const moved = name.replace(old, digest);
    manifest.assets[moved] = manifest.assets[name];
    files.set(moved, files.get(name));
    delete manifest.assets[name];
    files.delete(name);
  }
  const manifestBytes = Buffer.from(canonical(manifest) + "\n"), manifestDigest = sha256(manifestBytes);
  files.delete(version.manifest);
  const previous = parse(version.manifest).digest;
  version.manifest = `assets/manifest/${manifestDigest}.json`;
  files.set(version.manifest, manifestBytes);
  for (const name of ["index.html", "_headers"]) {
    const text = files.get(name).toString().replaceAll(old, digest).replaceAll(previous, manifestDigest);
    files.set(name, Buffer.from(text));
    version.files[name] = sha256(text);
  }
  files.set("version.json", Buffer.from(canonical(version) + "\n"));
  return fromFiles(files);
}
