"""Store text as deterministic vectors and retrieve related memories with pgvector."""

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterator
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.core.facts import PERSONAL_SUBJECTS, outward_value
from app.db import (
    EMBEDDING_DIM,
    DocumentRow,
    FactRow,
    MemoryChunkRow,
    OpportunityRow,
    SegmentRow,
    utcnow,
)


class Embedder(Protocol):
    def __call__(self, text: str, /) -> list[float]: ...


def embed_text(text: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """Build a normalized 256-dim character n-gram vector without external model downloads."""
    cleaned = " ".join(text.lower().split())
    vec = [0.0] * dim
    if not cleaned:
        vec[0] = 1.0
        return vec

    compact = cleaned.replace(" ", "")
    grams = [compact[i : i + n] for n in (1, 2, 3) for i in range(len(compact) - n + 1)]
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
    session: AsyncSession,
    *,
    scope: str,
    entity_id: str,
    title: str,
    content: str,
    embedder: Embedder = embed_text,
) -> MemoryChunkRow:
    """Insert or update a memory chunk with its 256-dim pgvector embedding."""
    row = await session.scalar(
        select(MemoryChunkRow).filter_by(scope=scope, entity_id=entity_id, title=title).limit(1)
    )
    if row is None:
        row = MemoryChunkRow(scope=scope, entity_id=entity_id, title=title)
        session.add(row)
    row.content = content
    row.embedding = embedder(f"{title}\n{content}")
    row.created_at = utcnow()
    await session.flush()
    return row


def paragraph_ranges(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    paragraphs = list(re.finditer(r"(?m)^[^\n]*\S[^\n]*$", text[start:end]))
    if not paragraphs:
        if start < end:
            yield start, end
        return
    starts = [start, *(start + match.start() for match in paragraphs[1:])]
    for left, right in zip(starts, [*starts[1:], end], strict=True):
        while left < right:
            stop = min(left + 1000, right)
            if stop < right:
                boundary = max(text.rfind(mark, left, stop) for mark in ("。", "；", ". ", " "))
                if boundary > left:
                    stop = boundary + 1
            yield left, stop
            left = stop


async def store_document(
    session: AsyncSession, data: d.DocumentIn, embedder: Embedder = embed_text
) -> d.DocumentOut:
    company = data.company
    if data.opportunity_id:
        opp = await session.get(OpportunityRow, data.opportunity_id)
        if opp is None:
            raise LookupError("找不到关联岗位")
        company = company or opp.company
    doc = DocumentRow(
        kind=data.kind,
        title=data.title,
        source_ref=data.source_ref,
        raw_path=data.raw_path,
        company=company,
        opportunity_id=data.opportunity_id,
    )
    session.add(doc)
    await session.flush()
    bounds = []
    cursor = 0
    for span in data.audio_spans:
        bounds.append((cursor, span.char_start, None, None))
        bounds.append((span.char_start, span.char_end, span.audio_start_ms, span.audio_end_ms))
        cursor = span.char_end
    bounds.append((cursor, len(data.content), None, None))
    seq = 0
    for start, end, audio_start, audio_end in bounds:
        for left, right in paragraph_ranges(data.content, start, end):
            body = data.content[left:right]
            session.add(
                SegmentRow(
                    document_id=doc.id,
                    seq=seq,
                    content=body,
                    char_start=left,
                    char_end=right,
                    audio_start_ms=audio_start,
                    audio_end_ms=audio_end,
                    tags_json=data.tags,
                    embedding=embedder(body),
                )
            )
            seq += 1
    return d.DocumentOut(document_id=doc.id, segment_count=seq)


RRF_K = 60


def fact_view(row: FactRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "subject": row.subject,
        "predicate": row.predicate,
        "value": outward_value(row),
        "source_kind": row.source_kind,
    }


def segment_view(doc: DocumentRow, seg: SegmentRow) -> dict[str, Any]:
    return {
        "id": seg.id,
        "document_id": doc.id,
        "kind": doc.kind,
        "title": doc.title,
        "content": seg.content,
        "source_ref": doc.source_ref,
        "seq": seg.seq,
        "char_start": seg.char_start,
        "char_end": seg.char_end,
        "audio_start_ms": seg.audio_start_ms,
        "audio_end_ms": seg.audio_end_ms,
        "tags": seg.tags_json,
    }


def public_facts():
    return select(FactRow).where(
        FactRow.status == "active",
        or_(
            FactRow.source_kind != d.FactSourceKind.USER_JUDGMENT,
            FactRow.subject.not_in(PERSONAL_SUBJECTS),
        )
    )


def segments():
    return select(DocumentRow, SegmentRow).join_from(DocumentRow, SegmentRow)


async def job_knowledge(session: AsyncSession, opp: OpportunityRow) -> dict[str, Any]:
    facts = await session.scalars(
        public_facts()
        .where(FactRow.subject.in_((*PERSONAL_SUBJECTS, opp.id, opp.company)))
        .order_by(FactRow.created_at.desc())
    )
    sources = (
        segments()
        .where(or_(DocumentRow.opportunity_id == opp.id, DocumentRow.company == opp.company))
        .order_by(
            (DocumentRow.opportunity_id == opp.id).desc().nulls_last(),
            DocumentRow.created_at.desc(),
            SegmentRow.seq,
        )
    )
    related = []
    per_kind: Counter[str] = Counter()
    for doc, seg in await session.execute(sources):
        if per_kind[doc.kind] < 3 and seg.content.strip():
            related.append(segment_view(doc, seg))
            per_kind[doc.kind] += 1
    views = [fact_view(row) for row in facts]
    return {"facts": [view for view in views if view["value"] != ""], "segments": related}


def terms(text: str) -> list[str]:
    tokens = []
    for word in re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.casefold()):
        if word.isascii():
            tokens.append(word)
        else:
            tokens.extend(word)
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


def lexical_scores(query: str, texts: list[str]) -> list[float]:
    counts = [Counter(terms(text)) for text in texts]
    lengths = [words.total() for words in counts]
    mean_length = sum(lengths) / len(counts) or 1
    scores = [0.0] * len(counts)
    for term in set(terms(query)):
        frequency = sum(term in words for words in counts)
        idf = math.log1p((len(counts) - frequency + 0.5) / (frequency + 0.5))
        for i, words in enumerate(counts):
            tf = words[term]
            if tf:
                norm = 1.2 * (0.25 + 0.75 * lengths[i] / mean_length)
                scores[i] += idf * tf * 2.2 / (tf + norm)
    return scores


async def search_knowledge(
    session: AsyncSession, query: str, *, limit: int = 6, embedder: Embedder = embed_text
) -> list[dict[str, Any]]:
    query_vector = embedder(query)
    rows: list[dict[str, Any]] = []
    distances: list[float] = []
    chunks = select(MemoryChunkRow, MemoryChunkRow.embedding.cosine_distance(query_vector))
    # Facts have their own source and visibility; old search copies omit that distinction.
    for chunk, distance in await session.execute(chunks.where(MemoryChunkRow.scope != "fact")):
        rows.append(
            {"id": chunk.id, "kind": "memory", "title": chunk.title, "content": chunk.content}
        )
        distances.append(float(distance))
    stmt = segments().add_columns(SegmentRow.embedding.cosine_distance(query_vector))
    for doc, seg, distance in await session.execute(stmt):
        if seg.content.strip():
            rows.append(segment_view(doc, seg))
            distances.append(float(distance))
    query_norm = math.hypot(*query_vector)
    for fact in await session.scalars(public_facts()):
        value = outward_value(fact)
        if value == "":
            continue
        content = f"{fact.predicate} {value}"
        vector = embedder(content)
        length = math.hypot(*vector) * query_norm
        similarity = (
            sum(a * b for a, b in zip(query_vector, vector, strict=True)) / length if length else 0
        )
        rows.append(
            {**fact_view(fact), "kind": "fact", "title": fact.predicate, "content": content}
        )
        distances.append(1 - similarity)
    if not rows:
        return []
    texts = [f"{r['title']} {r['content']} {' '.join(r.get('tags', []))}" for r in rows]
    bm25 = lexical_scores(query, texts)
    lexical = sorted(
        (i for i in range(len(rows)) if bm25[i] > 0), key=bm25.__getitem__, reverse=True
    )
    vector_rank = sorted(range(len(rows)), key=distances.__getitem__)
    scores = [0.0] * len(rows)
    for ranking in (lexical, vector_rank):
        for rank, i in enumerate(ranking, 1):
            scores[i] += 1 / (RRF_K + rank)
    ranked = sorted(range(len(rows)), key=lambda i: (-scores[i], rows[i]["id"]))
    return [rows[i] for i in ranked[:limit]]
