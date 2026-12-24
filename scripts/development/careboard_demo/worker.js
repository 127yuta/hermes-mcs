// This worker has a private, in-memory filesystem. Fetch only the pinned, same-origin runtime.
import {loadPyodide} from "./pyodide.mjs";

async function installMap(py, response) {
  if (!response.ok) throw new Error("Missing map");
  const data = response.body.pipeThrough(new DecompressionStream("gzip"));
  const bytes = new Uint8Array(await new Response(data).arrayBuffer());
  py.FS.writeFile("/demo/map.sqlite", bytes, {canOwn: true});
  py.runPython("browser.install_map()");
}

async function start() {
  const base = new URL("./", import.meta.url);
  const [py, office] = await Promise.all([
    loadPyodide({indexURL: base.href, stdLibURL: new URL("python_stdlib.zip", base).href}),
    fetch(new URL("office.zip", base), {credentials: "omit", redirect: "error"}).then(reply => {
      if (!reply.ok) throw new Error("Missing demo resources");
      return reply.arrayBuffer();
    })
  ]);
  postMessage({stage: "office"});
  py.unpackArchive(office, "zip", {extractDir: "/app"});
  py.runPython("import sys; sys.path.insert(0, '/app'); import browser");
  const request = py.runPython("browser.request");
  const actor = py.runPython("browser.actor");

  // This fixed asset starts loading before the first interaction. No address or viewport is sent.
  const map = fetch(new URL("kitakyushu.sqlite.gz", base), {credentials: "omit", redirect: "error"})
    .then(response => installMap(py, response))
    .then(() => postMessage({stage: "map", loaded: true}))
    .catch(() => postMessage({stage: "map", loaded: false}));
  // The board uses a message channel only. No service worker, external APIs or storage.
  self.fetch = () => Promise.reject(new Error("Offline demo"));
  self.onmessage = async ({data: {id, method, target, headers, body}}) => {
    try {
      if (target.startsWith("api/hc/route.") || target.startsWith("api/hc/map.")) await map;
      const result = JSON.parse(request(method, target, JSON.stringify(headers), body));
      postMessage({id, result});
    } catch {
      postMessage({id, result: {status: 500, headers: {"Content-Type": "application/json"},
        body: '{"error":"demo_request_failed"}'}});
    }
  };
  postMessage({stage: "ready", actor, example: py.runPython("browser.example")});
}

start().catch(() => postMessage({stage: "failed"}));
