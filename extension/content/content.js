// content/content.js
// OSINT Verifier — Content Script
// Injects the verification side-panel into any webpage

(function () {
  if (window.__osintInjected) return;
  window.__osintInjected = true;

  // ─── Panel State ────────────────────────────────────────────────────────────
  let panelEl = null;
  let currentPayload = null;
  let requestId = 0;

  // ─── Listen for messages from background ───────────────────────────────────
  chrome.runtime.onMessage.addListener((msg) => {
    if (msg.type === "OPEN_PANEL") {
      currentPayload = msg.payload;
      showPanel();
      startVerification(msg.payload);
    }
    if (msg.type === "WS_MESSAGE") handleWsMessage(msg.data);
    if (msg.type === "WS_ERROR")   showError("WebSocket connection error.");
    if (msg.type === "WS_CLOSE")   { /* pipeline finished */ }
  });

  // ─── Build Panel DOM ────────────────────────────────────────────────────────
  function showPanel() {
    if (panelEl) {
      panelEl.classList.add("osint-visible");
      resetPanel();
      return;
    }

    panelEl = document.createElement("div");
    panelEl.id = "osint-verifier-panel";
    panelEl.innerHTML = getPanelHTML();
    document.body.appendChild(panelEl);

    // Close button
    panelEl.querySelector("#osint-close").addEventListener("click", hidePanel);

    panelEl.querySelector("#osint-retry-btn").addEventListener("click", () => {
      if (currentPayload) startVerification(currentPayload);
    });

    // Drag to resize
    initResize();

    setTimeout(() => panelEl.classList.add("osint-visible"), 10);
  }

  function hidePanel() {
    if (panelEl) panelEl.classList.remove("osint-visible");
  }

  function resetPanel() {
    setSection("osint-progress-section", true);
    setSection("osint-result-section", false);
    setSection("osint-error-section", false);
    updateProgress("Initializing verification…", 0);
  }

  function getPanelHTML() {
    return `
      <div id="osint-panel-inner">
        <div id="osint-header">
          <div id="osint-title">
            <span class="osint-logo">🔍</span>
            <span>OSINT Verifier</span>
          </div>
          <button id="osint-close" title="Close">✕</button>
        </div>

        <!-- Claim Preview -->
        <div id="osint-claim-preview"></div>

        <!-- Progress Section -->
        <div id="osint-progress-section">
          <div id="osint-stage-label">Initializing…</div>
          <div id="osint-progress-bar-wrap">
            <div id="osint-progress-bar"></div>
          </div>
          <div id="osint-substage-label"></div>
        </div>

        <!-- Result Section -->
        <div id="osint-result-section" style="display:none">

          <!-- Killer Screen: Verdict Badge -->
          <div id="osint-verdict-card">
            <div id="osint-verdict-badge"></div>
            <div id="osint-confidence-label"></div>
            <div id="osint-verdict-tag"></div>
          </div>

          <!-- Mutation Alert -->
          <div id="osint-mutation-alert" style="display:none">
            ⚠️ <strong>Mutation Detected:</strong> <span id="osint-mutation-text"></span>
          </div>

          <!-- Support / Contradict Bar -->
          <div id="osint-support-bar-section">
            <div class="osint-bar-label">Support vs Contradict</div>
            <div class="osint-bar-wrap">
              <div id="osint-support-fill" class="osint-support-fill"></div>
              <div id="osint-contradict-fill" class="osint-contradict-fill"></div>
            </div>
            <div class="osint-bar-legend">
              <span id="osint-support-pct" class="osint-support-text"></span>
              <span id="osint-contradict-pct" class="osint-contradict-text"></span>
            </div>
            <div id="osint-no-evidence-placeholder" style="display:none">
              <div class="osint-empty-bar">No supporting or contradicting evidence</div>
            </div>
          </div>

          <!-- Top Insight -->
          <div id="osint-top-insight-section">
            <div class="osint-section-heading">💡 Top Insight</div>
            <div id="osint-top-insight"></div>
          </div>

          <!-- LLM Explanation -->
          <div id="osint-explanation-section">
            <div class="osint-section-heading">📋 Explanation</div>
            <div id="osint-explanation"></div>
          </div>

          <!-- Sub-Claim Breakdown -->
          <div id="osint-subclaims-section" style="display:none">
            <div class="osint-section-heading">🔀 Sub-Claim Breakdown</div>
            <div id="osint-subclaims-list"></div>
          </div>

          <!-- Image Scan Results -->
          <div id="osint-image-section" style="display:none">
            <div class="osint-section-heading">🖼️ Image Scan</div>
            <div id="osint-image-ocr"></div>
            <div id="osint-image-reverse"></div>
            <div id="osint-image-context"></div>
          </div>

          <!-- Top Sources -->
          <div id="osint-sources-section">
            <div class="osint-section-heading">📰 Sources</div>
            <div id="osint-sources-list"></div>
          </div>

          <!-- Cached badge -->
          <div id="osint-cached-badge" style="display:none">⚡ Result from cache</div>
        </div>

        <!-- Error Section -->
        <div id="osint-error-section" style="display:none">
          <div id="osint-error-icon">⚠️</div>
          <div id="osint-error-msg"></div>
          <button id="osint-retry-btn">Retry</button>
        </div>
      </div>
    `;
  }

  // ─── Start Verification ─────────────────────────────────────────────────────
  async function startVerification(payload) {
    const id = ++requestId;
    resetPanel();

    // Show claim preview
    const preview = panelEl.querySelector("#osint-claim-preview");
    if (payload.type === "text") {
      preview.textContent = `"${payload.claim.slice(0, 120)}${payload.claim.length > 120 ? "…" : ""}"`;
      preview.style.display = "block";
    } else if (payload.type === "image") {
      preview.innerHTML = `<img src="${renderText(payload.imageUrl)}" alt="Image to verify" style="max-width:100%;border-radius:6px;margin-top:8px;">`;
      preview.style.display = "block";
    } else {
      preview.textContent = `URL: ${payload.url?.slice(0, 80)}…`;
      preview.style.display = "block";
    }

    updateProgress("Verifying claim…", 35);
    try {
      const result = await chrome.runtime.sendMessage({
        type: payload.type === "image" ? "VERIFY_IMAGE" : "VERIFY_CLAIM",
        payload,
      });
      if (id !== requestId) return;
      if (!result?.success) {
        showError(result?.error || "Verification failed.");
        return;
      }
      if (payload.type === "url") preview.textContent = result.data.claim_text;
      renderResult(result.data, payload.type);
    } catch (error) {
      if (id === requestId) showError(error.message);
    }
  }

  // ─── Render Result ──────────────────────────────────────────────────────────
  function renderResult(data, inputType) {
    setSection("osint-progress-section", false);
    setSection("osint-result-section", true);
    for (const id of ["osint-mutation-alert", "osint-subclaims-section", "osint-image-section", "osint-cached-badge"]) {
      setSection(id, false);
    }
    setSection("osint-top-insight-section", Boolean(data.top_insight));

    const verdict   = data.verdict || "UNVERIFIED";
    const conf      = data.confidence ?? 0;
    const tag       = data.verdict_tags?.[0] || "";
    const exp       = data.explanation || "";
    const insight   = data.top_insight || "";
    const cached    = data.cached || false;
    const mutation  = data.is_mutation || false;
    const mutText   = data.mutation_chain?.[0]?.original_text || "Similar claim detected";
    const subclaims = data.sub_claims || [];
    const sources   = data.sources || [];
    const supportPct    = data.support_bar?.support_pct ?? null;
    const contradictPct = data.support_bar?.contradict_pct ?? null;
    const totalEvidence = data.evidence_count ?? data.trace?.total_evidence_items ?? -1;
    const imageResult   = data.image_result || null;

    // Verdict badge
    const { emoji, cls } = verdictMeta(verdict);
    panelEl.querySelector("#osint-verdict-badge").innerHTML =
      `<span class="osint-badge ${cls}">${emoji} ${renderText(verdict)}</span>`;
    panelEl.querySelector("#osint-confidence-label").textContent =
      `Confidence: ${Math.round(conf * 100)}%`;
    panelEl.querySelector("#osint-verdict-tag").textContent = tag;

    // Mutation alert
    if (mutation) {
      panelEl.querySelector("#osint-mutation-alert").style.display = "flex";
      panelEl.querySelector("#osint-mutation-text").textContent = mutText;
    }

    // Support bar (FR-157..160)
    renderSupportBar(verdict, supportPct, contradictPct, totalEvidence);

    // Top insight
    if (insight) {
      panelEl.querySelector("#osint-top-insight").textContent = insight;
    } else {
      panelEl.querySelector("#osint-top-insight-section").style.display = "none";
    }

    // Explanation
    panelEl.querySelector("#osint-explanation").textContent = exp;

    // Sub-claims (FR-73..78)
    if (subclaims.length > 0) {
      renderSubclaims(subclaims);
    }

    // Image results
    if (inputType === "image" && imageResult) {
      renderImageResults(imageResult);
    }

    // Sources
    renderSources(sources);

    // Cached badge
    if (cached) {
      panelEl.querySelector("#osint-cached-badge").style.display = "block";
    }

  }

  // ─── Support Bar ─────────────────────────────────────────────────────────────
  function renderSupportBar(verdict, suppPct, contrPct, totalEvidence) {
    const noEvidence = verdict === "UNVERIFIED" && totalEvidence === 0;
    const placeholder = panelEl.querySelector("#osint-no-evidence-placeholder");
    const barWrap = panelEl.querySelector(".osint-bar-wrap");
    const legend = panelEl.querySelector(".osint-bar-legend");

    if (noEvidence || suppPct === null) {
      barWrap.style.display = "none";
      legend.style.display = "none";
      placeholder.style.display = "flex";
      return;
    }

    placeholder.style.display = "none";
    barWrap.style.display = "flex";
    legend.style.display = "flex";

    panelEl.querySelector("#osint-support-fill").style.width    = `${suppPct}%`;
    panelEl.querySelector("#osint-contradict-fill").style.width = `${contrPct}%`;
    panelEl.querySelector("#osint-support-pct").textContent     = `✅ Support ${suppPct}%`;
    panelEl.querySelector("#osint-contradict-pct").textContent  = `❌ Contradict ${contrPct}%`;
  }

  // ─── Sub-Claims ──────────────────────────────────────────────────────────────
  function renderSubclaims(subclaims) {
    const section = panelEl.querySelector("#osint-subclaims-section");
    const list    = panelEl.querySelector("#osint-subclaims-list");
    section.style.display = "block";
    list.innerHTML = "";

    subclaims.forEach(sc => {
      const { emoji } = verdictMeta(sc.verdict);
      const item = document.createElement("div");
      item.className = "osint-subclaim-item";
      item.innerHTML = `
        <span class="osint-sc-emoji">${emoji}</span>
        <span class="osint-sc-text">${renderText(sc.text ?? sc.claim_text)}</span>
        <span class="osint-sc-conf">${Math.round((sc.confidence || 0) * 100)}%</span>
      `;
      list.appendChild(item);
    });
  }

  // ─── Image Results ───────────────────────────────────────────────────────────
  function renderImageResults(imageResult) {
    const section = panelEl.querySelector("#osint-image-section");
    section.style.display = "block";

    const ocrEl = panelEl.querySelector("#osint-image-ocr");
    const revEl = panelEl.querySelector("#osint-image-reverse");
    const ctxEl = panelEl.querySelector("#osint-image-context");

    ocrEl.textContent = revEl.textContent = ctxEl.textContent = "";
    if (imageResult.ocr_text) {
      ocrEl.innerHTML = `<strong>Extracted Text (OCR):</strong><blockquote>${renderText(imageResult.ocr_text.slice(0, 300))}</blockquote>`;
    }

    if (imageResult.reverse_search_matches?.length) {
      revEl.innerHTML = `<strong>Reverse Image Matches:</strong>`;
      imageResult.reverse_search_matches.slice(0, 3).forEach(m => {
        revEl.innerHTML += `<div class="osint-rev-match">
          ${sourceLink(m)}
          <span class="osint-rev-date">${renderText(m.published_at)}</span>
        </div>`;
      });
    }

    if (imageResult.context_mismatch) {
      ctxEl.innerHTML = `<div class="osint-mismatch-alert">
        🕐 <strong>Context Mismatch:</strong> ${renderText(imageResult.mismatch_description) || "Image predates claimed event by 30+ days."}
      </div>`;
    }
  }

  // ─── Sources ─────────────────────────────────────────────────────────────────
  function renderSources(sources) {
    const list = panelEl.querySelector("#osint-sources-list");
    list.innerHTML = "";

    if (!sources.length) {
      list.innerHTML = `<div class="osint-no-sources">No credible sources found.</div>`;
      return;
    }

    sources.slice(0, 5).forEach(src => {
      const item = document.createElement("div");
      item.className = "osint-source-item";
      const stanceIcon = src.stance === "SUPPORTING" ? "✅" : src.stance === "CONTRADICTING" ? "❌" : "➖";
      const shift = src.credibility_shift
        ? `<span class="osint-cred-shift">${src.credibility_shift > 0 ? "+" : ""}${src.credibility_shift.toFixed(2)}</span>`
        : "";
      item.innerHTML = `
        <div class="osint-source-header">
          ${stanceIcon}
          ${sourceLink(src, "osint-source-name")}
          ${shift}
        </div>
        <div class="osint-source-snippet">${renderText((src.snippet || "").slice(0, 120))}</div>
        <div class="osint-source-meta">Tier ${src.tier ?? "?"} · Credibility: ${((src.credibility ?? 0) * 100).toFixed(0)}%</div>
      `;
      list.appendChild(item);
    });
  }

  // ─── WebSocket Realtime ──────────────────────────────────────────────────────
  function handleWsMessage(data) {
    if (data.stage) updateProgress(data.stage, data.progress ?? 50);
  }

  // ─── Utilities ───────────────────────────────────────────────────────────────
  function updateProgress(label, pct) {
    const el = panelEl?.querySelector("#osint-stage-label");
    const bar = panelEl?.querySelector("#osint-progress-bar");
    if (el) el.textContent = label;
    if (bar) bar.style.width = `${pct}%`;
  }

  function setSection(id, visible) {
    const el = panelEl?.querySelector(`#${id}`);
    if (el) el.style.display = visible ? "block" : "none";
  }

  function showError(msg) {
    setSection("osint-progress-section", false);
    setSection("osint-result-section", false);
    setSection("osint-error-section", true);
    const errEl = panelEl?.querySelector("#osint-error-msg");
    if (errEl) errEl.textContent = msg;
  }

  function verdictMeta(verdict) {
    const map = {
      TRUE:        { emoji: "✅", cls: "osint-v-true"        },
      FALSE:       { emoji: "❌", cls: "osint-v-false"       },
      MISLEADING:  { emoji: "⚠️", cls: "osint-v-misleading"  },
      CONFLICTING: { emoji: "🔀", cls: "osint-v-conflicting" },
      UNVERIFIED:  { emoji: "❓", cls: "osint-v-unverified"  }
    };
    return map[verdict] || { emoji: "❓", cls: "osint-v-unverified" };
  }

  function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

  // ─── Resize Handle ───────────────────────────────────────────────────────────
  function initResize() {
    const handle = document.createElement("div");
    handle.id = "osint-resize-handle";
    panelEl.appendChild(handle);

    let startX, startW;
    handle.addEventListener("mousedown", e => {
      startX = e.clientX;
      startW = panelEl.offsetWidth;
      document.addEventListener("mousemove", onDrag);
      document.addEventListener("mouseup", () => {
        document.removeEventListener("mousemove", onDrag);
      }, { once: true });
    });

    function onDrag(e) {
      const newW = Math.max(300, Math.min(700, startW - (e.clientX - startX)));
      panelEl.style.width = `${newW}px`;
    }
  }

})();
