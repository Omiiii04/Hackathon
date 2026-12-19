"""Verification shared by the HTTP endpoint and Celery worker."""
import asyncio
import logging
import time
from functools import partial

from config import settings
from pipeline.runtime import aggregate_compound_confidence, aggregate_compound_verdicts, should_run_subclaims

logger = logging.getLogger(__name__)


async def _stage(job_id, stage, message, progress):
    if not job_id:
        return
    from cache.redis_client import publish_stage, set_job_status

    await set_job_status(job_id, stage)
    await publish_stage(job_id, {
        "type": "stage", "stage": stage, "message": message, "progress": progress, "data": {},
    })


async def _finish(job_id, result):
    if job_id:
        from cache.redis_client import publish_stage, set_job_status

        await set_job_status(job_id, "complete", data=result)
        await publish_stage(job_id, {"type": "complete", "result": result})
    return result


def _score(claim, embedding, evidence):
    from pipeline.aggregator import aggregate
    from pipeline.embedder import rank_evidence
    from pipeline.stance import classify_stance_bulk
    from pipeline.verdict import compute_verdict

    ranked = rank_evidence(embedding, evidence)[:settings.evidence_max_articles * 3]
    classified = classify_stance_bulk(ranked, claim)
    return compute_verdict(aggregate(classified, claim), classified)


async def verify(job_id: str | None, claim: str, claim_type: str) -> dict:
    from cache.redis_client import get_cached_result, cache_result
    from db.database import get_pool
    from db.repository import save_report, upsert_claim
    from pipeline.claim_parser import parse_claim, detect_claim_type
    from pipeline.embedder import embed, embedding_to_list
    from pipeline.persistence import upsert_and_detect_mutation
    from services.llm_service import generate_explanation
    from sources.collector import collect_all_evidence

    start = time.monotonic()

    def elapsed_ms():
        return int((time.monotonic() - start) * 1000)

    stage = partial(_stage, job_id)
    cached = await get_cached_result(claim)
    if cached:
        cached.update(cached=True, processing_ms=elapsed_ms(), claim_type=detect_claim_type(claim, claim_type))
        return await _finish(job_id, cached)

    await stage("parsing", "Analysing claim structure", 10)
    parsed = await asyncio.to_thread(parse_claim, claim, claim_type)
    await stage("searching", "Searching OSINT sources", 25)
    evidence = [] if settings.offline_mode else await collect_all_evidence(claim)
    if not evidence:
        result = {
            "verdict": "UNVERIFIED", "confidence": 0.0,
            "explanation": (
                "Offline mode is enabled and no cached report was found."
                if settings.offline_mode else
                "No sources could be found to verify this claim. This does not mean it is false."
            ),
            "llm_provider": "template", "support_ratio": 0.5,
            "evidence_count": 0, "sources": [], "sub_claims": [],
            "is_compound": parsed.is_compound, "is_mutation": False, "mutation_chain": [],
            "algorithm_trace": {"reason": "no_evidence_found"},
            "processing_ms": elapsed_ms(), "cached": False, "claim_type": parsed.claim_type,
        }
        if not settings.offline_mode:
            try:
                pool = await get_pool()
                claim_id = await upsert_claim(pool, claim, None, parsed.claim_type, parsed.entities, parsed.intent)
                await save_report(pool, claim_id, result)
            except Exception:
                logger.warning("Could not persist empty search", exc_info=True)
        return await _finish(job_id, result)

    await stage("scoring", "Ranking evidence and classifying stance", 55)
    embedding = await asyncio.to_thread(embed, claim)
    verdict, confidence, sources, trace = await asyncio.to_thread(_score, claim, embedding, evidence)

    subclaims = []
    if should_run_subclaims(parsed, verdict, confidence):
        await stage("scoring", "Checking individual claims", 70)
        for text in parsed.sub_claims[:3]:
            items = await collect_all_evidence(text)
            sub_verdict, sub_confidence = "UNVERIFIED", 0.0
            if items:
                sub_embedding = await asyncio.to_thread(embed, text)
                sub_verdict, sub_confidence, _, _ = await asyncio.to_thread(_score, text, sub_embedding, items)
            subclaims.append({"text": text, "verdict": sub_verdict, "confidence": sub_confidence})
        if len(subclaims) == len(parsed.sub_claims):
            verdict = aggregate_compound_verdicts(subclaims)
            confidence = aggregate_compound_confidence(subclaims, confidence)
            trace.update(verdict_reason="compound_verdict", confidence_final=confidence)

    await stage("explaining", "Generating explanation", 88)
    explanation, provider = await generate_explanation(
        claim=claim, verdict=verdict, top_sources=sources, algorithm_trace=trace, sub_claims=subclaims,
    )
    trace["llm_provider_used"] = provider
    result = {
        "verdict": verdict, "confidence": confidence, "explanation": explanation,
        "llm_provider": provider, "support_ratio": trace["support_ratio"],
        "evidence_count": trace["evidence_count"], "sources": sources, "sub_claims": subclaims,
        "is_compound": parsed.is_compound, "is_mutation": False, "mutation_chain": [],
        "algorithm_trace": trace, "processing_ms": elapsed_ms(), "cached": False,
        "claim_type": parsed.claim_type,
    }

    try:
        claim_id, mutation = await upsert_and_detect_mutation(claim, embedding_to_list(embedding), parsed)
        result.update(is_mutation=mutation.is_mutation, mutation_chain=mutation.mutation_chain)
        await save_report(await get_pool(), claim_id, result)
    except Exception:
        logger.warning("Could not persist verification", exc_info=True)

    result["processing_ms"] = elapsed_ms()
    await cache_result(claim, result)
    return await _finish(job_id, result)
