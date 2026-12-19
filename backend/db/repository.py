"""
backend/db/repository.py
--------------------------
CRUD helpers for every table.
All functions accept an asyncpg.Pool or Connection.
"""
import hashlib
import json
import logging
from typing import List, Optional

import asyncpg

from credibility import get_credibility_tier
from pipeline.diversity import extract_domain

logger = logging.getLogger(__name__)


def _md5(text: str) -> str:
    return hashlib.md5(text.strip().lower().encode()).hexdigest()


# ── Claims ────────────────────────────────────────────────────────────────────

async def upsert_claim(
    pool: asyncpg.Pool,
    text: str,
    embedding: Optional[list],  # No embedding on empty searches
    claim_type: str = "general",
    entities: list = None,
    intent: str = "unknown",
) -> str:
    """Insert or get existing claim. Returns claim UUID as string."""
    text_hash = _md5(text)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO claims (text, text_hash, embedding, claim_type, entities, intent)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (text_hash) DO UPDATE
                SET embedding = COALESCE(claims.embedding, EXCLUDED.embedding)
            RETURNING id
            """,
            text,
            text_hash,
            embedding,
            claim_type,
            json.dumps(entities or []),
            intent,
        )
        return str(row["id"])


async def find_similar_claims(
    pool: asyncpg.Pool,
    embedding: list,
    threshold: float = 0.75,
    limit: int = 5,
) -> List[dict]:
    """Find claims similar to the given embedding using cosine similarity."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, text, claim_type,
                   1 - (embedding <=> $1::vector) AS similarity
            FROM claims
            WHERE embedding IS NOT NULL
              AND 1 - (embedding <=> $1::vector) >= $2
            ORDER BY embedding <=> $1::vector
            LIMIT $3
            """,
            embedding,
            threshold,
            limit,
        )
        return [dict(r) for r in rows]


# ── Reports ───────────────────────────────────────────────────────────────────

async def save_report(pool: asyncpg.Pool, claim_id: str, result: dict) -> str:
    """
    Persist a VerdictResult dict as a report.
    Returns the new report UUID.
    """
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            INSERT INTO reports (
                claim_id, verdict, confidence, explanation, llm_provider,
                support_ratio, evidence_count, sources, sub_claims,
                algorithm_trace, processing_ms, cached, is_compound, is_mutation
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
            RETURNING id
            """,
            claim_id,
            result.get("verdict", "UNVERIFIED"),
            float(result.get("confidence", 0.0)),
            result.get("explanation", ""),
            result.get("llm_provider", "template"),
            float(result.get("support_ratio", 0.5)),
            int(result.get("evidence_count", 0)),
            json.dumps(result.get("sources", [])),
            json.dumps(result.get("sub_claims", [])),
            json.dumps(result.get("algorithm_trace", {})),
            int(result.get("processing_ms", 0)),
            bool(result.get("cached", False)),
            bool(result.get("is_compound", False)),
            bool(result.get("is_mutation", False)),
        )
        report_id = str(row["id"])

        for source in result.get("sources", []):
            score = source.get("credibility_score", source.get("credibility", 0.4))
            if isinstance(score, str):
                score = {"HIGH": 0.9, "MEDIUM": 0.65, "LOW": 0.35}.get(score, 0.4)
            await conn.execute(
                """
                INSERT INTO sources (
                    report_id, domain, source_name, url, credibility, stance,
                    tier, stance_confidence, semantic_similarity
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                """,
                report_id,
                source.get("domain") or extract_domain(source.get("url", "")),
                source.get("name") or source.get("source", ""),
                source.get("url", ""),
                score,
                source.get("stance", "NEUTRAL"),
                get_credibility_tier(score),
                source.get("stance_confidence", 0.5),
                source.get("semantic_similarity", 0.5),
            )

    return report_id


async def get_recent_reports(pool: asyncpg.Pool, limit: int = 30) -> List[dict]:
    """Return the most recent N verification reports."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT r.id, r.verdict, r.confidence, r.created_at,
                   c.text as claim_text
            FROM reports r
            LEFT JOIN claims c ON c.id = r.claim_id
            ORDER BY r.created_at DESC
            LIMIT $1
            """,
            limit,
        )
        return [dict(r) for r in rows]


async def get_verdict_distribution(pool: asyncpg.Pool) -> dict:
    """Return count per verdict label for dashboard metrics."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT verdict, COUNT(*) as count FROM reports GROUP BY verdict"
        )
        return {r["verdict"]: int(r["count"]) for r in rows}


# ── Mutation chains ───────────────────────────────────────────────────────────

async def save_mutation(
    pool: asyncpg.Pool,
    original_id: str,
    mutated_id: str,
    similarity: float,
):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO mutation_chains (original_claim_id, mutated_claim_id, similarity)
            VALUES ($1, $2, $3)
            ON CONFLICT DO NOTHING
            """,
            original_id,
            mutated_id,
            similarity,
        )


async def get_recent_chains(pool: asyncpg.Pool) -> List[dict]:
    """Group recent variant pairs with each claim's most recent verdict."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.id AS original_id, c.text AS original, c.created_at AS first_seen,
                   r.verdict, r.confidence, v.text, m.similarity, m.detected_at AS date,
                   vr.verdict AS variant_verdict
            FROM mutation_chains m
            JOIN claims c ON c.id = m.original_claim_id
            JOIN claims v ON v.id = m.mutated_claim_id
            LEFT JOIN LATERAL (
                SELECT verdict, confidence FROM reports WHERE claim_id = c.id
                ORDER BY created_at DESC LIMIT 1
            ) r ON true
            LEFT JOIN LATERAL (
                SELECT verdict FROM reports WHERE claim_id = v.id
                ORDER BY created_at DESC LIMIT 1
            ) vr ON true
            ORDER BY m.detected_at DESC LIMIT 100
            """
        )
    groups = {}
    for row in rows:
        group = groups.setdefault(row["original_id"], {
            "original": row["original"], "first_seen": row["first_seen"],
            "verdict": row["verdict"] or "UNVERIFIED", "confidence": row["confidence"],
            "variants": [],
        })
        group["variants"].append({
            "text": row["text"], "date": row["date"], "similarity": row["similarity"],
            "verdict": row["variant_verdict"] or "UNVERIFIED",
        })
    return list(groups.values())


async def get_mutation_chain(pool: asyncpg.Pool, claim_id: str) -> List[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT mc.similarity, mc.detected_at,
                   c.text as original_text, cm.text as mutated_text
            FROM mutation_chains mc
            JOIN claims c  ON c.id  = mc.original_claim_id
            JOIN claims cm ON cm.id = mc.mutated_claim_id
            WHERE mc.original_claim_id = $1 OR mc.mutated_claim_id = $1
            ORDER BY mc.detected_at DESC
            LIMIT 10
            """,
            claim_id,
        )
        return [dict(r) for r in rows]


# ── NLI Telemetry ─────────────────────────────────────────────────────────────

async def log_nli(
    pool: asyncpg.Pool,
    claim_id: Optional[str],
    snippet: str,
    stance: str,
    score: float,
    model: str = "bart-large-mnli",
):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO telemetry_nli (claim_id, snippet, stance, score, model)
            VALUES ($1, $2, $3, $4, $5)
            """,
            claim_id,
            snippet[:500],
            stance,
            score,
            model,
        )


# ── Dynamic credibility ───────────────────────────────────────────────────────

async def get_dynamic_credibility(pool: asyncpg.Pool, domain: str) -> Optional[float]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT score FROM source_credibility_dynamic WHERE domain = $1",
            domain,
        )
        return float(row["score"]) if row else None
