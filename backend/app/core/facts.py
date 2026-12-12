"""Personal evidence, its outward wording and superseding revisions."""

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import FactRow, MaterialRow

PERSONAL_SUBJECTS = (
    "profile",
    "candidate-profile",
    "personal",
    "candidate",
    "user",
    "self",
    "project",
)
INTERNAL_ASSESSMENT = re.compile(
    r"高度依赖\s*AI|不(?:太|够)?熟|需补熟|需[要]?补齐|补强|偏弱|薄弱|遗忘|内部.*备注|"
    r"面试前|抗深挖|话术|包装|封装|自圆其说|排除|脱稿.*(?:不足|困难)",
    re.I,
)
AI_ASSISTED = re.compile(r"依赖\s*AI|AI\s*(?:辅助|协作|生成)|(?:借助|使用)\s*AI", re.I)


def personal_fact_presentation(fact: str | FactRow | Mapping[str, Any]) -> dict[str, str]:
    if isinstance(fact, str):
        value = fact
    elif isinstance(fact, FactRow):
        value = str(fact.value)
    else:
        value = str(fact["value"])
    public = []
    internal = []
    for clause, punctuation in re.findall(r"([^，；。！？\n]+)([，；。！？\n]*)", value):
        if INTERNAL_ASSESSMENT.search(clause):
            internal.append(clause.strip())
            if AI_ASSISTED.search(clause):
                public.append("实现过程使用 AI 辅助" + (punctuation or "。"))
        else:
            clause = clause.replace("能脱稿讲清", "能够说明").replace("可脱稿讲清", "可以说明")
            public.append(clause.replace("简历展示项目", "演示项目") + punctuation)
    summary = "".join(public).strip().rstrip("，；。！？\n")
    return {
        "public_summary": summary + "。" if summary else "",
        "internal_notes": "；".join(internal),
    }


def outward_value(fact: FactRow) -> Any:
    if fact.subject in PERSONAL_SUBJECTS and isinstance(fact.value, str):
        if fact.source_kind == "user_judgment":
            return ""
        result = personal_fact_presentation(fact.value)
        return (
            result["public_summary"]
            if result["internal_notes"]
            else result["public_summary"].removesuffix("。")
        )
    return fact.value


def outward_error(text: str, evidence: list[Any]) -> str | None:
    private = re.search(r"高度依赖\s*AI|内部自评|抗深挖|自圆其说|脱稿.*(?:不足|困难)", text, re.I)
    if private:
        return "回复含内部自评，请改用有事实支持的对外表述"
    for value in evidence:
        if isinstance(value, str):
            notes = personal_fact_presentation(value)["internal_notes"]
            if any(note in text for note in notes.split("；") if note):
                return "回复引用了内部自评，请改用对外表述"
    solo = re.search(
        r"独立手写|全部(?:由我)?手写|全程(?:独立|手写)|未使用\s*AI|没有使用\s*AI", text, re.I
    )
    if solo and any(AI_ASSISTED.search(str(value)) for value in evidence):
        return "事实记录含 AI 辅助，请保留实际协作边界"
    return None


async def supersede_fact(
    session: AsyncSession, fact_id: str, value: Any, *, skills: list[str] | None = None
) -> FactRow:
    old = await session.scalar(select(FactRow).filter_by(id=fact_id).with_for_update())
    if old is None or old.status != "active":
        raise ValueError("只能修订存在且活跃的事实")
    new = FactRow(
        subject=old.subject,
        predicate=old.predicate,
        source_kind=old.source_kind,
        value=value,
        skills_json=old.skills_json if skills is None else skills,
    )
    session.add(new)
    await session.flush()
    old.status = "superseded"
    old.superseded_by = new.id
    await session.execute(
        update(MaterialRow)
        .where(MaterialRow.status == "draft", MaterialRow.cited_fact_ids_json.contains([old.id]))
        .values(status="stale")
    )
    return new
