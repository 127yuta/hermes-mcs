import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import test from "node:test";
import {fileURLToPath} from "node:url";
import {validateWorkerConfig} from "./cloudflare/local.mjs";

const cloudflareDir = fileURLToPath(new URL("./cloudflare/", import.meta.url));
const exactVersion = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

function loadWorkerConfig() {
  const raw = readFileSync(join(cloudflareDir, "cloudflare.config.ts"), "utf8");
  const prefix = "export default ";
  const suffix = ";\n";
  assert(raw.startsWith(prefix) && raw.endsWith(suffix), "cloudflare.config.ts must be a plain literal export");
  return JSON.parse(raw.slice(prefix.length, -suffix.length)).worker;
}

test("repository Cloudflare settings stay static-only and pinned", () => {
  const site = JSON.parse(readFileSync(join(cloudflareDir, "site.json"), "utf8"));
  const worker = validateWorkerConfig(loadWorkerConfig());
  assert.equal(worker.name, site.worker);
  assert.match(site.url, /^https:\/\/[a-z0-9.-]+\/$/);

  const pkg = JSON.parse(readFileSync(join(cloudflareDir, "package.json"), "utf8"));
  const lock = JSON.parse(readFileSync(join(cloudflareDir, "package-lock.json"), "utf8"));
  assert.equal(pkg.private, true);
  assert.deepEqual(Object.keys(pkg.devDependencies).sort(), ["cf", "miniflare"]);
  for (const [name, version] of Object.entries(pkg.devDependencies)) {
    assert.match(version, exactVersion, `${name} must be pinned to an exact version`);
    assert.equal(lock.packages[`node_modules/${name}`]?.version, version, `${name} lockfile mismatch`);
  }
});

test("validateWorkerConfig rejects dynamic entries, bindings, paid features and SPA fallback", () => {
  const base = loadWorkerConfig();
  assert.deepEqual(validateWorkerConfig(structuredClone(base)), base);

  const mutations = [
    ["dynamic main entry", cfg => { cfg.main = "worker.js"; }],
    ["run_worker_first", cfg => { cfg.assets.run_worker_first = true; }],
    ["SPA fallback", cfg => { cfg.assets.notFoundHandling = "single-page-application"; }],
    ["404 page instead of none", cfg => { cfg.assets.notFoundHandling = "404-page"; }],
    ["preview URLs enabled", cfg => { cfg.previewUrls = true; }],
    ["workers.dev disabled", cfg => { cfg.workersDev = false; }],
    ["observability enabled", cfg => { cfg.observability = {enabled: true}; }],
    ["KV binding", cfg => { cfg.kvNamespaces = [{binding: "KV", id: "0"}]; }],
    ["D1 binding", cfg => { cfg.d1Databases = [{binding: "DB", database_id: "0"}]; }],
    ["R2 binding", cfg => { cfg.r2Buckets = [{binding: "BUCKET", bucket_name: "b"}]; }],
    ["route binding", cfg => { cfg.routes = [{pattern: "example.invalid/*"}]; }],
    ["analytics binding", cfg => { cfg.analyticsEngineDatasets = [{binding: "AE"}]; }],
    ["extra assets key", cfg => { cfg.assets.binding = "ASSETS"; }],
  ];
  for (const [label, mutate] of mutations) {
    const mutated = structuredClone(base);
    mutate(mutated);
    assert.throws(() => validateWorkerConfig(mutated), label);
  }
});
