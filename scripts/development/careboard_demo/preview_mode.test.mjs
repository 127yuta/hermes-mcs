import assert from "node:assert/strict";
import {createHash, webcrypto} from "node:crypto";
import test from "node:test";
import {assetStore} from "./asset_store.js";

const root = "https://pr-1470.preview.example.invalid/";
const content = text => new TextEncoder().encode(text);
const text = bytes => new TextDecoder().decode(bytes);
function asset(value, role = "map", type = "application/gzip") {
  const sha256 = createHash("sha256").update(value).digest("hex");
  return {url: `assets/${role}/${sha256}.sqlite.gz`, sha256, bytes: content(value).length, type};
}

function spyCaches() {
  let touched = 0;
  return {
    get touched() { return touched; },
    async open() { touched += 1; throw new Error("Cache Storage must not be used in preview mode"); },
  };
}

test("preview assetStore uses same-origin credentials, no-store, and never touches Cache Storage", async () => {
  const calls = [];
  const caches = spyCaches();
  const map = asset("roads");
  const store = assetStore(root, {
    preview: true,
    caches,
    subtle: webcrypto.subtle,
    fetch: async (address, init) => {
      calls.push({address, ...init});
      return {
        status: 200,
        type: "basic",
        redirected: false,
        headers: new Headers({"content-type": "application/gzip"}),
        arrayBuffer: async () => content("roads").buffer,
      };
    },
  });

  assert.equal(text(await store.kept(map)), "roads");
  assert.equal(caches.touched, 0);
  assert.deepEqual(calls, [{
    address: root + map.url,
    cache: "no-store",
    credentials: "same-origin",
    redirect: "error",
    referrerPolicy: "no-referrer",
  }]);
});

test("preview assetStore rejects 401/403, redirects, Access login HTML, and cross-origin URLs without caching", async () => {
  const map = asset("roads");
  const caches = spyCaches();
  const badReplies = [
    ["401 expired", {status: 401, type: "basic", redirected: false, headers: new Headers()}],
    ["403 revoked", {status: 403, type: "basic", redirected: false, headers: new Headers()}],
    ["Access login HTML", {status: 200, type: "basic", redirected: false, headers: new Headers({"content-type": "text/html; charset=utf-8"})}],
    ["redirected", {status: 200, type: "basic", redirected: true, headers: new Headers()}],
  ];

  for (const [label, reply] of badReplies) {
    let count = 0;
    const store = assetStore(root, {
      preview: true,
      caches,
      subtle: webcrypto.subtle,
      pause: async () => {},
      fetch: async () => { count += 1; return {...reply, arrayBuffer: async () => content("<html>login</html>").buffer}; },
    });
    await assert.rejects(store.kept(map), err => err.reason === "auth", label);
    assert.equal(count, 1, `${label}: auth refusal must not retry`);
    assert.equal(caches.touched, 0, `${label}: must not save login HTML to Cache Storage`);
  }

  const crossOrigin = assetStore(root, {
    preview: true,
    caches,
    subtle: webcrypto.subtle,
    fetch: async () => { throw new Error("must not fetch cross-origin"); },
  });
  await assert.rejects(
    crossOrigin.kept({...map, url: "https://other.example.invalid/asset.gz"}),
    err => err.reason === "integrity",
  );
});
