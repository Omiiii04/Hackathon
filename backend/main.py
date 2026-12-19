"""
backend/main.py  —  OSINT Engine — FastAPI entry point (v5.2)
==============================================================

Routes:
  POST  /v1/verify            → enqueue Celery task, return {job_id}
  GET   /v1/status/{job_id}   → poll job result
  WS    /ws/{job_id}          → real-time stage streaming
  GET   /v1/metrics           → system-wide stats
  GET   /v1/history           → last 30 verifications from DB

Compatibility shim (React frontend / no Celery):
  POST  /verify               → synchronous pipeline, returns result directly
  GET   /history              → last 30 from DB
  DELETE /history/clear
  GET   /health
  OPTIONS *                   → CORS preflight handled automatically by middleware
"""

import asyncio
import datetime
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, WebSocket, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import settings
from media import article_claim, image_claim


# ─────────────────────────────────────────────────────────────────────────────
# STARTUP / SHUTDOWN
# ─────────────────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Startup: pre-load BART-MNLI, SentenceTransformer, DB pool, Redis pool.
    Shutdown: gracefully close connections.
    All startup failures are non-fatal — the server continues without that service.
    """
    print("\n" + "=" * 65)
    print("  OSINT Engine v5.2  -  Starting up")
    print("=" * 65)

    # 1. Database (Docker Postgres)
    try:
        from db.database import get_pool, create_all_tables, seed_credibility_data
        await get_pool()
        await create_all_tables()
        await seed_credibility_data()
        print("[Startup] [OK] PostgreSQL pool ready + tables verified")
    except Exception as e:
        print(f"[Startup] [WARN] PostgreSQL unavailable: {e}")
        print("[Startup]        Run: docker compose up -d   (from project root)")

    # 2. Redis
    try:
        from cache.redis_client import redis_ping
        ok = await redis_ping()
        if ok:
            print("[Startup] [OK] Redis ready")
        else:
            print("[Startup] [WARN] Redis unavailable - caching disabled")
    except Exception as e:
        print(f"[Startup] [WARN] Redis error: {e}")

    if not settings.offline_mode:
        try:
            from pipeline.stance import warmup
            await asyncio.to_thread(warmup)
            print("[Startup] [OK] BART-MNLI warm-up complete")
        except Exception as e:
            print(f"[Startup] [WARN] BART-MNLI warm-up skipped: {e}")

        try:
            from pipeline.embedder import embed
            await asyncio.to_thread(embed, "warmup")
            print("[Startup] [OK] SentenceTransformer (MiniLM) ready")
        except Exception as e:
            print(f"[Startup] [WARN] SentenceTransformer skipped: {e}")

    print("=" * 65 + "\n")
    yield

    # Shutdown
    try:
        from db.database import close_pool
        await close_pool()
    except Exception:
        pass
    try:
        from cache.redis_client import close_redis
        await close_redis()
    except Exception:
        pass
    print("[Shutdown] OSINT Engine shut down cleanly.")


# ─────────────────────────────────────────────────────────────────────────────
# APP
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="OSINT Engine — API",
    description="Multimodal claim verification platform (OSINT + AI)",
    version="5.2.0",
    lifespan=lifespan,
)

# ── FIX 1: CORS — explicit origins covering all dev/prod scenarios ────────────
# allow_origins=["*"] conflicts with allow_credentials=True in some browsers.

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",       # React dev server (default CRA port)
        "http://localhost:3001",       # alternate React port
        "http://localhost:5173",       # Vite dev server
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
        "http://127.0.0.1:5173",
        "http://localhost:8080",       # serve / nginx dev
        "http://127.0.0.1:8080",
        "null",                        # file:// origin (index.html opened directly)
    ],
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=False,           # FIX: must be False when allow_origins includes "*"-style
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "Accept",
        "Origin",
        "X-Requested-With",
        "X-Request-ID",
    ],
    expose_headers=["X-Request-ID"],
    max_age=600,
)

# ── FIX 2: Global OPTIONS handler — catches any preflight the middleware misses
@app.options("/{rest_of_path:path}")
async def preflight_handler(rest_of_path: str, request: Request):
    """
    Explicit OPTIONS handler.  The CORSMiddleware should handle this, but
    some reverse-proxy / uvicorn configurations swallow preflight requests
    before they reach the middleware.  This is a belt-and-suspenders fix.
    """
    origin = request.headers.get("origin", "*")
    return JSONResponse(
        content={},
        headers={
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS, PATCH",
            "Access-Control-Allow-Headers": "Content-Type, Authorization, Accept, Origin, X-Requested-With",
            "Access-Control-Max-Age": "600",
        },
    )

# CRA emits absolute /static/... URLs under the build directory.
build_dir = Path(__file__).resolve().parents[1] / "frontend" / "build"
if (build_dir / "static").is_dir():
    app.mount("/static", StaticFiles(directory=build_dir / "static"), name="static")


@app.get("/", include_in_schema=False)
@app.get("/dashboard", include_in_schema=False)
async def dashboard(request: Request):
    if (build_dir / "index.html").is_file():
        return FileResponse(build_dir / "index.html")
    suffix = "#dashboard" if request.url.path == "/dashboard" else ""
    return RedirectResponse("http://localhost:3000/" + suffix)


# ─────────────────────────────────────────────────────────────────────────────
# PYDANTIC MODELS
# ─────────────────────────────────────────────────────────────────────────────

class VerifyRequest(BaseModel):
    claim: str = Field("", max_length=20_000)
    input_type: str = "text"          # text | url | image
    claim_type: str = Field("general", max_length=64)
    image_url: Optional[str] = None
    image_base64: Optional[str] = None


class AsyncVerifyResponse(BaseModel):
    job_id: str
    status: str = "queued"
    websocket_url: str
    poll_url: str


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    stage: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _domain(url: str) -> str:
    try:
        host = urlparse(url).netloc or url
        return host.replace("www.", "").lower()
    except Exception:
        return url.lower()


_LABEL_TO_FLOAT = {"HIGH": 0.90, "MEDIUM": 0.65, "LOW": 0.35}

_BREAKING_KW = re.compile(r"\b(breaks?|breaking|just in|alert|urgent|developing)\b", re.I)
_SCIENTIFIC_KW = re.compile(r"\b(study|research|scientist|vaccine|virus|data|trial|experiment)\b", re.I)
_POLITICAL_KW = re.compile(r"\b(government|president|minister|election|parliament|senate|congress)\b", re.I)


def _detect_claim_type(claim: str, hint: str = "general") -> str:
    if hint and hint not in ("general", "auto"):
        return hint
    if _BREAKING_KW.search(claim):
        return "breaking_news"
    if _SCIENTIFIC_KW.search(claim):
        return "scientific"
    if _POLITICAL_KW.search(claim):
        return "political"
    return "general"


def _tier(cred_float: float) -> int:
    if cred_float >= 0.85:
        return 1
    if cred_float >= 0.55:
        return 2
    if cred_float >= 0.35:
        return 3
    return 4


def _format_for_ui(raw: dict, claim: str, claim_type_hint: str = "general") -> dict:
    """
    Normalise a raw pipeline result dict into the shape the React frontend expects.
    Merges new pipeline schema with old schema for backward compat.
    """
    verdict = raw.get("verdict", "UNVERIFIED")
    confidence = raw.get("confidence", 0.0)
    explanation = raw.get("explanation", "")
    support_ratio = raw.get("support_ratio", 0.5)
    evidence_count = raw.get("evidence_count", 0)
    is_compound = raw.get("is_compound", False)
    cached = raw.get("cached", False)
    proc_ms = raw.get("processing_ms", raw.get("processing_time_ms", 0))
    algo_trace = raw.get("algorithm_trace", {})
    llm_provider = raw.get("llm_provider", algo_trace.get("llm_provider_used", "local_llm"))

    # ── Sources ───────────────────────────────────────────────────────────────
    ui_sources = []
    for s in raw.get("sources", []):
        cred_raw = s.get("credibility_score", s.get("credibility", 0.65))
        # Handle string labels from old format
        if isinstance(cred_raw, str):
            cred_float = _LABEL_TO_FLOAT.get(cred_raw.upper(), 0.65)
        else:
            cred_float = float(cred_raw)

        ui_sources.append({
            "name": s.get("source", s.get("name", s.get("title", "Unknown")))[:40],
            "domain": _domain(s.get("url", "")),
            "tier": _tier(cred_float),
            "credibility": round(cred_float, 3),
            "stance": s.get("stance", "NEUTRAL"),
            "date": s.get("published_at") or "Date unknown",
            "title": s.get("title", ""),
            "snippet": s.get("snippet", ""),
            "shift": 0,
            "url": s.get("url", ""),
        })

    # ── Support bar ───────────────────────────────────────────────────────────
    support_pct = round(support_ratio * 100)
    support_bar = None
    if evidence_count and algo_trace.get("neutral_count", 0) < evidence_count:
        support_bar = {"support_pct": support_pct, "contradict_pct": 100 - support_pct}

    # ── Claim type ────────────────────────────────────────────────────────────
    claim_type = raw.get("claim_type") or _detect_claim_type(claim, claim_type_hint)

    # ── Verdict tags ──────────────────────────────────────────────────────────
    verdict_tags = _build_verdict_tags(verdict, algo_trace, is_compound, evidence_count)

    # ── Evidence graph ────────────────────────────────────────────────────────
    evidence_graph = _build_evidence_graph(ui_sources)

    # ── UI trace ──────────────────────────────────────────────────────────────
    ui_trace = {
        "support_ratio": round(support_ratio, 3),
        "total_evidence_items": evidence_count,
        "tier1_sources_found": algo_trace.get("tier1_count", 0),
        "early_exit_triggered": algo_trace.get("early_exit", False),
        "early_exit_reason": algo_trace.get("early_exit_reason", ""),
        "event_date": algo_trace.get("event_date") or "unknown",
        "utterance_date": datetime.date.today().isoformat(),
        "confidence_raw": algo_trace.get("confidence_raw", round(confidence, 3)),
        "confidence_final": round(confidence, 3),
        "claim_type": claim_type,
        "supporting_count": algo_trace.get("supporting_count", 0),
        "contradicting_count": algo_trace.get("contradicting_count", 0),
        "neutral_count": algo_trace.get("neutral_count", 0),
        "avg_credibility": algo_trace.get("avg_credibility", 0),
        "agreement": algo_trace.get("agreement", 0),
        "llm_provider_used": llm_provider,
        # FIX 3: include threshold fields the frontend trace tab expects
        "threshold_TRUE": algo_trace.get("threshold_TRUE", 0.75),
        "threshold_FALSE": algo_trace.get("threshold_FALSE", 0.25),
        "temporal_mismatch": algo_trace.get("temporal_mismatch", False),
        "echo_chamber_penalty": algo_trace.get("echo_chamber_penalty", False),
    }

    return {
        # Core
        "verdict": verdict,
        "localized_verdict": raw.get("localized_verdict"),
        "confidence": confidence,
        "explanation": explanation,
        "llm_provider": llm_provider,
        "claim_type": claim_type,
        # FIX 4: include claim_text so the frontend can display it in the
        # verdict card without needing to pass it separately
        "claim_text": claim,
        # Timing
        "processing_ms": proc_ms,
        "cached": cached,
        # Evidence
        "support_ratio": round(support_ratio, 3),
        "evidence_count": evidence_count,
        "support_bar": support_bar,
        # Decoration
        "verdict_tags": verdict_tags,
        "is_compound": is_compound,
        "is_mutation": raw.get("is_mutation", False),
        "adversarial": False,
        "adversarial_signal": "",
        # Detail
        "sources": ui_sources,
        "sub_claims": raw.get("sub_claims", []),
        "trace": ui_trace,
        "evidence_graph": evidence_graph,
        "mutation_chain": raw.get("mutation_chain", []),
        "algorithm_trace": algo_trace,
    }


def _build_verdict_tags(
    verdict: str,
    trace: dict,
    is_compound: bool,
    evidence_count: int,
) -> List[str]:
    tags: List[str] = []
    tier1 = trace.get("tier1_count", 0)
    agree = trace.get("agreement", 0)

    if tier1 >= 3:
        tags.append(f"{tier1} Tier-1 sources")
    elif tier1 >= 1:
        tags.append(f"{tier1} Tier-1 source{'s' if tier1 > 1 else ''}")

    if agree >= 0.7:
        tags.append("High agreement")
    elif agree < 0.3 and trace.get("supporting_count") and trace.get("contradicting_count"):
        tags.append("Split evidence")

    if evidence_count >= 10:
        tags.append("Strong evidence base")
    elif evidence_count == 0:
        tags.append("Insufficient sources")

    if is_compound:
        tags.append("Compound claim")

    if verdict == "MISLEADING":
        tags.append("Context missing")
    elif verdict == "CONFLICTING":
        tags.append("Genuine disagreement")
    elif verdict == "UNVERIFIED":
        tags.append("Check back later")
    elif verdict == "FALSE":
        tags.append("Widely contradicted")
    elif verdict == "TRUE":
        tags.append("Well supported")

    return tags[:5]


def _build_evidence_graph(sources: List[dict]) -> Dict[str, Any]:
    nodes = [
        {
            "id": s.get("domain", "unknown"),
            "tier": s.get("tier", 3),
            "stance": s.get("stance", "NEUTRAL"),
            "score": round(s.get("credibility", 0.5), 2),
        }
        for s in sources
    ]
    edges = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if a["stance"] == b["stance"]:
                overlap = round((a["score"] + b["score"]) / 2 * 0.85, 2)
                edges.append({
                    "source": a["id"],
                    "target": b["id"],
                    "claim_overlap": overlap,
                })
    return {"nodes": nodes, "edges": edges}


async def _extract_claim_from_request(body: VerifyRequest) -> str:
    if body.input_type == "image" or body.image_url or body.image_base64:
        return await image_claim(body.image_base64, body.image_url)
    if body.input_type == "url":
        return await article_claim(body.claim.strip())
    if body.input_type != "text":
        raise HTTPException(400, "Use text, url or image as input_type.")
    return body.claim.strip()


async def _translate(claim: str) -> tuple[str, str]:
    if settings.offline_mode:
        return claim, "en"
    try:
        from translator import detect_lang, translate_to_en
    except ImportError:
        return claim, "en"
    language = await asyncio.to_thread(detect_lang, claim)
    if language == "en":
        return claim, language
    return await asyncio.to_thread(translate_to_en, claim, language), language


async def _sync_pipeline(claim: str, claim_type: str) -> dict:
    from pipeline.verification import verify
    try:
        return await verify(None, claim, claim_type)
    except (ImportError, OSError, RuntimeError) as exc:
        raise HTTPException(503, "Verification model unavailable. Check the server model setup.") from exc


@app.post("/v1/verify", response_model=AsyncVerifyResponse)
async def v1_verify(body: VerifyRequest, request: Request):
    """
    Async verification: enqueue Celery task, return job_id + WebSocket URL.
    Client should:
      1. Connect to ws://host/ws/{job_id} for real-time stages
      2. OR poll GET /v1/status/{job_id} every 2s
    """
    claim = await _extract_claim_from_request(body)
    if not claim:
        raise HTTPException(status_code=400, detail="No claim text could be extracted.")

    claim, _ = await _translate(claim)
    job_id = str(uuid.uuid4())

    from cache.redis_client import set_job_status
    from tasks import verify_claim_task
    unavailable = "Verification queue unavailable. Try the synchronous /verify endpoint."
    if not await set_job_status(job_id, "queued", ttl=3600):
        raise HTTPException(503, unavailable)
    try:
        await asyncio.to_thread(
            verify_claim_task.apply_async,
            args=[job_id, claim, body.claim_type or "general"],
            task_id=job_id,
            retry=False,
        )
    except Exception as exc:
        await set_job_status(job_id, "failed", data={"error": unavailable})
        raise HTTPException(503, unavailable) from exc

    return AsyncVerifyResponse(
        job_id=job_id,
        status="queued",
        websocket_url=str(request.url_for("websocket_endpoint", job_id=job_id)),
        poll_url=f"/v1/status/{job_id}",
    )


@app.get("/v1/status/{job_id}", response_model=JobStatusResponse)
async def v1_status(job_id: str):
    """Poll for job result. Returns stage + result when complete."""
    from cache.redis_client import get_job_status
    job = await get_job_status(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or expired.")
    return JobStatusResponse(
        job_id=job_id,
        status=job.get("status", "unknown"),
        stage=job.get("status"),
        result=job.get("data") if job.get("status") == "complete" else None,
        error=job.get("data", {}).get("error") if job.get("status") == "failed" else None,
    )


@app.websocket("/ws/{job_id}")
async def websocket_endpoint(websocket: WebSocket, job_id: str):
    """Real-time WebSocket stage streaming for a verification job."""
    from ws.manager import listen_for_job
    await listen_for_job(job_id, websocket)


@app.get("/history")
@app.get("/v1/history")
async def v1_history(limit: int = Query(30, ge=1, le=100)):
    from db.database import get_pool
    from db.repository import get_recent_reports

    try:
        rows = await get_recent_reports(await get_pool(), limit)
    except Exception as exc:
        raise HTTPException(503, "Verification history is unavailable.") from exc
    return {"history": [
        {**row, "claim": row["claim_text"], "timestamp": row["created_at"].strftime("%Y-%m-%d %H:%M")}
        for row in rows
    ]}


@app.get("/v1/mutation-chains")
async def v1_mutation_chains():
    from db.database import get_pool
    from db.repository import get_recent_chains

    try:
        return {"chains": await get_recent_chains(await get_pool())}
    except Exception as exc:
        raise HTTPException(503, "Mutation history is unavailable.") from exc


@app.get("/v1/source-credibility")
async def v1_source_credibility():
    from credibility import DOMAIN_SCORES, get_credibility_tier

    return {"sources": [
        {"name": domain, "domain": domain, "credibility": score, "tier": get_credibility_tier(score)}
        for domain, score in DOMAIN_SCORES.items()
    ]}


@app.get("/v1/metrics")
async def v1_metrics():
    """System-wide metrics for the dashboard."""
    from services.circuit_breaker import all_breaker_statuses
    from cache.redis_client import redis_ping

    metrics = {
        "version": "5.2.0",
        "redis_connected": False,
        "db_connected": False,
        "offline_mode": settings.offline_mode,
        "circuit_breakers": all_breaker_statuses(),
        "verdict_distribution": {},
        "total_reports": 0,
    }

    try:
        metrics["redis_connected"] = await redis_ping()
    except Exception:
        pass

    try:
        from db.database import get_pool, db_ping
        from db.repository import get_verdict_distribution
        metrics["db_connected"] = await db_ping()
        if metrics["db_connected"]:
            pool = await get_pool()
            dist = await get_verdict_distribution(pool)
            metrics["verdict_distribution"] = dist
            metrics["total_reports"] = sum(dist.values())
    except Exception:
        pass

    return metrics


# ─────────────────────────────────────────────────────────────────────────────
# COMPATIBILITY SHIM  (React frontend uses these routes directly)
# ─────────────────────────────────────────────────────────────────────────────

class VerifyRequestCompat(VerifyRequest):
    text: str = Field("", max_length=20_000)


@app.post("/verify")
async def verify_compat(body: VerifyRequestCompat):
    """Return the report inline, accepting either claim or legacy text."""
    body.claim = body.claim.strip() or body.text.strip()
    original = await _extract_claim_from_request(body)
    if not original:
        raise HTTPException(400, "No claim text could be extracted.")

    claim, language = await _translate(original)
    raw = await _sync_pipeline(claim, body.claim_type or "general")
    report = _format_for_ui(raw, original, body.claim_type or "general")
    if language != "en":
        from translator import translate_verdict
        report["localized_verdict"] = await asyncio.to_thread(translate_verdict, raw["verdict"], language)
    if body.image_url or body.image_base64:
        report["image_result"] = {"ocr_text": original}
    return report


@app.get("/health")
async def health():
    """Health check — used by frontend and load balancers."""
    from cache.redis_client import redis_ping
    from db.database import db_ping

    redis_ok = False
    db_ok = False

    try:
        redis_ok = await redis_ping()
    except Exception:
        pass
    try:
        db_ok = await db_ping()
    except Exception:
        pass

    # Check BART is loaded
    try:
        from pipeline.stance import _classifier
        bart_ok = _classifier is not None
    except Exception:
        bart_ok = False

    return {
        "status": "ok",
        "version": "5.2.0",
        "message": "OSINT Engine is running",
        "models_loaded": bart_ok,
        "redis": redis_ok,
        "db": db_ok,
        "offline_mode": settings.offline_mode,
    }


@app.delete("/history/clear")
async def clear_history():
    raise HTTPException(501, "Shared database history cannot be cleared through this endpoint.")
