async function computeSignature(message, secret) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]
  );
  const sigBuffer = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return [...new Uint8Array(sigBuffer)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
}

// Constant-time string compare, so response timing doesn't leak how many
// leading characters of a guessed signature were right.
function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function htmlResponse(message, status) {
  return new Response(
    `<!doctype html><html><body style="font-family:sans-serif;padding:24px;"><p>${message}</p></body></html>`,
    { status, headers: { "content-type": "text/html" } }
  );
}

function dispatch(env, eventType, payload) {
  return fetch("https://api.github.com/repos/Monson2002/ipo-watcher/dispatches", {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
      "Accept": "application/vnd.github+json",
      "User-Agent": "ipo-watcher-watch-worker",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ event_type: eventType, client_payload: payload }),
  });
}

const INVALID = "Invalid or expired link.";
const FAILED = "Something went wrong - please try again later.";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    const sig = url.searchParams.get("sig");
    const subscriberId = url.searchParams.get("subscriber_id");

    if (path === "/unsubscribe") {
      // subscriber_id is mandatory: a missing id would otherwise be read as the owner.
      if (!subscriberId || !/^\d+$/.test(subscriberId) || !sig) {
        return htmlResponse(INVALID, 400);
      }
      if (!safeEqual(sig, await computeSignature(`unsubscribe:${subscriberId}`, env.WATCH_LINK_SECRET))) {
        return htmlResponse(INVALID, 403);
      }
      if (request.method !== "POST") {
        // GET never dispatches: mail scanners prefetch links.
        return new Response(
          `<!doctype html><html><body style="font-family:sans-serif;padding:24px;"><form method="post"><p>Stop receiving IPO Watcher emails?</p><button type="submit">Stop these emails</button></form></body></html>`,
          { status: 200, headers: { "content-type": "text/html" } }
        );
      }
      const resp = await dispatch(env, "unsubscribe", { subscriber_id: Number(subscriberId) });
      if (!resp.ok) return htmlResponse(FAILED, 502);
      return htmlResponse(
        "You've been unsubscribed from IPO Watcher. Ask the person who added you if you want back in.",
        200
      );
    }

    const action = path === "/watch" ? "watch" : path === "/unwatch" ? "unwatch" : null;
    if (action === null) {
      return new Response("Not found", { status: 404 });
    }

    const companyId = url.searchParams.get("company_id");
    if (!companyId || !/^\d+$/.test(companyId) || !sig) {
      return htmlResponse(INVALID, 400);
    }
    if (subscriberId !== null && !/^\d+$/.test(subscriberId)) {
      return htmlResponse(INVALID, 400);
    }

    const message = subscriberId === null
      ? `${action}:${companyId}`
      : `${action}:${companyId}:${subscriberId}`;
    if (!safeEqual(sig, await computeSignature(message, env.WATCH_LINK_SECRET))) {
      return htmlResponse(INVALID, 403);
    }

    const payload = { company_id: Number(companyId) };
    if (subscriberId !== null) payload.subscriber_id = Number(subscriberId);
    const resp = await dispatch(env, action === "watch" ? "watch-ipo" : "unwatch-ipo", payload);
    if (!resp.ok) return htmlResponse(FAILED, 502);

    const verb = action === "watch" ? "You're now watching" : "You've stopped watching";
    return htmlResponse(`${verb} this IPO.`, 200);
  },
};
