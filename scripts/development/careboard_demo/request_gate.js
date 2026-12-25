// Admit only the declared operations in the exact form the board sends them. The Python
// side repeats these checks; neither reply nor log may repeat what a visitor entered.
const ROUTE = /^api\/[a-z0-9][a-z0-9._/-]*$/;
const TARGET = /^[!-~]+$/;  // urlsplit drops tabs and newlines, so they must not get past the table
const HEADERS = {
  GET: new Set(["if-none-match", "x-mcs-csrf", "x-mcs-search"]),
  POST: new Set(["content-type", "x-mcs-csrf"]),
};
const plain = value => {
  if (value === null || typeof value !== "object") return false;
  const parent = Object.getPrototypeOf(value);
  return parent === Object.prototype || parent === null;
};

export function createGate({limits, allow, needs_map: needsMap, large_body: largeBody}) {
  const allowed = new Set(allow), mapped = new Set(needsMap), large = new Set(largeBody);
  const size = text => new TextEncoder().encode(text).length;

  function refusal({method, target, headers, body}, waiting) {
    if (typeof method !== "string" || typeof target !== "string" || typeof body !== "string" || !plain(headers))
      return [400, "bad_request"];
    if (!TARGET.test(target) || /[#\\]/.test(target)) return [400, "bad_request"];
    if (target.length > limits.target) return [414, "bad_request"];
    const [route, query] = target.split(/\?(.*)/s);
    if (!ROUTE.test(route)) return [400, "bad_request"];
    const operation = `${method} ${route}`;
    if (!allowed.has(operation)) return [403, "demo_unavailable"];
    if (query && query.split("&").length > limits.query_fields) return [400, "bad_request"];
    for (const [name, value] of Object.entries(headers)) {
      const limit = name === "x-mcs-search" ? limits.search_header : limits.header;
      if (!HEADERS[method].has(name) || typeof value !== "string" || value.length > limit || !/^[ -~]*$/.test(value))
        return [400, "bad_request"];
    }
    if (method === "GET" ? body : headers["content-type"] !== "application/json") return [400, "bad_request"];
    const limit = large.has(operation) ? limits.large_body : limits.body;
    if (body.length > limit || size(body) > limit) return [413, "bad_request"];
    if (!body.isWellFormed()) return [400, "bad_request"];
    if (waiting >= limits.pending) return [503, "demo_busy"];
    return null;
  }

  // `waiting` is the number of admitted requests that have no reply yet.
  return {check(message, waiting = 0) {
    if (!plain(message) || !Number.isSafeInteger(message.id) || message.id <= 0) return null;
    const {id, method, target, headers, body} = message;
    const refused = refusal(message, waiting);
    if (refused) return {ok: false, id, status: refused[0], error: refused[1]};
    const route = target.split("?")[0];
    return {ok: true, id, method, target, route, headers, body, needsMap: mapped.has(`${method} ${route}`)};
  }};
}
