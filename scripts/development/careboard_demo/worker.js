// This worker has a private, in-memory filesystem. Fetch only the pinned, same-origin runtime.
import {loadPyodide} from "./pyodide.mjs";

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

  // The board uses a message channel only. No service worker, external APIs or storage.
  self.fetch = () => Promise.reject(new Error("Offline demo"));
  self.onmessage = ({data: {id, method, target, headers, body}}) => {
    try {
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
