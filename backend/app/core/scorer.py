"""Admission, evidence-based scoring and ranked opportunity pools."""

import re
import unicodedata
from collections import defaultdict
from datetime import date, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.core.decision import DATA, QUESTIONS, version_for_text
from app.core.facts import PERSONAL_SUBJECTS
from app.db import (
    ContactRow,
    FactRow,
    GapCardRow,
    OpportunityRow,
    OrganizationRow,
    load_screening_rules,
    utcnow,
)

LOCAL_TZ = timezone(timedelta(hours=8))

_PREFIX_WORDS = (
    "北京",
    "上海",
    "天津",
    "重庆",
    "深圳",
    "杭州",
    "广州",
    "南京",
    "苏州",
    "武汉",
    "成都",
    "西安",
    "厦门",
    "青岛",
    "大连",
    "宁波",
    "合肥",
    "长沙",
    "郑州",
    "济南",
    "福州",
    "昆明",
    "南昌",
    "贵阳",
    "太原",
    "沈阳",
    "长春",
    "哈尔滨",
    "兰州",
    "银川",
    "西宁",
    "南宁",
    "海口",
    "石家庄",
    "乌鲁木齐",
    "呼和浩特",
    "浙江",
    "江苏",
    "广东",
    "山东",
    "河南",
    "河北",
    "湖南",
    "湖北",
    "安徽",
    "福建",
    "江西",
    "四川",
    "辽宁",
    "吉林",
    "陕西",
    "山西",
    "云南",
    "贵州",
    "广西",
    "海南",
    "甘肃",
    "青海",
    "宁夏",
    "新疆",
    "西藏",
    "内蒙古",
    "黑龙江",
    "香港",
    "澳门",
    "台湾",
)

_OD_RE = re.compile(r"(?<![A-Za-z])OD(?![A-Za-z])", re.I)
_NOT_OD_RE = re.compile(r"非\s*OD", re.I)

# Technical skill extractors for matching JD against user facts and gap detection
SKILL_PATTERNS: dict[str, re.Pattern[str]] = {
    "Python": re.compile(r"python", re.I),
    "Agent": re.compile(r"agent|智能体", re.I),
    "RAG": re.compile(r"rag|检索增强", re.I),
    "LangGraph": re.compile(r"langgraph", re.I),
    "LangChain": re.compile(r"langchain", re.I),
    "FastAPI": re.compile(r"fastapi", re.I),
    "SQL": re.compile(r"\bsql\b|sqlite|mysql|postgres", re.I),
    "HTTP/API": re.compile(r"http|restful|\bapi\b", re.I),
    "MCP": re.compile(r"\bmcp\b", re.I),
    "OCR": re.compile(r"\bocr\b|文档解析|多模态", re.I),
    "Docker": re.compile(r"docker|容器", re.I),
    "Redis": re.compile(r"redis", re.I),
    "Rerank": re.compile(r"rerank|重排", re.I),
    "工单路由": re.compile(r"工单路由|意图路由|客服路由|售后工单", re.I),
    "VectorDB": re.compile(r"milvus|chroma|pgvector|faiss|qdrant|向量数据库|向量库", re.I),
    "C++/CUDA": re.compile(r"c\+\+|\bcuda\b|算子优化|tensorrt", re.I),
    "模型训练/微调": re.compile(r"预训练|分布式训练|deepspeed|megatron|rlhf", re.I),
    "SSE/WebSocket": re.compile(r"\bsse\b|websocket|流式输出", re.I),
    "Java/Spring": re.compile(r"\bjava\b(?!script)|spring\s*boot", re.I),
}

# Distinct functional roles used to detect messy "jack-of-all-trades" JDs
_MULTI_ROLE_GROUPS: dict[str, tuple[str, ...]] = {
    "前端": ("前端", "vue", "react"),
    "后端": ("后端", "服务端"),
    "算法": ("算法", "模型训练"),
    "运维": ("运维", "k8s", "部署上线"),
    "测试": ("测试工程师", "自动化测试", "测试用例"),
    "产品": ("产品经理", "原型设计"),
    "运营": ("新媒体运营", "内容生产", "短视频"),
    "销售/直播": ("销售", "直播话术", "带货"),
    "客服": ("客服", "售后"),
    "财务/行政": ("财务报销", "行政流程"),
}


COASTAL_CITIES = frozenset((DATA / "coastal_cities.txt").read_text("utf-8").split())


def prefers_coastal_city(city: str | None) -> bool:
    return (city or "").strip().removesuffix("市") in COASTAL_CITIES


def load_staffing_terms() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Load strong and short company blocklist terms from staffing_companies.txt."""
    lines = (DATA / "staffing_companies.txt").read_text(encoding="utf-8").splitlines()
    strong: list[str] = []
    short: list[str] = []
    for raw in lines:
        term = raw.strip()
        if not term or term.startswith("#"):
            continue
        cjk = sum(1 for ch in term if "\u4e00" <= ch <= "\u9fff")
        is_strong = term.startswith("=") or cjk >= 4 or (cjk == 0 and len(term) >= 6)
        (strong if is_strong else short).append(term)
    return tuple(strong), tuple(short)


_CACHED_TERMS = load_staffing_terms()


def _norm(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _is_ascii_word(value: str) -> bool:
    return bool(value) and value.isascii() and value.isalpha()


def _has_ascii_word(text: str, word: str) -> bool:
    return bool(re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text))


def match_blocked_company(
    name: str, terms: tuple[tuple[str, ...], tuple[str, ...]] | None = None
) -> str:
    """Return the matching staffing or exclusion term."""
    lowered = _norm(name or "")
    if not lowered:
        return ""
    strong, short = terms or _CACHED_TERMS
    for term in strong:
        if term.startswith("="):
            exact = term[1:]
            if _norm(exact) == lowered:
                return exact
            continue
        norm_term = _norm(term)
        if not norm_term:
            continue
        if _is_ascii_word(norm_term):
            if _has_ascii_word(lowered, norm_term):
                return term
        elif norm_term in lowered:
            return term
    name_forms = (lowered, *(lowered[len(p) :] for p in _PREFIX_WORDS if lowered.startswith(p)))
    for term in short:
        norm_term = _norm(term)
        if not norm_term:
            continue
        if _is_ascii_word(norm_term):
            if _has_ascii_word(lowered, norm_term):
                return term
        elif any(form.startswith(norm_term) for form in name_forms):
            return term
    return ""


def is_huawei_od_title(title: str) -> bool:
    """Detect Huawei OD wording while preserving phrases like 'AI Coding' and '非OD'."""
    return bool(_OD_RE.search(_NOT_OD_RE.sub("", title)))


def parse_capital_wan(raw: str) -> float | None:
    if re.search(r"美元|美金|港元|港币|欧元|日元|英镑|新台币|USD|HKD", raw, re.I):
        return None
    match = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(亿|万|元)", raw)
    if not match:
        return None
    amount = float(match[1].replace(",", ""))
    return amount * {"亿": 10000, "万": 1, "元": 0.0001}[match[2]]


def extract_jd_skills(title: str, description: str) -> list[str]:
    """Extract canonical skill tags mentioned in JD title + body."""
    combined = f"{title}\n{description}"
    return [skill for skill, rx in SKILL_PATTERNS.items() if rx.search(combined)]


def choice(labels: dict[str, Any], key: str) -> str:
    answer = labels.get(key, {})
    return answer.get("choice", "unstated") if isinstance(answer, dict) else str(answer)


def observed_days(job: d.JobFields, today: date) -> int | None:
    if job.recruiter_active_days is None or not job.activity_observed_at:
        return job.recruiter_active_days
    age = (today - job.activity_observed_at.astimezone(LOCAL_TZ).date()).days
    return job.recruiter_active_days + age if age >= 0 else None


def structured_filters(
    job: d.JobFields, block_reason: str = "", rules: d.ScreeningRules | None = None
) -> list[str]:
    rules = rules or d.ScreeningRules()
    reasons = []
    blocked = block_reason or match_blocked_company(job.company)
    if rules.exclude_blocked_companies and (blocked or job.is_blocked):
        reasons.append(f"公司屏蔽名录：{blocked or job.block_reason or job.company}")
    if rules.exclude_huawei_od and is_huawei_od_title(job.title):
        reasons.append("华为 OD 外包岗位")
    if job.stage not in ("screening", "queued"):
        reasons.append(f"已进入跟进阶段：{job.stage}")
    if rules.require_open_job and (job.job_status != "open" or job.job_invalid):
        reasons.append("缺少有效在招观察")
    days = observed_days(job, utcnow().astimezone(LOCAL_TZ).date())
    if rules.check_active_days and (days is None or days > rules.max_active_days):
        reasons.append("没有最近 7 天的招聘方活跃记录")
    if rules.min_salary_k > 0 and (
        job.salary_min_k is None or job.salary_min_k < rules.min_salary_k
    ):
        reasons.append(f"月薪下限未确认达到 {rules.min_salary_k:g}K")
    if rules.exclude_intern_daily:
        if job.daily_rate or re.search(r"日薪|元[/／]天|元[/／]日", job.salary_text):
            reasons.append("按日计薪")
        if "实习" in job.title or "天/周" in job.experience_text or job.job_type in (4, 5, 6):
            reasons.append("实习岗位")
    if rules.require_complete_body and job.body_completeness != "complete":
        reasons.append("岗位正文完整性待核")
    return reasons


RED_LINES = {
    "employment": ({"parttime"}, "兼职或项目合作"),
    "labor_relation": ({"outsourced", "dispatched"}, "外包或劳务派遣"),
    "onsite_requirement": ({"required"}, "长期驻场"),
    "schedule": ({"single_rest", "alternating"}, "单休或大小周"),
    "overtime": ({"heavy"}, "重度加班"),
    "fresh_grad": ({"reject"}, "明确拒绝应届生"),
    "grad_year": ({"2025", "2027", "other_year"}, "毕业届别不匹配"),
    "education": ({"master", "phd"}, "要求硕士或博士"),
    "school": ({"tier_one_required"}, "名校硬门槛"),
}


def evaluate_stage_a(
    job: d.JobFields,
    labels: dict[str, Any],
    block_reason: str = "",
    rules: d.ScreeningRules | None = None,
) -> list[str]:
    rules = rules or d.ScreeningRules()
    reasons = structured_filters(job, block_reason, rules)
    if rules.require_p9_labels and not QUESTIONS.keys() <= labels.keys():
        reasons.append("当前版本缺少完整 P9 标注")
    enabled = {
        "employment": rules.exclude_parttime,
        "labor_relation": rules.exclude_outsourced,
        "onsite_requirement": rules.exclude_onsite,
        "schedule": rules.exclude_non_double_rest,
        "overtime": rules.exclude_heavy_overtime,
        "fresh_grad": rules.exclude_reject_fresh_grad,
        "grad_year": rules.exclude_grad_year_mismatch,
        "education": rules.exclude_master_phd,
        "school": rules.exclude_tier_one_school,
    }
    for key, (blocked, reason) in RED_LINES.items():
        if enabled[key] and choice(labels, key) in blocked:
            reasons.append(reason)
    return reasons


def evaluate_stage_b(
    job: d.JobFields,
    labels: dict[str, Any],
    skills: set[str],
    today: date,
    rules: d.ScreeningRules | None = None,
) -> tuple[float, dict[str, Any], list[str], list[str]]:
    rules = rules or d.ScreeningRules()
    fresh = choice(labels, "fresh_grad")
    seniority = labels.get("seniority", {})
    score = seniority.get("score") if isinstance(seniority, dict) else seniority
    junior = isinstance(score, (int, float)) and not isinstance(score, bool) and score <= 1
    if fresh == "accept" or choice(labels, "grad_year") == "2026":
        experience = 35
    elif job.experience_text in ("在校/应届", "应届生", "经验不限", "1年以内"):
        experience = 30
    elif fresh == "unstated" and (job.experience_text == "1-3年" or junior):
        experience = 15
    else:
        experience = 0

    role = choice(labels, "role")
    primary = choice(labels, "primary")
    direction = {"backend": 14, "algorithm": 8, "data": 8, "ai_app": 8}.get(role, 0)
    if role == "ai_app" and primary == "development":
        direction = 18
    required = extract_jd_skills(job.title, job.jd_summary)
    known = {s.casefold() for s in skills}
    matched = [s for s in required if s.casefold() in known]
    missing = [s for s in required if s not in matched]
    overlap = round(12 * len(matched) / len(required), 1) if required else (6 if direction else 0)
    days = job.recruiter_active_days
    activity = 0
    if days is not None:
        if days == 0:
            activity = 20
        elif days <= 3:
            activity = 12
        elif days <= 7:
            activity = 5
    schedule = choice(labels, "schedule")
    overtime = choice(labels, "overtime")
    certainty = 8 if schedule == "two_days_off" or overtime in ("minimal", "anti_heavy") else 0
    minimum = job.salary_min_k or 0
    certainty += 7 if minimum >= 10 else 3 if minimum >= 7 else 0

    risks = []
    penalty = 0
    young = (
        0 <= (today - job.founded_date).days <= 730
        if job.founded_date
        else job.founded_year is not None and 0 <= today.year - job.founded_year < 2
    )
    if (rules.penalize_micro_startup and young and job.registered_capital_wan is not None
            and job.registered_capital_wan < 100):
        penalty += 15
        risks.append("小微初创：成立不满两年，注册资本低于 100 万元")
    text = f"{job.title}\n{job.jd_summary}".casefold()
    groups = sum(any(word in text for word in words) for words in _MULTI_ROLE_GROUPS.values())
    mismatch = labels.get("mismatch", {}).get("noul", 0)
    signals = sum(
        (
            role == "unclear" or primary == "unclear",
            choice(labels, "stage") == "unstated",
            mismatch >= 0.7,
            rules.penalize_multi_role and groups >= 4,
        )
    )
    if signals:
        penalty += 15 if signals >= 2 else 10
        risks.append("职责混乱或身兼多职")
    non_tech = experience + activity + certainty
    parts = {
        "fresh_exp": experience,
        "tech_overlap": direction + overlap,
        "hr_active": activity,
        "certainty": certainty,
        "risk_penalty": -penalty,
        "non_tech_score": non_tech,
        "jd_skills": required,
        "matched_skills": matched,
        "gap_eligible": bool(missing) and not risks and non_tech >= 55,
    }
    return round(non_tech + direction + overlap - penalty, 1), parts, risks, missing


async def personal_skills(session: AsyncSession) -> set[str]:
    rows = await session.scalars(
        select(FactRow.skills_json).where(
            FactRow.subject.in_(PERSONAL_SUBJECTS),
            FactRow.status == "active",
            FactRow.source_kind.in_(("self_stated", "verified_evidence")),
        )
    )
    return {skill for skills in rows for skill in skills}


async def organization(session: AsyncSession, job: d.JobFields) -> OrganizationRow:
    await session.execute(
        insert(OrganizationRow)
        .values(name=job.company)
        .on_conflict_do_nothing(index_elements=[OrganizationRow.name])
    )
    org = (
        await session.scalars(select(OrganizationRow).filter_by(name=job.company).with_for_update())
    ).one()
    for key in (
        "founded_date",
        "registered_capital_wan",
        "company_size",
        "relation_type",
        "parent_org_id",
    ):
        if key in job.model_fields_set and getattr(job, key) not in (None, ""):
            setattr(org, key, getattr(job, key))
    org.aliases_json = list(dict.fromkeys([*org.aliases_json, *job.aliases]))
    if job.is_blocked:
        org.is_blocked = True
        org.block_reason = job.block_reason or "已屏蔽"
    for name in [job.company, *org.aliases_json]:
        blocked = match_blocked_company(name)
        if blocked:
            org.is_blocked = True
            org.block_reason = f"命中屏蔽名录：{blocked}"
            break
    return org


async def score_job(
    session: AsyncSession,
    opp: OpportunityRow,
    job: d.JobFields,
    labels: dict[str, Any],
    skills: set[str],
    rules: d.ScreeningRules | None = None,
) -> None:
    rules = rules or await load_screening_rules(session)
    org = await organization(session, job)
    opp.organization_id = org.id
    if job.channel_user_id:
        fields = dict(
            organization_id=org.id,
            channel_user_id=job.channel_user_id,
            name=job.recruiter_name,
            title=job.recruiter_title,
        )
        stmt = insert(ContactRow).values(**fields)
        opp.contact_id = await session.scalar(
            stmt.on_conflict_do_update(
                index_elements=[ContactRow.channel_user_id],
                set_={k: v for k, v in fields.items() if k != "channel_user_id" and v},
            ).returning(ContactRow.id)
        )
    elif job.recruiter_name:
        contact = await session.scalar(
            select(ContactRow)
            .filter_by(
                organization_id=org.id,
                name=job.recruiter_name,
                title=job.recruiter_title,
                channel_user_id=None,
            )
            .limit(1)
        )
        if contact is None:
            contact = ContactRow(
                organization_id=org.id, name=job.recruiter_name, title=job.recruiter_title
            )
            session.add(contact)
            await session.flush()
        opp.contact_id = contact.id
    apply_score(opp, org, job, labels, skills, rules)


def apply_score(
    opp: OpportunityRow,
    org: OrganizationRow,
    job: d.JobFields,
    labels: dict[str, Any],
    skills: set[str],
    rules: d.ScreeningRules | None = None,
) -> None:
    rules = rules or d.ScreeningRules()
    today = utcnow().astimezone(LOCAL_TZ).date()
    source = job.model_dump(
        mode="json",
        include={
            "job_status",
            "daily_rate",
            "job_type",
            "job_invalid",
            "body_completeness",
            "activity_observed_at",
            "recruiter_active_days",
            "founded_year",
        },
    )
    days = observed_days(job, today)
    job = job.model_copy(
        update={
            "founded_date": org.founded_date,
            "registered_capital_wan": org.registered_capital_wan,
            "recruiter_active_days": days,
            "activity_observed_at": None,
        }
    )
    for key in (
        "body_version_id",
        "salary_min_k",
        "salary_max_k",
        "experience_text",
        "recruiter_active_days",
    ):
        setattr(opp, key, getattr(job, key))
    reasons = evaluate_stage_a(
        job, labels, (org.block_reason or org.name) if org.is_blocked else "", rules
    )
    opp.p9_labels_json = labels
    opp.stage_a_passed = not reasons
    opp.stage_a_reasons_json = reasons
    if reasons:
        score, parts, risks, missing = 0, {}, [], []
    else:
        score, parts, risks, missing = evaluate_stage_b(job, labels, skills, today, rules)
    opp.rank_score = score
    opp.score_breakdown_json = {**parts, "source": source}
    opp.risk_flags_json = risks
    opp.gap_tags_json = missing
    notes = [
        line for line in (opp.dossier_notes or "").splitlines() if not line.startswith("岗位筛排：")
    ]
    summary = (
        "、".join(reasons) if reasons else f"{score:g} 分；待补证据：{'、'.join(missing) or '无'}"
    )
    opp.dossier_notes = "\n".join([*notes, f"岗位筛排：{summary}"])


def job_fields(opp: OpportunityRow, payload: dict[str, Any]) -> d.JobFields:
    fields = {key: getattr(opp, key) for key in d.OpportunityFields.model_fields}
    for key in ("body_version_id", "salary_min_k", "salary_max_k", "experience_text"):
        fields[key] = getattr(opp, key)
    fields.update((opp.score_breakdown_json or {}).get("source", {}))
    fields.update(d.JobFields.model_validate(payload).model_dump(exclude_unset=True))
    if not fields.get("body_version_id") or (
        "jd_summary" in payload and not payload.get("body_version_id")
    ):
        fields["body_version_id"] = version_for_text(fields["title"], fields["jd_summary"])
    if fields.get("salary_min_k") is None:
        salary = re.search(
            r"(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*[kK]", fields["salary_text"]
        )
        if salary:
            fields["salary_min_k"] = float(salary[1])
            fields["salary_max_k"] = float(salary[2])
    return d.JobFields.model_validate(fields)


async def recompute_scores(
    session: AsyncSession, rules: d.ScreeningRules | None = None
) -> None:
    rules = rules or await load_screening_rules(session)
    skills = await personal_skills(session)
    jobs = select(OpportunityRow, OrganizationRow).outerjoin(
        OrganizationRow, OpportunityRow.organization_id == OrganizationRow.id
    )
    for opp, org in await session.execute(jobs):
        if org is None:
            org = OrganizationRow(name=opp.company, aliases_json=[], is_blocked=False,
                                  block_reason="")
        apply_score(opp, org, job_fields(opp, {}), opp.p9_labels_json, skills, rules)
    await refresh_pools(session, rules=rules)


GAP_GUIDES = {
    "Rerank": ("T1", "按相关性对初筛结果重新排序", "对比重排前后前三条结果的命中率"),
    "工单路由": ("T1", "把工单分配给合适的处理流程", "检查相似意图的误分案例"),
    "VectorDB": ("T1", "按向量相似度检索相关内容", "比较关键词与向量检索的召回结果"),
    "Redis": ("T1", "用内存数据结构实现缓存和限流", "测量缓存命中率和限流效果"),
    "SSE/WebSocket": ("T1", "持续向客户端传递服务端更新", "验证重连后的消息顺序"),
    "C++/CUDA": ("T3", "编写和优化 GPU 并行计算内核", "测量计算和显存传输的耗时"),
    "模型训练/微调": ("T3", "用训练数据更新模型参数", "记录训练资源、验证集指标与误差"),
}


def ranking_key(opp: OpportunityRow, rules: d.ScreeningRules | None = None):
    rules = rules or d.ScreeningRules()
    return (-opp.rank_score, rules.prefer_coastal and not prefers_coastal_city(opp.city), opp.id)


async def refresh_pools(
    session: AsyncSession,
    shortlist_size: int = 150,
    rules: d.ScreeningRules | None = None,
) -> None:
    rules = rules or await load_screening_rules(session)
    rows = sorted(
        await session.scalars(
            select(OpportunityRow).where(OpportunityRow.stage_a_passed.is_not(None))
        ),
        key=lambda row: ranking_key(row, rules),
    )
    cards = {c.skill_key: c for c in await session.scalars(select(GapCardRow))}
    abandoned = {key for key, card in cards.items() if card.decision == "abandoned"}
    by_skill: dict[str, list[OpportunityRow]] = defaultdict(list)
    admitted = 0
    for row in rows:
        if not row.stage_a_passed:
            row.pool_bucket = "rejected"
            continue
        if admitted < shortlist_size:
            row.pool_bucket = "top150"
        elif row.score_breakdown_json.get("gap_eligible") and set(row.gap_tags_json) - abandoned:
            row.pool_bucket = "gap_pool"
            for skill in row.gap_tags_json:
                by_skill[skill].append(row)
        else:
            row.pool_bucket = "reserve_pool"
        admitted += 1
    for key, card in cards.items():
        if key not in by_skill:
            card.unlock_count = 0
            card.unlock_preview_json = []
    for skill, jobs in by_skill.items():
        card = cards.get(skill)
        if card is None:
            tier, intuition, practice = GAP_GUIDES.get(
                skill, ("T2", f"在项目中应用 {skill}", f"跑通一项 {skill} 实验并记录结果")
            )
            card = GapCardRow(
                skill_key=skill,
                display_name=skill,
                tier=tier,
                intuition_plain=intuition,
                pain_point=f"缺少能说明 {skill} 实践的证据",
                action_plan_json=[practice, "用项目证据解释做法与结果"],
                ai_cost_text="协助设计实验、整理结果",
                user_cost_text={"T1": "一次对照练习", "T2": "一个小型项目", "T3": "多周专项练习"}[
                    tier
                ],
                energy_level={"T1": "低", "T2": "中", "T3": "高"}[tier],
            )
            session.add(card)
        card.typical_scenario = f"{jobs[0].company} · {jobs[0].title}"
        card.gap_summary = f"{len(jobs)} 个高潜岗位要求 {skill}，目前缺少活跃个人事实支持。"
        card.unlock_count = len(jobs)
        card.unlock_preview_json = [
            {
                "opportunity_id": j.id,
                "company": j.company,
                "title": j.title,
                "rank_score": j.rank_score,
                "salary_text": j.salary_text,
            }
            for j in jobs[:10]
        ]
