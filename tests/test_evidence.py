import asyncio
import datetime as dt

import pytest

from config import settings
from credibility import get_credibility_score
from models import EvidenceItem
from pipeline.aggregator import aggregate
from pipeline.temporal import parse_datetime
from pipeline.verdict import compute_verdict
from sources import collector


@pytest.mark.parametrize("stance", ["SUPPORTING", "CONTRADICTING"])
def test_neutral_sources_cannot_corroborate_one_publisher(stance):
    evidence = [
        EvidenceItem("Title", "Excerpt", f"https://{host}/story", host, vote, 0.95)
        for host, vote in [("a.news.org", stance), ("b.news.org", stance), ("other.org", "NEUTRAL")]
    ]
    agg = aggregate(evidence)
    assert not agg.early_exit
    assert compute_verdict(agg, evidence)[0] == "UNVERIFIED"


@pytest.mark.parametrize("url", [
    "https://news.example/story/reuters.com",
    "https://bbc.com.example/story",
    "https://news.example/?link=www.gov",
    "https://notbbc.com",
])
def test_unrelated_domains_do_not_inherit_publisher_scores(url):
    assert get_credibility_score(url) == 0.40


def test_most_specific_publisher_wins():
    assert get_credibility_score("https://pubmed.ncbi.nlm.nih.gov/123") == 0.94
    assert get_credibility_score("https://news.bbc.co.uk/123") == 0.95


def test_dates_use_utc_before_comparing_event_days():
    assert parse_datetime("2025-01-02T02:00:00+05:30") == dt.datetime(2025, 1, 1, 20, 30)


def test_unknown_publication_date_stays_unknown():
    item = EvidenceItem("Title", "Excerpt", "https://example.org", "News")
    aggregate([item], "Breaking news today")
    assert item.published_at is None


def test_news_published_at_reaches_verdict(monkeypatch):
    import httpx

    async def respond(self, url, **kwargs):
        return httpx.Response(200, json={"status": "ok", "articles": [{
            "url": "https://example.com/story", "title": "A report",
            "publishedAt": "2024-04-01T18:00:00Z",
        }]})

    monkeypatch.setattr(settings, "news_api_key", "test")
    monkeypatch.setattr(httpx.AsyncClient, "get", respond)
    evidence = asyncio.run(collector._newsapi("claim", 1))
    agg = aggregate(evidence, "A new event in 2025")
    assert evidence[0].temporal_alignment < 0.5
    assert compute_verdict(agg, evidence)[2][0]["published_at"] == "2024-04-01"


def test_offline_collectors_never_query_publishers(monkeypatch):
    calls = []

    async def provider(*args):
        calls.append(args)
        return []

    async def no_cache(claim):
        return None

    monkeypatch.setattr(settings, "offline_mode", True)
    monkeypatch.setattr("cache.redis_client.get_cached_result", no_cache)
    for name in ("wikipedia", "factcheck", "newsapi", "gdelt", "duckduckgo", "reddit", "serpapi"):
        monkeypatch.setattr(collector, "_" + name, provider)
    asyncio.run(collector.collect_all_evidence("private claim"))
    for stage in (1, 2):
        asyncio.run(collector.collect_evidence_stage("private claim", stage))
    assert calls == []


def test_retrieval_timeout_preserves_completed_sources(monkeypatch):
    item = EvidenceItem("Title", "Excerpt", "https://example.org", "News")

    async def fast(*args):
        return [item]

    async def slow(*args):
        await asyncio.sleep(10)

    monkeypatch.setattr(settings, "offline_mode", False)
    monkeypatch.setattr(settings, "gather_timeout_seconds", 0.02)
    monkeypatch.setattr(collector, "_wikipedia", fast)
    monkeypatch.setattr(collector, "_factcheck", slow)
    monkeypatch.setattr(collector, "_newsapi", slow)
    assert asyncio.run(collector.collect_evidence_stage("claim", 1)) == [item]
