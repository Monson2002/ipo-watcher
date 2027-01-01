import { test } from "node:test";
import assert from "node:assert";
import worker from "../src/index.js";

const env = { WATCH_LINK_SECRET: "test-secret", GITHUB_DISPATCH_TOKEN: "t" };

async function call(path, init, dispatchStatus = 204) {
  const calls = [];
  const orig = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    calls.push(JSON.parse(opts.body));
    return new Response(null, { status: dispatchStatus });
  };
  try {
    const resp = await worker.fetch(new Request(`https://w.example${path}`, init), env);
    return { resp, calls, body: await resp.text() };
  } finally {
    globalThis.fetch = orig;
  }
}

test("watch with subscriber_id dispatches both ids", async () => {
  const { resp, calls } = await call("/watch?company_id=42&subscriber_id=7&sig=6f93b0a5214a3abf");
  assert.strictEqual(resp.status, 200);
  assert.deepStrictEqual(calls, [
    { event_type: "watch-ipo", client_payload: { company_id: 42, subscriber_id: 7 } },
  ]);
});

test("legacy watch link still works", async () => {
  const { resp, calls } = await call("/watch?company_id=42&sig=654b0dd06cb2514f");
  assert.strictEqual(resp.status, 200);
  assert.strictEqual(calls.length, 1);
  assert.ok(!("subscriber_id" in calls[0].client_payload));
});

test("tampered subscriber_id is rejected", async () => {
  const { resp, calls } = await call("/watch?company_id=42&subscriber_id=8&sig=6f93b0a5214a3abf");
  assert.strictEqual(resp.status, 403);
  assert.strictEqual(calls.length, 0);
});

test("GET unsubscribe shows confirm and does not dispatch", async () => {
  const { resp, calls, body } = await call("/unsubscribe?subscriber_id=7&sig=abcfe65238ceb9d2");
  assert.strictEqual(resp.status, 200);
  assert.ok(body.includes('method="post"'));
  assert.ok(body.includes("Stop these emails"));
  assert.strictEqual(calls.length, 0);
});

test("POST unsubscribe dispatches", async () => {
  const { resp, calls, body } = await call("/unsubscribe?subscriber_id=7&sig=abcfe65238ceb9d2", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: "List-Unsubscribe=One-Click",
  });
  assert.strictEqual(resp.status, 200);
  assert.deepStrictEqual(calls, [{ event_type: "unsubscribe", client_payload: { subscriber_id: 7 } }]);
  assert.ok(body.includes("You've been unsubscribed from IPO Watcher."));
});

test("unsubscribe without subscriber_id is rejected with no dispatch", async () => {
  const { resp, calls } = await call("/unsubscribe?sig=abcfe65238ceb9d2");
  assert.strictEqual(resp.status, 400);
  assert.strictEqual(calls.length, 0);
});

test("unknown path 404", async () => {
  const { resp } = await call("/nope");
  assert.strictEqual(resp.status, 404);
});

test("bad signature on unsubscribe is 403 with no dispatch", async () => {
  const { resp, calls } = await call("/unsubscribe?subscriber_id=7&sig=0000000000000000", { method: "POST" });
  assert.strictEqual(resp.status, 403);
  assert.strictEqual(calls.length, 0);
});

test("signature of the wrong length is 403", async () => {
  const { resp, calls } = await call("/watch?company_id=42&subscriber_id=7&sig=6f93b0a5214a3ab");
  assert.strictEqual(resp.status, 403);
  assert.strictEqual(calls.length, 0);
});

test("non-digit subscriber_id on unsubscribe is 400", async () => {
  const { resp, calls } = await call("/unsubscribe?subscriber_id=7a&sig=abcfe65238ceb9d2", { method: "POST" });
  assert.strictEqual(resp.status, 400);
  assert.strictEqual(calls.length, 0);
});

test("non-digit subscriber_id on watch is 400", async () => {
  const { resp, calls } = await call("/watch?company_id=42&subscriber_id=x&sig=6f93b0a5214a3abf");
  assert.strictEqual(resp.status, 400);
  assert.strictEqual(calls.length, 0);
});

test("failed dispatch returns 502", async () => {
  const { resp, calls } = await call("/watch?company_id=42&subscriber_id=7&sig=6f93b0a5214a3abf", undefined, 500);
  assert.strictEqual(resp.status, 502);
  assert.strictEqual(calls.length, 1);
});
