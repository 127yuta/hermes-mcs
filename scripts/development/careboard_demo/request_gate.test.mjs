import assert from "node:assert/strict";
import test from "node:test";
import {createGate} from "./request_gate.js";

const limits = {target: 200, query_fields: 3, body: 20, large_body: 40, header: 16, search_header: 30, pending: 2};
const operations = {
  schema: 1, limits,
  allow: ["GET api/chats", "GET api/hc/map-status", "GET api/hc/notifications.poll", "POST api/hc/pharmacy/rx.create",
    "POST api/hc/route.map", "POST api/hc/save_note"],
  needs_map: ["POST api/hc/route.map"],
  large_body: ["POST api/hc/pharmacy/rx.create"],
};
const gate = createGate(operations);
const get = (target, more = {}) => ({type: "request", id: 1, method: "GET", target, headers: {}, body: "", ...more});
const post = (target, more = {}) =>
  ({type: "request", id: 1, method: "POST", target, headers: {"content-type": "application/json"}, body: "{}", ...more});
const refused = (message, status, error = "bad_request", waiting = 0) =>
  assert.deepEqual(gate.check(message, waiting), {ok: false, id: 1, status, error});
const passes = (message, waiting) => assert.equal(gate.check(message, waiting).ok, true);

test("a declared operation passes with exactly the parts Python needs", () => {
  assert.deepEqual(gate.check({...post("api/hc/route.map?day=2026-12-25"), extra: "dropped"}), {
    ok: true, id: 1, method: "POST", target: "api/hc/route.map?day=2026-12-25", route: "api/hc/route.map",
    headers: {"content-type": "application/json"}, body: "{}", needsMap: true,
  });
  assert.equal(gate.check(get("api/hc/map-status")).needsMap, false);
});

test("a message without a usable id is dropped without a reply", () => {
  for (const id of [undefined, null, 0, -1, 1.5, "1", NaN, 2 ** 53]) assert.equal(gate.check(get("api/chats", {id})), null);
  for (const message of [null, undefined, "x", 1, [], new Map()]) assert.equal(gate.check(message), null);
});

test("a message of the wrong shape is refused", () => {
  for (const more of [{method: 1}, {target: null}, {body: undefined}, {body: {}}, {headers: null}, {headers: []},
    {headers: "x"}, {headers: new Map()}]) refused(get("api/chats", more), 400);
});

test("only the exact method and route are allowed", () => {
  for (const message of [post("api/chats"), get("api/hc/route.map"), get("api/chat"), get("api/chats/"), get("api/chats2"),
    get("api/hc/map.download"), get("api/unknown"), get("api/chats", {method: "PUT"}), get("api/chats", {method: "get"})])
    refused(message, 403, "demo_unavailable");
});

test("other spellings of a route never reach the table", () => {
  for (const target of ["", "?a=1", "chats", "/api/chats", "index.html", "API/chats", "api/", "api//chats", "api/../chats",
    "api/ch\tats", "api/ch\nats", "api/ch\rats", "api/chats\0", " api/chats", "api/chats ", "api/c%68ats", "api/chats%20",
    "api\\chats", "api/chats#x", "api/chats?a=\\", "api/chats?a=#", "api/chats?a=\t", "api/chats?a=名前",
    "https://example.invalid/api/chats"]) refused(get(target), 400);
});

test("the target and its query are bounded", () => {
  const fill = size => "api/chats?q=".padEnd(size, "x");
  passes(get(fill(limits.target)));
  refused(get(fill(limits.target + 1)), 414);
  refused(get("api/chats?q=" + "😀".repeat(Math.ceil(limits.target / 2))), 400);
  refused(get("api/chats?q=" + "😀".repeat(limits.target)), 400);
  passes(get("api/chats?a=1&b=%E5%90%8D&c=x?y"));
  refused(get("api/chats?a=1&b=2&c=3&d=4"), 400);
});

test("only the headers of the board are allowed", () => {
  passes(get("api/chats", {headers: {"if-none-match": '"tag"', "x-mcs-csrf": "x".repeat(16), "x-mcs-search": "x".repeat(30)}}));
  passes(post("api/hc/save_note", {headers: {"content-type": "application/json", "x-mcs-csrf": "x"}}));
  for (const headers of [{"x-mcs-patient": "1"}, {"content-type": "application/json"}, {Host: "x"}, {"X-Mcs-Csrf": "x"},
    {"x-mcs-csrf": "x".repeat(17)}, {"x-mcs-search": "x".repeat(31)}, {"x-mcs-csrf": "a\nb"}, {"x-mcs-csrf": "名"},
    {"x-mcs-csrf": 1}]) refused(get("api/chats", {headers}), 400);
  for (const headers of [{}, {"content-type": "text/plain"}, {"content-type": "application/json; charset=utf-8"},
    {"content-type": "application/json", "if-none-match": "x"}, {"content-type": "application/json", "x-mcs-search": "x"}])
    refused(post("api/hc/save_note", {headers}), 400);
});

test("the body is bounded in UTF-8 bytes", () => {
  refused(get("api/chats", {body: "x"}), 400);
  passes(post("api/hc/save_note", {body: "x".repeat(20)}));
  refused(post("api/hc/save_note", {body: "x".repeat(21)}), 413);
  passes(post("api/hc/save_note", {body: "あ".repeat(6)}));
  refused(post("api/hc/save_note", {body: "あ".repeat(7)}), 413);
  passes(post("api/hc/pharmacy/rx.create", {body: "x".repeat(40)}));
  refused(post("api/hc/pharmacy/rx.create", {body: "x".repeat(41)}), 413);
  refused(post("api/hc/save_note", {body: "\ud800"}), 400);
});

test("too many unanswered requests are refused", () => {
  passes(get("api/chats"), 1);
  refused(get("api/chats"), 503, "demo_busy", 2);
});
