// Keep publisher, OCR and claim text separate from the extension markup.
function renderText(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
}

function sourceLink(source, className = "") {
  const label = renderText(source.name || source.title || source.url);
  try {
    const url = new URL(source.url);
    if (["http:", "https:"].includes(url.protocol)) {
      return `<a href="${renderText(url.href)}" target="_blank" rel="noopener noreferrer" class="${className}">${label}</a>`;
    }
  } catch { /* Show the citation as plain text. */ }
  return `<span class="${className}">${label}</span>`;
}
