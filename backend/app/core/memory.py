"""Store text as deterministic vectors and retrieve related memories with pgvector."""

import hashlib
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import EMBEDDING_DIM, MemoryChunkRow, utcnow


def embed_text(text: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """Build a normalized 256-dim character n-gram vector without external model downloads."""
    cleaned = " ".join(text.lower().split())
    vec = [0.0] * dim
    if not cleaned:
        vec[0] = 1.0
        return vec

    compact = cleaned.replace(" ", "")
    grams = [
        compact[i : i + n]
        for n in (1, 2, 3)
        for i in range(len(compact) - n + 1)
    ]
    grams.extend(tok for tok in cleaned.split(" ") if len(tok) >= 2)
    for gram in grams:
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * (1.35 if len(gram) >= 2 else 1.0)

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


async def upsert_memory_chunk(
    session: AsyncSession, *, scope: str, entity_id: str, title: str, content: str
) -> MemoryChunkRow:
    """Insert or update a memory chunk with its 256-dim pgvector embedding."""
    row = await session.scalar(select(MemoryChunkRow).filter_by(
        scope=scope, entity_id=entity_id, title=title
    ).limit(1))
    if row is None:
        row = MemoryChunkRow(scope=scope, entity_id=entity_id, title=title)
        session.add(row)
    row.content, row.embedding = content, embed_text(f"{title}\n{content}")
    row.created_at = utcnow()
    await session.flush()
    return row


async def search_memory(
    session: AsyncSession,
    query: str,
    *,
    scope: str | None = None,
    entity_id: str | None = None,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Query memory_chunks using PostgreSQL pgvector <=> cosine distance operator."""
    dist = MemoryChunkRow.embedding.cosine_distance(embed_text(query)).label("distance")
    stmt = select(MemoryChunkRow, dist)
    if scope is not None:
        stmt = stmt.where(MemoryChunkRow.scope == scope)
    if entity_id is not None:
        stmt = stmt.where(MemoryChunkRow.entity_id == entity_id)
    rows = await session.execute(stmt.order_by(dist).limit(limit))
    return [
        {"id": row.id, "scope": row.scope, "entity_id": row.entity_id, "title": row.title,
         "content": row.content, "distance": round(float(distance), 4)}
        for row, distance in rows
    ]
