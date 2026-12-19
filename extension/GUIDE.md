# OSINT Rumor Verifier — Chrome Extension

**Version 5.2.0 · Radio Frequency Team · VIT Code Apex 2.0**

A Chrome extension for the OSINT Rumor Verification Platform that lets you **right-click any text, image, or link** on any webpage to instantly verify claims, extract claims from images, and view structured verdicts with support/contradict ratios.

---

## Features

| Feature | Description |
|---|---|
| ✅ **Right-click text** | Select any text → "Verify Claim" |
| 🖼️ **Right-click image** | Right-click any image → "Scan & Verify Image" |
| 🔗 **Right-click link** | Right-click any link → "Verify Linked Article" |
| 📰 **Right-click page** | Right-click anywhere → "Verify This Page" |
| 📝 **Popup: Text tab** | Paste any claim manually |
| 🖼️ **Popup: Image tab** | Upload or paste image URL for scanning |
| 🔗 **Popup: URL tab** | Enter or auto-fill current page URL |
| 📊 **5 Verdict classes** | TRUE / FALSE / MISLEADING / CONFLICTING / UNVERIFIED |
| 🔀 **Sub-claim breakdown** | Compound claims split and shown per part |
| 📈 **Support/Contradict bar** | Visual evidence split per verdict |
| ⚠️ **Mutation alerts** | Shows similar earlier claims |
| ⚡ **UX buffering** | Shows progress while waiting for the API |
| 📄 **OCR extraction** | Text extracted from images via EasyOCR |

---

## Setup

### 1. Install the Extension in Chrome

1. Open Chrome and go to `chrome://extensions`
2. Enable **Developer Mode** (toggle in top-right)
3. Click **"Load unpacked"**
4. Select the `extension/` folder
5. The 🔍 icon will appear in your toolbar

### 2. Start the Backend

Make sure the FastAPI backend is running:

```bash
# From your project root
cd backend
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

The extension connects to `http://localhost:8000` by default.

---

## Usage

### Right-Click Verification (Context Menu)

1. **Verify Text** — Select any text on a webpage → right-click → **"🔍 Verify Claim"**
2. **Scan Image** — Right-click any image → **"🖼️ Scan & Verify Image"**
3. **Verify Link** — Right-click any hyperlink → **"🔗 Verify Linked Article"**
4. **Verify Page** — Right-click anywhere → **"📰 Verify This Page"**

A side panel slides in from the right with a progress indicator and the result.

### Popup Verification

Click the 🔍 icon in the toolbar to open the popup:
- **Text tab** — Paste a claim (up to 2000 chars)
- **Image tab** — Upload a JPEG/PNG/WEBP or paste an image URL
- **URL tab** — Enter a URL, or click "Use Current Page"

---

## Extension File Structure

```
extension/
├── manifest.json              # Chrome Extension Manifest v3
├── render.js                  # Shared text and citation rendering
├── background/
│   └── background.js          # Service worker: context menus, API calls, WS proxy
├── content/
│   ├── content.js             # Side panel injected into every webpage
│   └── content.css            # Side panel styles
├── popup/
│   ├── popup.html             # Extension toolbar popup
│   ├── popup.css              # Popup styles
│   └── popup.js               # Popup logic: tabs, image upload, result render
└── icons/
    ├── icon16.png
    ├── icon48.png
    └── icon128.png
```

---

## Backend API Endpoints Used

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Backend status check (green dot) |
| `POST` | `/verify` | Verify text, an article headline, or an extracted image claim |
| `GET` | `/dashboard` | Open the built dashboard or redirect to the frontend dev server |

### Request formats

Send one JSON object per request to `POST /verify`.

```json
{ "input_type": "text", "claim": "The city approved a rail project." }
```

```json
{ "input_type": "url", "claim": "https://example.com/article" }
```

```json
{ "input_type": "image", "image_url": "https://example.com/image.jpg" }
```

For uploaded files, supply `image_base64` with a base64 data URL in place of `image_url`. Images up to 10 MiB and 25 megapixels are accepted. Remote URLs must be public HTTP(S) addresses using default ports. URL verification checks the page headline. Image verification checks extracted text or a caption. Neither establishes the origin of a photo.

### Example response

```json
{
  "claim_text": "The city approved a rail project.",
  "verdict": "UNVERIFIED",
  "confidence": 0,
  "verdict_tags": ["Insufficient sources", "Check back later"],
  "explanation": "No sources could be found to verify this claim.",
  "cached": false,
  "is_mutation": false,
  "evidence_count": 0,
  "support_bar": null,
  "sub_claims": [],
  "sources": []
}
```

When sources take a position, `support_bar` includes `support_pct` and `contradict_pct`. Image results also include `image_result.ocr_text`.

---

## Configuration

To change the backend URL, edit the top of these files:
- `background/background.js` → `const API_BASE`
- `popup/popup.js` → `const API_BASE`

---

## Verdict Color Reference

| Verdict | Color | Meaning |
|---|---|---|
| ✅ TRUE | Green | Evidence supports the claim |
| ❌ FALSE | Red | Evidence contradicts the claim |
| ⚠️ MISLEADING | Yellow | Temporal mismatch or deceptive framing |
| 🔀 CONFLICTING | Purple | Evidence is closely divided |
| ❓ UNVERIFIED | Gray | Insufficient credible sources found |

---

*OSINT Rumor Verification Platform · SRS v5.2.0 · Radio Frequency Team*
