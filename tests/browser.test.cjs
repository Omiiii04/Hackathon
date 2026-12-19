const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { JSDOM } = require("../frontend/node_modules/jsdom");

function dashboard(t, fetch) {
  const dom = new JSDOM(readFileSync("frontend/public/index.html", "utf8"), {
    url: "http://localhost:3000/",
    runScripts: "dangerously",
    beforeParse(window) {
      window.AbortSignal = AbortSignal;
      window.fetch = fetch;
    },
  });
  t.after(async () => { await idle(); dom.window.close(); });
  return dom.window;
}

const ok = data => ({ ok: true, json: async () => data });
const idle = () => new Promise(resolve => setImmediate(resolve));

test("dashboard has the React mount and no hardcoded service status", t => {
  const { document } = dashboard(t, async () => ok({}));
  assert.ok(document.querySelector("#root"));
  assert.doesNotMatch(document.body.textContent, /RTX 4050|✅ Active/);
});

test("dashboard reads source and mutation data from their respective endpoints", async t => {
  const w = dashboard(t, async url => ok({
    sources: url.endsWith("/v1/source-credibility") ? [{ domain: "example.org", credibility: 0.7 }] : [],
    chains: url.endsWith("/v1/mutation-chains") ? [{ original: "Original", variants: [
      { text: "A variation", similarity: 0.91 },
    ] }] : [],
  }));
  await w.loadMutationChains();
  await w.loadSourceCredibility();
  assert.match(w.document.querySelector("#mutationChainsContent").textContent, /A variation/);
  assert.match(w.document.querySelector("#sourceCredibilityContent").textContent, /example.org/);
});

test("claim content remains text in history, evidence and downloaded HTML", async t => {
  const claim = "A <strong>literal</strong> claim";
  const w = dashboard(t, async () => ok({ history: [{ claim, verdict: "TRUE", confidence: 0 }] }));
  await w.loadHistoryView();
  const text = w.document.querySelector("#historyViewContent").textContent;
  assert.ok(text.includes(claim));
  assert.ok(text.includes("0%"));
  w.renderSources([{ name: claim, url: "https://example.org/report", stance: "NEUTRAL" }]);
  assert.ok(w.document.querySelector("#sourcesContent").textContent.includes(claim));
  assert.equal(w.document.querySelector("#sourcesContent a").href, "https://example.org/report");
  let html;
  w.downloadFile = (_, content) => { html = content; };
  w.exportHTML({ claim_text: claim, explanation: claim, sources: [] });
  assert.ok(html.includes("&lt;strong&gt;literal&lt;/strong&gt;"));
  assert.ok(!html.includes(claim));
});

test("only one pending verification and URL input selects article mode", async t => {
  const submissions = [];
  const w = dashboard(t, (url, options) => {
    if (!url.endsWith("/verify")) return Promise.resolve(ok({}));
    submissions.push(JSON.parse(options.body));
    return new Promise(() => {});
  });
  w.document.querySelector("#claimInput").value = "https://example.org/article";
  w.startVerification();
  w.startVerification();
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].input_type, "url");
});

test("removing an image discards its late verification response", async t => {
  let finish;
  const w = dashboard(t, url => url.endsWith("/verify")
    ? new Promise(resolve => { finish = resolve; }) : Promise.resolve(ok({})));
  w.loadImageFile(new w.File(["sample"], "img.png", { type: "image/png" }));
  for (let i = 0; i < 20 && !finish; i++) await idle();
  assert.ok(finish);
  w.removeImage();
  finish(ok({ claim_text: "Stale result" }));
  await idle();
  assert.equal(w.document.querySelector("#claimInput").value, "");
});

function worker(fetch) {
  const listeners = [];
  const event = { addListener: callback => listeners.push(callback) };
  const chrome = { runtime: { onInstalled: event, onMessage: event }, contextMenus: { onClicked: event } };
  const manifest = require("../extension/manifest.json");
  const context = { chrome, fetch, AbortSignal, URL };
  vm.runInNewContext(readFileSync("extension/" + manifest.background.service_worker, "utf8"), context);
  return context;
}

for (const [payload, expected] of [
  [{ type: "text", claim: "Claim" }, { input_type: "text", claim: "Claim" }],
  [{ type: "url", url: "https://example.org/" }, { input_type: "url", claim: "https://example.org/" }],
  [{ imageUrl: "data:image/png;base64,AA==" }, { input_type: "image", image_base64: "data:image/png;base64,AA==" }],
  [{ imageUrl: "https://example.org/p.png" }, { input_type: "image", image_url: "https://example.org/p.png" }],
]) {
  test("extension dispatches " + JSON.stringify(expected) + " to FastAPI", async () => {
    let sent;
    const context = worker(async (url, options) => {
      sent = { url, body: JSON.parse(options.body) };
      return ok({ verdict: "UNVERIFIED", evidence_count: 0 });
    });
    const result = await (payload.imageUrl ? context.handleImageVerification(payload) : context.handleVerification(payload));
    assert.deepEqual(sent, { url: "http://localhost:8000/verify", body: expected });
    assert.equal(result.success, true);
  });
}

test("popup resets previous results and displays literal source and subclaim text", t => {
  const dom = new JSDOM(readFileSync("extension/popup/popup.html", "utf8"), { runScripts: "outside-only" });
  t.after(async () => { await idle(); dom.window.close(); });
  const w = dom.window;
  w.chrome = { runtime: { sendMessage: async () => null } };
  w.eval(readFileSync("extension/render.js", "utf8"));
  w.eval(readFileSync("extension/popup/popup.js", "utf8"));
  w.renderResult({ verdict: "UNVERIFIED", cached: true, evidence_count: 0 });
  const title = "<em>quoted</em>";
  w.renderResult({ verdict: "TRUE", sources: [{ url: "https://example.org", name: title }],
    sub_claims: [{ text: title, verdict: "TRUE" }], support_bar: { support_pct: 95, contradict_pct: 5 } });
  assert.equal(w.document.querySelector("#cached-label").style.display, "none");
  assert.notEqual(w.document.querySelector(".bar-track").style.display, "none");
  assert.equal(w.document.querySelector(".src-name").textContent, title);
  assert.equal(w.document.querySelector(".sc-text").textContent, title);
});

test("panel retry works after an initial failure and newer selections win", async t => {
  const dom = new JSDOM("<body></body>", { runScripts: "outside-only" });
  t.after(() => dom.window.close());
  const w = dom.window;
  let open;
  const pending = [];
  w.chrome = { runtime: {
    onMessage: { addListener: callback => { open = callback; } },
    sendMessage: () => new Promise(resolve => pending.push(resolve)),
  }};
  w.setTimeout = callback => callback();
  w.eval(readFileSync("extension/render.js", "utf8"));
  w.eval(readFileSync("extension/content/content.js", "utf8"));
  const select = claim => open({ type: "OPEN_PANEL", payload: { type: "text", claim } });
  select("one");
  await idle();
  pending.shift()({ success: false, error: "Offline" });
  await idle();
  w.document.querySelector("#osint-retry-btn").click();
  await idle();
  assert.equal(pending.length, 1);
  select("two");
  await idle();
  pending.pop()({ success: true, data: { explanation: "Newest", sources: [
    { name: "<b>Literal</b>", url: "https://example.org" },
  ] } });
  await idle();
  pending.shift()({ success: true, data: { explanation: "Old" } });
  await idle();
  assert.equal(w.document.querySelector("#osint-explanation").textContent, "Newest");
  assert.equal(w.document.querySelector(".osint-source-name").textContent, "<b>Literal</b>");
});

test("metrics use names and states from the API", async t => {
  const w = dashboard(t, async () => ok({ circuit_breakers: [{ name: "wiki", state: "HALF_OPEN" }] }));
  await w.loadMetrics();
  await w.loadSystemMetrics();
  for (const selector of ["#dashCircuitBreakers", "#smCircuitBreakers"]) {
    assert.match(w.document.querySelector(selector).textContent, /wiki[\s\S]*HALF_OPEN/);
  }
});

test("feedback is scoped to the current report and never claims to update scores", t => {
  const w = dashboard(t, async () => ok({}));
  const report = {
    verdict: "UNVERIFIED", confidence: 0, claim_type: "general", processing_ms: 1,
    trace: { total_evidence_items: 0 },
  };
  w.renderReport(report, "First");
  w.submitFeedback("correct");
  const panel = w.document.querySelector("#feedbackPanel");
  assert.doesNotMatch(panel.textContent, /scores updated/);
  w.renderReport({ ...report }, "Second");
  assert.ok(panel.querySelector("button"));
});
