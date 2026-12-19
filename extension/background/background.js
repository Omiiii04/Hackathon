// background/background.js
// OSINT Rumor Verifier — Service Worker
// Handles context menus, API calls, and message routing

const API_BASE = "http://localhost:8000"; // FastAPI backend
const WS_BASE  = "ws://localhost:8000";

// ─── Context Menu Setup ─────────────────────────────────────────────────────

chrome.runtime.onInstalled.addListener(() => {
  // Text verification
  chrome.contextMenus.create({
    id: "verify-text",
    title: "🔍 Verify Claim",
    contexts: ["selection"]
  });

  // Image scanning
  chrome.contextMenus.create({
    id: "verify-image",
    title: "🖼️ Scan & Verify Image",
    contexts: ["image"]
  });

  // Link/URL verification
  chrome.contextMenus.create({
    id: "verify-link",
    title: "🔗 Verify Linked Article",
    contexts: ["link"]
  });

  // Page-level — verify current page headline
  chrome.contextMenus.create({
    id: "verify-page",
    title: "📰 Verify This Page",
    contexts: ["page"]
  });
});

// ─── Context Menu Click Handler ──────────────────────────────────────────────

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  switch (info.menuItemId) {
    case "verify-text": {
      const claim = info.selectionText?.trim();
      if (!claim) return;
      openPanel(tab, { type: "text", claim });
      break;
    }
    case "verify-image": {
      const imageUrl = info.srcUrl;
      if (!imageUrl) return;
      openPanel(tab, { type: "image", imageUrl, pageUrl: tab.url });
      break;
    }
    case "verify-link": {
      const url = info.linkUrl;
      if (!url) return;
      openPanel(tab, { type: "url", url });
      break;
    }
    case "verify-page": {
      openPanel(tab, { type: "url", url: tab.url });
      break;
    }
  }
});

// ─── Open Side Panel (inject into tab) ───────────────────────────────────────

async function openPanel(tab, payload) {
  try {
    await chrome.tabs.sendMessage(tab.id, { type: "OPEN_PANEL", payload });
  } catch {
    // Restricted tabs cannot host the panel. Offer the request in the popup instead.
    await chrome.storage.session.set({ pendingVerification: payload });
  }
}

// ─── Message Listener (from content / popup) ─────────────────────────────────

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "VERIFY_CLAIM") {
    handleVerification(msg.payload).then(sendResponse);
    return true; // keep channel open for async
  }
  if (msg.type === "VERIFY_IMAGE") {
    handleImageVerification(msg.payload).then(sendResponse);
    return true;
  }
  if (msg.type === "GET_PENDING") {
    chrome.storage.session.get("pendingVerification").then(result => {
      sendResponse(result.pendingVerification || null);
      chrome.storage.session.remove("pendingVerification");
    });
    return true;
  }
});

// ─── Text/URL Verification ────────────────────────────────────────────────────

function handleVerification(payload) {
  return verify(payload.type === "url"
    ? { input_type: "url", claim: payload.url }
    : { input_type: "text", claim: payload.claim });
}

function handleImageVerification({ imageUrl }) {
  return verify(imageUrl?.startsWith("data:")
    ? { input_type: "image", image_base64: imageUrl }
    : { input_type: "image", image_url: imageUrl });
}

async function verify(body) {
  try {
    const response = await fetch(`${API_BASE}/verify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      return { success: false, error: typeof error?.detail === "string"
        ? error.detail : `Verification failed (HTTP ${response.status})` };
    }
    return { success: true, data: await response.json() };
  } catch (err) {
    return { success: false, error: err.message };
  }
}

// ─── WebSocket Helper (for content script to use via messaging) ───────────────
// The content script can't open WebSockets itself cleanly cross-origin in MV3,
// so we proxy WS events through the service worker.

const wsConnections = {};

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "WS_CONNECT") {
    const { taskId } = msg;
    const ws = new WebSocket(`${WS_BASE}/ws/${taskId}`);
    wsConnections[taskId] = ws;

    ws.onmessage = (event) => {
      chrome.tabs.sendMessage(sender.tab.id, {
        type: "WS_MESSAGE",
        taskId,
        data: JSON.parse(event.data)
      });
    };

    ws.onerror = () => {
      chrome.tabs.sendMessage(sender.tab.id, {
        type: "WS_ERROR",
        taskId
      });
    };

    ws.onclose = () => {
      chrome.tabs.sendMessage(sender.tab.id, {
        type: "WS_CLOSE",
        taskId
      });
      delete wsConnections[taskId];
    };

    sendResponse({ connected: true });
    return true;
  }
});
