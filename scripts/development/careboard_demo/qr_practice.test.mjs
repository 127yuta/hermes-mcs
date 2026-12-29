import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const demoHtml = readFileSync(new URL("./demo.html", import.meta.url), "utf8");
const demoJs = readFileSync(new URL("./demo.js", import.meta.url), "utf8");
const workerJs = readFileSync(new URL("./worker.js", import.meta.url), "utf8");
const demoCss = readFileSync(new URL("./demo.css", import.meta.url), "utf8");

test("demo UI wires synthetic QR review, document draft handoff, watermark, and delivery refusal", () => {
  assert.match(demoHtml, /data-path="qr"/);
  assert.match(demoHtml, /合成QR解析と文書ドラフトを試す/);
  assert.match(demoJs, /case "qr": return openQrPractice\(\);/);
  assert.match(demoJs, /type: "qr_practice"/);
  assert.match(demoJs, /demo_delivery_refused/);
  assert.match(demoJs, /demo-watermark/);
  assert.match(workerJs, /POST api\/demo\/qr-practice/);
  assert.match(workerJs, /browser\.qr_practice/);
  assert.match(demoCss, /\.demo-watermark/);
  assert.match(demoCss, /\.demo-preview-banner/);
});

test("demo.js uses credentials: same-origin only when data-preview='true' and credentials: omit for public", () => {
  function boot(dataset) {
    const workerCalls = [];
    const posted = [];
    const element = () => ({
      hidden: false, disabled: false, open: false, textContent: "", returnValue: "",
      dataset: {},
      classList: {toggle() {}},
      setAttribute() {},
      addEventListener() {},
      querySelector: () => ({textContent: ""}),
      querySelectorAll: () => [],
      showModal() { this.open = true; },
      close() { this.open = false; },
      getBoundingClientRect: () => ({bottom: 0}),
    });
    const ids = Object.fromEntries(["demo-welcome", "demo-status", "demo-start", "demo-confirm", "demo-help", "demo-reset",
      "demo-retry", "demo-open", "demo-close", "demo-notice", "demo-notice-action", "demo-notice-close", "demo-map",
      "demo-course", "demo-guide", "demo-hint", "demo-prev", "demo-next", "demo-pause", "demo-omitted", "demo-download"]
      .map(id => [id, element()]));
    class FakeWorker {
      constructor(url, opts) { workerCalls.push({url: String(url), opts}); }
      postMessage(msg) { posted.push(msg); }
      terminate() {}
    }
    const sandbox = {
      URL, Headers, Response, Uint8Array, atob, setTimeout: () => 1, clearTimeout() {},
      setInterval: () => 1, clearInterval() {}, performance: {now: () => 0},
      requestAnimationFrame: () => 1, cancelAnimationFrame() {},
      Worker: FakeWorker,
      location: {href: "https://pr-1470.preview.example.invalid/", hash: "", search: "", reload() {}},
      history: {replaceState() {}},
      addEventListener() {},
      document: {
        currentScript: {src: "https://pr-1470.preview.example.invalid/assets/shell/demo.js", dataset},
        getElementById: id => ids[id],
        querySelector: () => ({href: ""}),
        querySelectorAll: () => [],
        addEventListener() {},
      },
    };
    sandbox.globalThis = sandbox;
    vm.runInContext(demoJs, vm.createContext(sandbox));
    return {workerCalls, posted};
  }

  const pub = boot({worker: "worker.js", manifest: "manifest.json"});
  assert.equal(pub.workerCalls[0].opts.credentials, "omit");
  assert.deepEqual({...pub.posted[0]}, {type: "start", manifest: "manifest.json"});

  const prev = boot({worker: "worker.js", manifest: "manifest.json", preview: "true"});
  assert.equal(prev.workerCalls[0].opts.credentials, "same-origin");
  assert.deepEqual({...prev.posted[0]}, {type: "start", manifest: "manifest.json", preview: true});
});
