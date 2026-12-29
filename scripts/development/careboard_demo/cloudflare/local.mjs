// Exercise the assets emitted by cf itself on an isolated, local Workers runtime.
import {spawn, execFileSync} from "node:child_process";
import {once} from "node:events";
import {copyFileSync, mkdtempSync, readFileSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join, resolve} from "node:path";
import {fileURLToPath} from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const deadline = 60000;
const ALLOWED_WORKER_KEYS = new Set(["name", "compatibilityDate", "workersDev", "previewUrls", "observability", "assets"]);
const ALLOWED_ASSET_KEYS = new Set(["htmlHandling", "notFoundHandling"]);

/** Refuse any dynamic Worker entry, binding, preview URL, observability, or SPA fallback. */
export function validateWorkerConfig(config) {
  if (!config || typeof config !== "object" || Array.isArray(config)) {
    throw new Error("Invalid Worker config");
  }
  const keys = Object.keys(config);
  if (keys.length !== ALLOWED_WORKER_KEYS.size || keys.some(key => !ALLOWED_WORKER_KEYS.has(key))) {
    throw new Error("Unexpected Worker config keys");
  }
  if (typeof config.name !== "string" || !/^[a-z0-9-]{1,63}$/.test(config.name)) {
    throw new Error("Invalid Worker name");
  }
  if (typeof config.compatibilityDate !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(config.compatibilityDate)) {
    throw new Error("Invalid compatibilityDate");
  }
  if (config.workersDev !== true || config.previewUrls !== false) {
    throw new Error("Unexpected Worker URL exposure");
  }
  const obs = config.observability;
  if (!obs || typeof obs !== "object" || Array.isArray(obs) || Object.keys(obs).length !== 1 || obs.enabled !== false) {
    throw new Error("Observability must remain disabled");
  }
  const assets = config.assets;
  if (!assets || typeof assets !== "object" || Array.isArray(assets)) {
    throw new Error("Missing assets config");
  }
  const assetKeys = Object.keys(assets);
  if (assetKeys.length !== ALLOWED_ASSET_KEYS.size || assetKeys.some(key => !ALLOWED_ASSET_KEYS.has(key))) {
    throw new Error("Unexpected assets config keys");
  }
  if (assets.htmlHandling !== "auto-trailing-slash" || assets.notFoundHandling !== "none") {
    throw new Error("Unexpected static assets handling");
  }
  return config;
}

async function local(site, config) {
  const {Miniflare, Log, LogLevel} = await import("miniflare");
  copyFileSync(config, "cloudflare.config.ts");
  execFileSync(process.execPath, [join(here, "node_modules/cf/bin/cf"), "deploy", site, "--dry-run", "--no-provision"],
    {stdio: ["ignore", "pipe", "pipe"], timeout: deadline});
  const output = resolve(".cloudflare/output/v1/workers/default");
  const {name, compatibilityDate, assets} = validateWorkerConfig(
    JSON.parse(readFileSync(join(output, "worker.config.json"), "utf8")));
  // Miniflare 5 requires a module even for assets-only projects. It has no handler or route.
  const manifest = {mainModule: "empty.mjs", modules: {"empty.mjs": {type: "esm", contents: "export default {};"}}};
  const server = new Miniflare({host: "127.0.0.1", port: 0, cf: false, log: new Log(LogLevel.WARN),
    workers: [{config: {name, compatibilityDate, manifest,
      assets: {...assets, directory: join(output, "assets"), hasUserWorker: false}}}]});
  process.once("SIGTERM", () => server.dispose().then(() => process.exit(0)));
  console.log("Ready on", (await server.ready).origin);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  await local(process.argv[2], process.argv[3]);
}

export async function serve(site, config = join(here, "cloudflare.config.ts")) {
  const home = mkdtempSync(join(tmpdir(), "careboard-cf-"));
  const cleanup = () => rmSync(home, {recursive: true, force: true});
  let child;
  try {
    const env = {PATH: process.env.PATH, HOME: home, TMPDIR: tmpdir(), CI: "true", CF_SEND_TELEMETRY: "false"};
    child = spawn(process.execPath, [fileURLToPath(import.meta.url), resolve(site), resolve(config)],
      {cwd: home, env, detached: true, stdio: ["ignore", "pipe", "pipe"]});
  } catch (error) {
    cleanup();
    throw error;
  }
  const closed = once(child, "close");
  // The server itself is a grandchild, so signals must reach the whole process group.
  const kill = signal => {
    if (!child.pid) return;
    try { process.kill(-child.pid, signal); } catch (error) { if (error.code !== "ESRCH") throw error; }
  };
  const leave = () => { kill("SIGKILL"); cleanup(); };
  const interrupted = () => process.exit(130);
  process.once("exit", leave);
  for (const signal of ["SIGINT", "SIGTERM"]) process.once(signal, interrupted);
  let stopped = false;
  const stop = async () => {
    if (stopped) return;
    stopped = true;
    try {
      kill("SIGTERM");
      const timer = setTimeout(() => kill("SIGKILL"), 5000);
      try {
        await closed;
      } finally {
        clearTimeout(timer);
      }
    } finally {
      process.off("exit", leave);
      for (const signal of ["SIGINT", "SIGTERM"]) process.off(signal, interrupted);
      cleanup();
    }
  };
  let log = "", timer;
  try {
    const url = await new Promise((done, fail) => {
      timer = setTimeout(() => fail(new Error("Local Workers runtime did not start in time")), deadline);
      const read = chunk => {
        log += chunk;
        const ready = /Ready on (http:\/\/127\.0\.0\.1:\d+)/.exec(log);
        if (ready) done(ready[1] + "/");
      };
      child.stdout.on("data", read);
      child.stderr.on("data", read);
      child.once("error", fail);
      child.once("exit", code => fail(new Error(`Local Workers runtime stopped (${code})`)));
    });
    // Miniflare only warns about a bad rule and then serves without it.
    if (/invalid header rule/i.test(log)) throw new Error("Miniflare rejected a header rule");
    return {url, stop};
  } catch (error) {
    await stop();
    throw error;
  } finally {
    clearTimeout(timer);
  }
}
