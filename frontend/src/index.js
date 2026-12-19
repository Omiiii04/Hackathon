import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";

// The verification UI and report exports live in public/index.html.
function ServiceStatus() {
  const [health, setHealth] = useState(null);

  useEffect(() => {
    let active = true;
    async function refresh() {
      try {
        const base = window.location.port === "8000" ? window.location.origin : "http://localhost:8000";
        const response = await fetch(`${base}/health`, { signal: AbortSignal.timeout(8000) });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (active) setHealth(data);
      } catch {
        if (active) setHealth(false);
      }
    }
    refresh();
    const timer = setInterval(refresh, 30000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  if (health === null) return "Checking services…";
  if (!health) return "Verification service unavailable";

  return Object.entries({
    API: health.version,
    Database: health.db ? "Online" : "Offline",
    Redis: health.redis ? "Online" : "Offline",
    "Stance model": health.models_loaded ? "Loaded" : "Not loaded",
    "Offline mode": health.offline_mode ? "On" : "Off",
  }).map(([name, value]) => (
    <div key={name} className="trace-item">
      <div className="trace-key">{name}</div>
      <div className="trace-value">{value}</div>
    </div>
  ));
}

createRoot(document.getElementById("root")).render(<ServiceStatus />);
