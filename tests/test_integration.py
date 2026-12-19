import asyncio
import sys
import datetime as dt
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import numpy as np
import pytest

import main
import tasks
from cache import redis_client
from config import settings
from db import database, repository
from models import EvidenceItem
from pipeline import mutation
from pipeline.aggregator import aggregate
from pipeline.verdict import compute_verdict


def request(path, body=None):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app, raise_app_exceptions=False),
            base_url="https://verify.example",
        ) as client:
            if body is not None:
                return await client.post(path, json=body)
            return await client.get(path)
    return asyncio.run(run())


class Pool:
    def __init__(self):
        self.rows = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, query, *args):
        return {"id": "report"}

    async def execute(self, query, *args):
        self.rows.append(args)


def test_save_report_accepts_verdict_sources():
    evidence = [EvidenceItem("Breaking", "News", "https://bbc.com/a", "BBC", "SUPPORTING", 0.95)]
    sources = compute_verdict(aggregate(evidence), evidence)[2]
    pool = Pool()
    asyncio.run(repository.save_report(pool, "claim", {"sources": sources}))
    assert pool.rows[0][:6] == ("report", "bbc.com", "BBC", "https://bbc.com/a", 0.95, "SUPPORTING")


def test_every_pool_connection_registers_vectors(monkeypatch):
    connections = [Pool(), Pool()]
    registered = []

    async def register(conn):
        registered.append(conn)

    async def create_pool(*args, init=None, **kwargs):
        if init:
            for conn in connections:
                await init(conn)
        return connections[0]

    monkeypatch.setattr(database, "_pool", None)
    monkeypatch.setattr(database, "register_vector", register)
    monkeypatch.setattr(database.asyncpg, "create_pool", create_pool)
    asyncio.run(database.get_pool())
    assert registered == connections


def test_detect_mutation_persists_link(monkeypatch):
    pool = Pool()
    monkeypatch.setattr(repository, "find_similar_claims", AsyncMock(return_value=[
        {"id": "prior", "text": "Older claim", "similarity": 0.88},
    ]))
    asyncio.run(mutation.detect_mutation("Current claim", [], "current", pool))
    assert pool.rows == [("prior", "current", 0.88)]


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setitem(sys.modules, "translator", None)
    monkeypatch.setattr(settings, "offline_mode", False)
    monkeypatch.setattr(database, "get_pool", AsyncMock(side_effect=OSError("offline")))
    monkeypatch.setattr(redis_client, "get_cached_result", AsyncMock(return_value=None))
    for name in ("cache_result", "set_job_status", "publish_stage"):
        monkeypatch.setattr(redis_client, name, AsyncMock(return_value=True))
    monkeypatch.setattr("pipeline.claim_parser._nlp", False)


@pytest.mark.parametrize("worker", [True, False])
def test_verification_uses_claim_dates_in_real_entry_points(monkeypatch, isolated, worker):
    evidence = [
        EvidenceItem("Title", "Details", f"https://{domain}/a", domain, "SUPPORTING", 0.94,
                     published_at="2020-04-01")
        for domain in ["bbc.com", "reuters.com"]
    ]
    monkeypatch.setattr("sources.collector.collect_all_evidence", AsyncMock(return_value=evidence))
    monkeypatch.setattr("pipeline.embedder.embed", lambda text: np.array([0.1]))
    monkeypatch.setattr("pipeline.embedder.rank_evidence", lambda emb, items: items)
    monkeypatch.setattr("pipeline.stance.classify_stance_bulk", lambda items, claim: items)
    monkeypatch.setattr("services.llm_service.generate_explanation", AsyncMock(return_value=("Test", "template")))
    claim = "This happened in 2025."
    job = tasks._run_full_pipeline("job", claim, "general") if worker else main._sync_pipeline(claim, "general")
    result = asyncio.run(job)
    assert result["verdict"] == "UNVERIFIED"
    assert result["algorithm_trace"]["temporal_mismatch"]
    assert main._format_for_ui(result, claim)["sources"][0]["date"] == "2020-04-01"


def test_offline_cache_miss_returns_unverified_without_models(isolated, monkeypatch):
    monkeypatch.setattr(settings, "offline_mode", True)
    monkeypatch.setattr("pipeline.embedder.embed", lambda text: pytest.fail("Loaded model"))
    response = request("/verify", {"text": "An uncached claim"})
    assert response.status_code == 200
    assert response.json()["evidence_count"] == 0
    assert response.json()["verdict"] == "UNVERIFIED"


@pytest.mark.parametrize("path", ["/history", "/v1/history"])
def test_unavailable_db_does_not_invent_history(isolated, path):
    response = request(path)
    assert response.status_code == 503


def test_history_keeps_full_text_and_api_aliases(monkeypatch, isolated):
    monkeypatch.setattr(database, "get_pool", AsyncMock(return_value=Pool()))
    claim = "A detailed claim " * 12
    monkeypatch.setattr(repository, "get_recent_reports", AsyncMock(return_value=[
        {"created_at": dt.datetime(2026, 1, 1), "claim_text": claim, "verdict": "TRUE"},
    ]))
    for path in ["/v1/history", "/history"]:
        row = request(path).json()["history"][0]
        assert row["claim"] == claim
        assert row["timestamp"].startswith("2026-01-01")


def test_source_directory_agrees_with_scores():
    from credibility import DOMAIN_SCORES, get_credibility_tier
    sources = request("/v1/source-credibility").json()["sources"]
    assert {s["domain"]: s["credibility"] for s in sources} == DOMAIN_SCORES
    assert all(s["tier"] == get_credibility_tier(s["credibility"]) for s in sources)


def test_job_links_use_request_host_and_protocol(monkeypatch, isolated):
    monkeypatch.setattr(tasks.verify_claim_task, "apply_async", lambda **kwargs: None)
    monkeypatch.setattr(settings, "offline_mode", True)
    job = request("/v1/verify", {"claim": "An example"}).json()
    assert job["websocket_url"] == "wss://verify.example/ws/" + job["job_id"]


def test_worker_reuses_an_open_loop_for_connection_pools():
    async def get_loop():
        return asyncio.get_running_loop()

    first = tasks._run_async(get_loop())
    assert not first.is_closed()
    assert tasks._run_async(get_loop()) is first


@pytest.mark.parametrize("body", [
    {"input_type": "image", "image_base64": "not-base64"},
    {"input_type": "image", "claim": "Not an image"},
    {"input_type": "url", "claim": "file:///not-a-webpage"},
    {"input_type": "url", "claim": "http://127.0.0.1/story"},
])
def test_invalid_media_returns_client_error(isolated, monkeypatch, body):
    monkeypatch.setattr(main, "_sync_pipeline", AsyncMock(return_value={}))
    response = request("/verify", body)
    assert response.status_code == 400


def test_url_verifies_headline_instead_of_address(isolated, monkeypatch):
    async def send(self, req, **kwargs):
        assert req.headers["host"] == "93.184.216.34"
        return httpx.Response(200, request=req, headers={"Content-Type": "text/html"},
                              text="<title>Paper</title><h1>City &amp; state <em>agree</em></h1>")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(main, "_sync_pipeline", AsyncMock(return_value={}))
    response = request("/verify", {"input_type": "url", "claim": "https://93.184.216.34/story"})
    assert response.status_code == 200
    assert response.json()["claim_text"] == "City & state agree"


def test_image_verification_returns_extracted_text_without_loading_ocr(isolated, monkeypatch):
    import base64
    import io
    from PIL import Image
    from unittest.mock import Mock

    image = io.BytesIO()
    Image.new("RGB", (2, 2)).save(image, format="PNG")
    monkeypatch.setattr("requests.get", Mock(return_value=Mock(json=lambda: {"data": [{"id": "vision"}]})))
    result = {"choices": [{"message": {"content": "Local train delayed"}}]}
    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=200, json=lambda: result)))
    monkeypatch.setattr(main, "_sync_pipeline", AsyncMock(return_value={}))
    response = request("/verify", {"input_type": "image",
                                   "image_base64": base64.b64encode(image.getvalue()).decode()})
    assert response.status_code == 200
    assert response.json()["image_result"]["ocr_text"] == "Local train delayed"


def test_mutation_endpoint_returns_stored_pairs(isolated, monkeypatch):
    pool = Pool()
    pool.fetch = AsyncMock(return_value=[
        {"original_id": "1", "original": "Original", "text": "Variant", "similarity": 0.9,
         "first_seen": "2026-01-01", "date": "2026-01-03", "verdict": "TRUE",
         "confidence": 0.81, "variant_verdict": "FALSE"},
    ])
    monkeypatch.setattr(database, "get_pool", AsyncMock(return_value=pool))
    chains = request("/v1/mutation-chains").json()["chains"]
    assert chains and chains[0]["original"] == "Original"
    assert chains[0]["variants"][0]["verdict"] == "FALSE"


def test_no_false_success_for_clear(isolated):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://localhost") as client:
            return await client.delete("/history/clear")

    assert not asyncio.run(run()).is_success


def test_dashboard_build_is_served_at_its_actual_asset_paths():
    from pathlib import Path
    import json

    manifest = Path(__file__).resolve().parents[1] / "frontend/build/asset-manifest.json"
    if not manifest.exists():
        pytest.skip("Run npm run build in frontend to test packaged assets")
    for path in ("/", "/dashboard"):
        assert request(path).status_code == 200
    for asset in json.loads(manifest.read_text())["entrypoints"]:
        assert request("/" + asset).status_code == 200


def test_queue_unavailable_is_an_actionable_error(isolated, monkeypatch):
    def broker_down(**kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr(tasks.verify_claim_task, "apply_async", broker_down)
    assert request("/v1/verify", {"claim": "Sample"}).status_code == 503


def test_offline_startup_does_not_announce_loaded_models(isolated, monkeypatch, capsys):
    monkeypatch.setattr(settings, "offline_mode", True)
    monkeypatch.setattr(redis_client, "redis_ping", AsyncMock(return_value=False))

    async def startup():
        async with main.lifespan(main.app):
            pass

    asyncio.run(startup())
    output = capsys.readouterr().out
    assert "warm-up complete" not in output
    assert "MiniLM) ready" not in output


def test_trace_shows_real_thresholds():
    items = [EvidenceItem("News", "Snippet", "https://" + domain, domain, "SUPPORTING", 0.6)
             for domain in ("news.org", "another.org")]
    verdict, _, _, trace = compute_verdict(aggregate(items), items)
    assert verdict == "TRUE"
    assert trace["threshold_TRUE"] == pytest.approx(0.675)


def test_unavailable_models_return_service_error(isolated, monkeypatch):
    monkeypatch.setattr("sources.collector.collect_all_evidence", AsyncMock(return_value=[
        EvidenceItem("Title", "Text", "https://example.org", "Example"),
    ]))

    def unavailable(text):
        raise ImportError("missing model dependency")

    monkeypatch.setattr("pipeline.embedder.embed", unavailable)
    response = request("/verify", {"claim": "Test claim"})
    assert response.status_code == 503
    assert "model" in response.json()["detail"].lower()


def test_empty_search_is_recorded_but_not_cached(monkeypatch, isolated):
    pool = Pool()
    monkeypatch.setattr(database, "get_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr("sources.collector.collect_all_evidence", AsyncMock(return_value=[]))
    saved = []

    async def store(pool, claim_id, result):
        saved.append(result["verdict"])

    monkeypatch.setattr(repository, "save_report", store)
    asyncio.run(tasks._run_full_pipeline("job", "Empty results", "general"))
    assert saved == ["UNVERIFIED"]
    redis_client.cache_result.assert_not_awaited()


def test_cache_does_not_reuse_legacy_verdicts(monkeypatch):
    import hashlib
    import json
    from unittest.mock import Mock

    claim = "Test claim"
    legacy = "claim:" + hashlib.md5(claim.lower().encode()).hexdigest()
    values = {legacy: json.dumps({"verdict": "TRUE"})}
    db = Mock(get=AsyncMock(side_effect=values.get))
    monkeypatch.setattr(redis_client, "get_redis", AsyncMock(return_value=db))
    assert asyncio.run(redis_client.get_cached_result(claim)) is None


def test_worker_completion_between_status_check_and_subscription(monkeypatch):
    from unittest.mock import Mock
    from ws.manager import listen_for_job

    status = {"status": "queued"}
    result = {"verdict": "TRUE"}

    class Subscription:
        closed = False

        async def subscribe(self, channel):
            status.update(status="complete", data=result)

        async def listen(self):
            for event in []:
                yield event

        async def get_message(self, **kwargs):
            return None

        async def aclose(self):
            self.closed = True

    subscription = Subscription()
    monkeypatch.setattr(redis_client, "get_job_status", AsyncMock(side_effect=lambda job: status.copy()))
    monkeypatch.setattr(redis_client, "get_redis", AsyncMock(return_value=Mock(pubsub=lambda: subscription)))
    socket = AsyncMock()
    asyncio.run(listen_for_job("job", socket))
    socket.send_json.assert_awaited_once()
    assert socket.send_json.await_args.args[0]["result"] == result
    assert subscription.closed


def test_db_diagnostic_does_not_connect_on_import(monkeypatch):
    import importlib
    import asyncpg

    connect = AsyncMock(side_effect=OSError("No connection"))
    monkeypatch.setattr(asyncpg, "connect", connect)
    importlib.reload(importlib.import_module("test_db"))
    connect.assert_not_awaited()


def test_neutral_evidence_does_not_imply_a_split():
    items = [EvidenceItem("Topic", "No stance", "https://" + domain, domain, "NEUTRAL", 0.8)
             for domain in ("news.org", "another.org")]
    verdict, confidence, sources, trace = compute_verdict(aggregate(items), items)
    report = main._format_for_ui({
        "verdict": verdict, "confidence": confidence, "sources": sources,
        "algorithm_trace": trace, "evidence_count": len(items),
    }, "A claim")
    assert report["support_bar"] is None
    assert "Split evidence" not in report["verdict_tags"]
    assert report["trace"]["confidence_raw"] > report["trace"]["confidence_final"]


def test_remote_input_rechecks_redirect_destination(isolated, monkeypatch):
    calls = []

    async def redirect(self, req):
        calls.append(req.url.host)
        return httpx.Response(302, headers={"location": "http://127.0.0.1/private"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", redirect)
    response = request("/verify", {"input_type": "url", "claim": "https://93.184.216.34/story"})
    assert response.status_code == 400
    assert calls == ["93.184.216.34"]


def test_oversized_input_returns_explicit_limit(isolated, monkeypatch):
    monkeypatch.setattr(main, "_sync_pipeline", AsyncMock(return_value={}))
    response = request("/verify", {"claim": "x" * 20_001})
    assert response.status_code in (413, 422)
