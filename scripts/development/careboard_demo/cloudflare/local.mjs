// Serve a staged site with the pinned wrangler on this machine. No account, no credentials, no upload.
import {spawn} from "node:child_process";
import {once} from "node:events";
import {copyFileSync, existsSync, mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join, resolve} from "node:path";
import {fileURLToPath} from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const deadline = 60000;

function program() {
  const installed = join(here, "node_modules/wrangler/bin/wrangler.js");
  const path = existsSync(installed) ? installed : process.env.CAREBOARD_WRANGLER;
  if (!path) throw new Error("wrangler is not installed");
  return resolve(path);
}

export async function serve(site) {
  const wrangler = program();
  const home = mkdtempSync(join(tmpdir(), "careboard-wrangler-"));
  const cleanup = () => rmSync(home, {recursive: true, force: true});
  let child;
  try {
    // wrangler writes its state beside its configuration, so give it a private copy.
    const config = join(home, "wrangler.jsonc");
    copyFileSync(join(here, "wrangler.jsonc"), config);
    // Never pass credentials on. Only this short list reaches the child process.
    const env = {PATH: process.env.PATH, HOME: home, TMPDIR: tmpdir(), CI: "1", WRANGLER_SEND_METRICS: "false",
      WRANGLER_HIDE_BANNER: "true", CLOUDFLARE_CF_FETCH_ENABLED: "false"};
    child = spawn(process.execPath, [wrangler, "dev", "--config", config, "--assets", resolve(site),
      "--ip", "127.0.0.1", "--port", "0", "--inspector-port", "0", "--show-interactive-dev-session=false"],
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
      timer = setTimeout(() => fail(new Error("wrangler dev did not start in time")), deadline);
      const read = chunk => {
        log += chunk;
        const ready = /Ready on (http:\/\/127\.0\.0\.1:\d+)/.exec(log);
        if (ready) done(ready[1] + "/");
      };
      child.stdout.on("data", read);
      child.stderr.on("data", read);
      child.once("error", fail);
      child.once("exit", code => fail(new Error(`wrangler dev stopped (${code})`)));
    });
    // wrangler only warns about a bad rule and then serves without it.
    if (/invalid header rule/i.test(log)) throw new Error("wrangler rejected a header rule");
    return {url, stop};
  } catch (error) {
    await stop();
    throw error;
  } finally {
    clearTimeout(timer);
  }
}
