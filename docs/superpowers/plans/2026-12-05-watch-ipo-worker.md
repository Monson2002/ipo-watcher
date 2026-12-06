# Watch IPO (Cloudflare Worker) Implementation Plan

> **For agentic workers:** this plan is NOT TDD/pytest-shaped like the backend plan — it's ~80 lines of JavaScript deployed to infrastructure the agent cannot provision (the user's own Cloudflare account). Use superpowers:executing-plans, but expect to write the code, then hand each deploy/verify step to the user to actually run, rather than running it yourself.

**Goal:** A small Cloudflare Worker that turns a one-click email link into a `repository_dispatch` event on GitHub — the mechanism the backend plan's `watch-requests.yml` workflow listens for.

**Architecture:** One Worker, two routes (`GET /watch`, `GET /unwatch`), no framework, no dependencies, no storage of its own — it verifies an HMAC signature, then makes one outbound `POST` to GitHub's API and returns a plain HTML page. Everything it needs to persist lives in the GitHub repo it calls into, not in Cloudflare.

**Tech Stack:** Cloudflare Workers (JavaScript, no build step, no npm dependencies), Wrangler CLI (Cloudflare's deploy tool) for the one-time deploy.

**Spec:** `docs/superpowers/specs/2026-12-05-watch-ipo-design.md`, section "Cloudflare Worker."

**Companion plan:** `docs/superpowers/plans/2026-12-05-watch-ipo-backend.md`. This Worker's `event_type`/`client_payload` shape must match that plan's Task 9 exactly (`"watch-ipo"`/`"unwatch-ipo"`, `client_payload: {"company_id": <int>}`) — the backend's `watch_handler.main` is what receives what this Worker sends.

## Global Constraints

- The signature scheme must byte-for-byte match the backend's `watch_links.py` (same message format `"{action}:{company_id}"`, same secret, same algorithm HMAC-SHA256, same 16-hex-char truncation) — spec's "Cloudflare Worker" section, backend plan Task 3.
- Never return a success page for something that didn't actually happen (spec's Anti-goals) — a failed GitHub API call is always an error page, never a confirmation page.
- The `GITHUB_DISPATCH_TOKEN` lives only in this Worker's secrets, never in GitHub Secrets (spec's explicit note on why).
- No new npm dependencies — this is small enough for the Workers runtime's built-in `crypto.subtle` and `fetch`.

## Review Focus

- **A forged or guessed `sig`** — must return an error page and make zero calls to GitHub's API. Covered in Task 2.
- **GitHub's API call failing** (bad/expired token, GitHub outage, rate limit) — must return an error page, not a false confirmation. Covered in Task 3.
- **A non-numeric or missing `company_id`** — must fail cleanly (error page), not crash the Worker or send a malformed payload to GitHub. Covered in Task 2.
- **An unrecognized path** (anything other than `/watch` or `/unwatch`) — a plain 404, not an attempt to process it as one of the two actions.

---

### Task 1: Scaffold the Worker project

**Files:**
- Create: `worker/wrangler.toml`, `worker/src/index.js` (empty handler for now)

**Interfaces:**
- Consumes: nothing.
- Produces: a deployable (but not yet functional) Worker project, for Task 2 to fill in.

- [ ] **Step 1: Create `worker/wrangler.toml`**

```toml
name = "ipo-watcher-watch"
main = "src/index.js"
compatibility_date = "2026-12-05"
```

- [ ] **Step 2: Create a placeholder `worker/src/index.js`**

```javascript
export default {
  async fetch(request, env) {
    return new Response("ipo-watcher watch endpoint", { status: 200 });
  },
};
```

- [ ] **Step 3: Hand off to the user — Cloudflare account + first deploy**

Tell the user to run, from the `worker/` directory, on their own machine (this requires their own Cloudflare login, which the agent cannot do on their behalf):

```bash
npx wrangler login     # one-time browser login to their Cloudflare account
npx wrangler deploy    # deploys the placeholder; prints the live URL
```

Ask them to paste back the printed URL (e.g. `https://ipo-watcher-watch.<subdomain>.workers.dev`) — this becomes `WATCH_WORKER_URL` in the backend plan's `.env`/GitHub Secrets.

- [ ] **Step 4: Verify the placeholder is live**

Run (the agent can do this once the user shares the URL — it's a public HTTPS endpoint, not a local resource):

```bash
curl -s https://<their-worker-url>/
```

Expected: `ipo-watcher watch endpoint` in the response body.

- [ ] **Step 5: Commit**

```bash
git add worker/wrangler.toml worker/src/index.js
git commit -m "feat: scaffold the watch-ipo Cloudflare Worker"
```

---

### Task 2: Signature verification + routing

**Files:**
- Modify: `worker/src/index.js`

**Interfaces:**
- Consumes: `env.WATCH_LINK_SECRET` (a Worker secret, set in Task 4 — code can reference it before it's set, since it only needs to exist at request time).
- Produces: a `computeSignature(action, companyId, secret) -> Promise<string>` helper (used by Task 3), and the `/watch`/`/unwatch` route dispatch with signature checking in place (GitHub dispatch itself still stubbed out, filled in by Task 3).

- [ ] **Step 1: Implement routing and signature verification in `worker/src/index.js`**

```javascript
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

    // Task 3 fills in the actual GitHub dispatch call here.
    return htmlResponse("Signature verified (dispatch not yet wired up).", 200);
  },
};
```

Note the exact match this must keep with the backend's `watch_links.py`: message format `` `${action}:${companyId}` `` (Python: `f"{action}:{company_id}"`), SHA-256, first 16 hex chars — any divergence here makes every link invalid.

- [ ] **Step 2: Hand off to the user — deploy and manually verify**

```bash
npx wrangler deploy
```

Then, with `company_id=1` and `sig=` computed the same way Python would (the user can get a real signed URL once Task 4/5 of the backend plan ships by printing `watch_links.build_watch_url(1)` locally), verify:

```bash
curl -s "https://<their-worker-url>/watch?company_id=1&sig=<real-sig>"
curl -s "https://<their-worker-url>/watch?company_id=1&sig=wrongsig"
curl -s "https://<their-worker-url>/nonexistent"
```

Expected: first returns the "Signature verified" placeholder (200); second returns "Invalid or expired link." (403); third returns `Not found` (404).

- [ ] **Step 3: Commit**

```bash
git add worker/src/index.js
git commit -m "feat: add signature verification and routing to the watch Worker"
```

---

### Task 3: GitHub `repository_dispatch` call

**Files:**
- Modify: `worker/src/index.js`

**Interfaces:**
- Consumes: `env.GITHUB_DISPATCH_TOKEN` (a Worker secret, set in Task 4), `computeSignature` (Task 2).
- Produces: the completed `/watch`/`/unwatch` behavior — the full contract Task 9 of the backend plan depends on (`event_type`/`client_payload.company_id` exactly as that plan's interface states).

- [ ] **Step 1: Replace the placeholder response with the real dispatch call**

In `worker/src/index.js`'s `fetch` handler, replace the `// Task 3 fills in...` comment and its placeholder return with:

```javascript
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
```

- [ ] **Step 2: Hand off to the user — create the GitHub token**

Tell the user to create a fine-grained GitHub Personal Access Token (Settings → Developer settings → Fine-grained tokens) scoped to only the `ipo-watcher` repository, with the minimal permission `repository_dispatch` requires (confirm the exact checkbox against GitHub's current UI at creation time — this has shifted before, per the spec's "What's left to the builder"). Keep the token value for Task 4.

- [ ] **Step 3: Commit**

```bash
git add worker/src/index.js
git commit -m "feat: dispatch watch/unwatch requests to GitHub's repository_dispatch API"
```

---

### Task 4: Set Worker secrets and do a real end-to-end verification

**Files:** none (configuration only).

**Interfaces:**
- Consumes: the completed Worker from Tasks 1-3, and the backend plan's `watch_links.build_watch_url`/`build_unwatch_url` (to generate a real signed test URL) and `watch-requests.yml` workflow (to confirm the dispatch actually lands).

- [ ] **Step 1: Hand off to the user — set both secrets**

```bash
cd worker
npx wrangler secret put WATCH_LINK_SECRET      # paste the same value used in .env/GitHub Secrets
npx wrangler secret put GITHUB_DISPATCH_TOKEN  # the fine-grained PAT from Task 3
```

- [ ] **Step 2: Hand off to the user — generate a real signed URL and click it**

With the backend plan's `watch_links.py` deployed and `WATCH_LINK_SECRET`/`WATCH_WORKER_URL` set in `.env`, the user runs locally:

```bash
uv run python -c "from ipo_watcher import watch_links; print(watch_links.build_watch_url(1))"
```

and visits the printed URL in a browser (or `curl`s it).

- [ ] **Step 3: Verify the dispatch actually landed**

Check the repo's Actions tab for a new "Watch requests" workflow run triggered by `repository_dispatch`, and confirm `data/ipo_watcher.db` now has a `watched_companies` row for company id 1 (pull latest `main` and inspect, or check the workflow's commit).

- [ ] **Step 4: No commit for this task** — it's configuration and manual verification only, nothing to check in beyond what Tasks 1-3 already committed.
