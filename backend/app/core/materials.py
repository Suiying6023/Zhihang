"""Validate cited evidence and protect sent material versions."""

from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bus import lock_key
from app.core.facts import outward_error
from app.db import FactRow, MaterialRow


async def save_material(
    session: AsyncSession,
    opportunity_id: str,
    kind: Literal["resume", "greeting"],
    version: int,
    content: str,
    status: Literal["draft", "sent"] = "draft",
    cited_fact_ids: list[str] | None = None,
) -> str:
    await lock_key(session, f"material:{opportunity_id}:{kind}:{version}")
    row = await session.scalar(
        select(MaterialRow).filter_by(opportunity_id=opportunity_id, kind=kind, version=version)
    )
    if row and row.status == "sent":
        raise ValueError("该版本已发送，请新建版本")
    if cited_fact_ids is None:
        cited_fact_ids = row.cited_fact_ids_json if row else []
    ids = list(dict.fromkeys(cited_fact_ids))
    evidence = []
    if ids:
        stmt = select(FactRow).where(FactRow.id.in_(ids), FactRow.status == "active")
        facts = list(await session.scalars(stmt.order_by(FactRow.id).with_for_update(read=True)))
        active = {fact.id for fact in facts}
        evidence = [fact.value for fact in facts]
        missing = [fact_id for fact_id in ids if fact_id not in active]
        if missing:
            raise ValueError("引用的事实不存在或已被替代：" + "、".join(missing))
    issue = outward_error(content, evidence)
    if issue:
        raise ValueError(issue)
    fields = {"content": content, "status": status, "cited_fact_ids_json": ids}
    if row is not None:
        await session.execute(update(MaterialRow).filter_by(id=row.id).values(**fields))
        return row.id
    row = MaterialRow(opportunity_id=opportunity_id, kind=kind, version=version, **fields)
    session.add(row)
    await session.flush()
    return row.id
