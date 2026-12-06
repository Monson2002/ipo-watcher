async function computeSignature(action, companyId, secret) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]
  );
  const sigBuffer = await crypto.subtle.sign("HMAC", key, enc.encode(`${action}:${companyId}`));
  return [...new Uint8Array(sigBuffer)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
}

function htmlResponse(message, status) {
  return new Response(
    `<!doctype html><html><body style="font-family:sans-serif;padding:24px;"><p>${message}</p></body></html>`,
    { status, headers: { "content-type": "text/html" } }
  );
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const action = url.pathname === "/watch" ? "watch" : url.pathname === "/unwatch" ? "unwatch" : null;
    if (action === null) {
      return new Response("Not found", { status: 404 });
    }

    const companyId = url.searchParams.get("company_id");
    const sig = url.searchParams.get("sig");
    if (!companyId || !/^\d+$/.test(companyId) || !sig) {
      return htmlResponse("Invalid or expired link.", 400);
    }

    const expectedSig = await computeSignature(action, companyId, env.WATCH_LINK_SECRET);
    if (sig !== expectedSig) {
      return htmlResponse("Invalid or expired link.", 403);
    }

    const eventType = action === "watch" ? "watch-ipo" : "unwatch-ipo";
    const dispatchResp = await fetch(
      "https://api.github.com/repos/Monson2002/ipo-watcher/dispatches",
      {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
          "Accept": "application/vnd.github+json",
          "User-Agent": "ipo-watcher-watch-worker",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          event_type: eventType,
          client_payload: { company_id: Number(companyId) },
        }),
      }
    );

    if (!dispatchResp.ok) {
      return htmlResponse("Something went wrong - please try again later.", 502);
    }

    const verb = action === "watch" ? "You're now watching" : "You've stopped watching";
    return htmlResponse(`${verb} this IPO.`, 200);
  },
};
