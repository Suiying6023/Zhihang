"""Stage A filtering, Stage B 100-point ranking, risk penalties, and Gap Pool classification."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UTC8 = timezone(timedelta(hours=8))

DEFAULT_STAFFING_PATH = Path(__file__).with_name("staffing_terms.txt")

_PREFIX_WORDS = (
    "北京", "上海", "天津", "重庆", "深圳", "杭州", "广州", "南京", "苏州", "武汉",
    "成都", "西安", "厦门", "青岛", "大连", "宁波", "合肥", "长沙", "郑州", "济南",
    "福州", "昆明", "南昌", "贵阳", "太原", "沈阳", "长春", "哈尔滨", "兰州", "银川",
    "西宁", "南宁", "海口", "石家庄", "乌鲁木齐", "呼和浩特",
    "浙江", "江苏", "广东", "山东", "河南", "河北", "湖南", "湖北", "安徽", "福建",
    "江西", "四川", "辽宁", "吉林", "陕西", "山西", "云南", "贵州", "广西", "海南",
    "甘肃", "青海", "宁夏", "新疆", "西藏", "内蒙古", "黑龙江", "香港", "澳门", "台湾",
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


def load_staffing_terms(path: Path = DEFAULT_STAFFING_PATH) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Load strong and short company blocklist terms from staffing_terms.txt."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return (), ()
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


def match_blocked_company(name: str, terms: tuple[tuple[str, ...], tuple[str, ...]] | None = None) -> str:
    """Return matching blocklist term if company is outsourced/staffing/excluded, else empty string."""
    text = (name or "").strip()
    if not text:
        return ""
    strong, short = terms or _CACHED_TERMS
    lowered = text.casefold()
    for term in strong:
        if term.startswith("="):
            if term[1:].casefold() == lowered:
                return term[1:]
        elif term.casefold() in lowered:
            return term
    name_forms = (text, *(text[len(p):] for p in _PREFIX_WORDS if text.startswith(p)))
    for term in short:
        if any(form.startswith(term) for form in name_forms):
            return term
    return ""


def has_outsourcing_title(title: str) -> bool:
    """Detect OD outsourcing wording while preserving phrases like 'AI Coding' and '非OD'."""
    t = title or ""
    if _NOT_OD_RE.search(t):
        return False
    return bool(_OD_RE.search(t))


def parse_capital_wan(raw: str) -> float | None:
    """Parse Chinese registered capital strings into RMB 10k units; ignore foreign currencies."""
    text = (raw or "").strip()
    if not text or any(mark in text for mark in ("美元", "港元", "欧元", "日元", "英镑", "新台币")):
        return None
    if m := re.search(r"([\d.]+)\s*万", text):
        return float(m.group(1))
    if m := re.search(r"([\d.]+)\s*亿", text):
        return float(m.group(1)) * 10000.0
    if m := re.search(r"([\d,]+)\s*元", text):
        return float(m.group(1).replace(",", "")) / 10000.0
    return None


def parse_founded_date(reg: dict[str, Any], founded_year: int | None = None) -> tuple[str | None, int | None]:
    """Extract ISO-like founded date string and year from company_reg_json or founded_year."""
    raw_date = str(reg.get("成立时间") or reg.get("establish_date") or "").strip()[:10]
    if raw_date and re.match(r"^(19|20)\d\d-\d\d-\d\d$", raw_date):
        return raw_date, int(raw_date[:4])
    if raw_date and (m := re.search(r"(19\d\d|20\d\d)", raw_date)):
        return raw_date, int(m.group(1))
    if founded_year:
        return f"{founded_year}-01-01", int(founded_year)
    return None, None


def extract_jd_skills(title: str, description: str) -> list[str]:
    """Extract canonical skill tags mentioned in JD title + body."""
    combined = f"{title}\n{description}"
    return [skill for skill, rx in SKILL_PATTERNS.items() if rx.search(combined)]


def _p9_val(p9: dict[str, Any], key: str, default: str = "unstated") -> str:
    """Read P9 label value honoring the 0.85 confidence threshold when structured dict is passed."""
    raw = p9.get(key)
    if raw is None:
        return default
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        choice = raw.get("choice") or raw.get("value") or default
        if choice == "unclear":
            return "unclear"
        conf = raw.get("confidence")
        probs = raw.get("probabilities") or {}
        if choice == "unstated":
            u_prob = probs.get("unstated") if isinstance(probs, dict) else None
            if isinstance(u_prob, (int, float)) and not isinstance(u_prob, bool) and u_prob >= 0.85:
                return "unstated"
            if isinstance(conf, (int, float)) and not isinstance(conf, bool) and conf >= 0.85:
                return "unstated"
            return "unclear" if conf is not None else "unstated"
        if isinstance(conf, (int, float)) and not isinstance(conf, bool) and conf < 0.85:
            return "unclear"
        return str(choice)
    return default


@dataclass
class StageAResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)


@dataclass
class StageBResult:
    rank_score: float
    breakdown: dict[str, float]
    risk_flags: list[str]
    jd_skills: list[str]
    matched_skills: list[str]
    missing_skills: list[str]
    gap_eligible: bool


def evaluate_structured_filters(
    job: dict[str, Any],
    *,
    existing_stage: str | None = None,
    blocklist_terms: tuple[tuple[str, ...], tuple[str, ...]] | None = None,
) -> StageAResult:
    """Apply the platform filters before spending requests on semantic labels."""
    reasons: list[str] = []
    title = (job.get("title") or "").strip()
    cname = (job.get("company_name") or "").strip()
    exp = (job.get("experience") or "").strip()

    # 1. Structured platform metadata
    blocked_term = match_blocked_company(cname, blocklist_terms)
    if blocked_term or job.get("is_blocked"):
        reasons.append(f"黑名单公司({blocked_term or cname})")
    if has_outsourcing_title(title):
        reasons.append("OD外包标记")
    if (job.get("status") or "").lower() != "open" or job.get("job_invalid"):
        reasons.append("岗位已关闭、失效或缺少在招观察")
    active_days = job.get("recruiter_active_days")
    if active_days is None or active_days > 7:
        reasons.append(f"HR近7天未活跃({active_days})")
    smin = job.get("salary_min_k")
    if smin is None or smin < 7.0 or job.get("daily_rate"):
        reasons.append("挂牌月薪下限未达到或未确认7K")
    if job.get("source") and job["source"].get("body_completeness") != "complete":
        reasons.append("来源正文完整性待核")
    if "实习" in title or "天/周" in exp or job.get("job_type") in (4, 5, 6):
        reasons.append("实习岗位排除")
    if existing_stage and existing_stage not in ("queued",):
        reasons.append(f"已进入跟进状态({existing_stage})")

    return StageAResult(passed=len(reasons) == 0, reasons=reasons)


def evaluate_stage_a(
    job: dict[str, Any],
    *,
    existing_stage: str | None = None,
    blocklist_terms: tuple[tuple[str, ...], tuple[str, ...]] | None = None,
) -> StageAResult:
    """Apply Stage A hard admission filters: structured platform metadata + P9 enum outputs."""
    reasons = evaluate_structured_filters(
        job, existing_stage=existing_stage, blocklist_terms=blocklist_terms).reasons
    if job.get("source") and not job["source"].get("p9_file"):
        reasons.append("当前正文待P9标注")

    # 2. P9 decision model semantic enums (never brittle body regexes)
    p9 = job.get("p9_labels") or {}
    emp = _p9_val(p9, "employment")
    labor = _p9_val(p9, "labor_relation")
    onsite = _p9_val(p9, "onsite_requirement")
    sched = _p9_val(p9, "schedule")
    ot = _p9_val(p9, "overtime")
    fg = _p9_val(p9, "fresh_grad")
    gy = _p9_val(p9, "grad_year")
    edu = _p9_val(p9, "education")
    sch = _p9_val(p9, "school")

    if emp == "parttime":
        reasons.append("P9:兼职/合作")
    if labor in ("outsourced", "dispatched"):
        reasons.append(f"P9:外包/派遣({labor})")
    if onsite == "required":
        reasons.append("P9:强制长期驻场")
    if sched in ("single_rest", "alternating"):
        reasons.append(f"P9:非双休({sched})")
    if ot == "heavy":
        reasons.append("P9:重度加班")
    if fg == "reject":
        reasons.append("P9:明确拒应届")
    if gy in ("2025", "2027", "other_year"):
        reasons.append(f"P9:非2026届({gy})")
    if edu in ("master", "phd"):
        reasons.append(f"P9:硬性硕博({edu})")
    if sch == "tier_one_required":
        reasons.append("P9:硬性名校门槛")

    return StageAResult(passed=len(reasons) == 0, reasons=reasons)


def evaluate_stage_b(
    job: dict[str, Any],
    user_skills: set[str],
    *,
    ref_date: date | None = None,
) -> StageBResult:
    """Compute Stage B transparent 100-pt score, small-workshop/messy-JD penalties, and Gap Pool eligibility."""
    today = ref_date or datetime.now(UTC8).date()
    p9 = job.get("p9_labels") or {}
    title = (job.get("title") or "").strip()
    desc = (job.get("job_description") or "").strip()
    exp = (job.get("experience") or "").strip()

    # 1. Fresh grad & experience friendliness (0-35)
    fg = _p9_val(p9, "fresh_grad")
    gy = _p9_val(p9, "grad_year")
    sen = p9.get("seniority")
    if fg == "accept" or gy == "2026":
        fresh_pts = 35.0
    elif exp in ("在校/应届", "应届生", "经验不限", "1年以内"):
        fresh_pts = 30.0
    elif fg == "unstated" and ((isinstance(sen, (int, float)) and sen <= 1) or exp == "1-3年"):
        fresh_pts = 15.0
    else:
        fresh_pts = 0.0

    # 2. Tech direction & personal facts overlap (0-30)
    role = _p9_val(p9, "role")
    primary = _p9_val(p9, "primary")
    if role == "ai_app" and primary == "development":
        dir_pts = 18.0
    elif role == "backend":
        dir_pts = 14.0
    elif role in ("ai_app", "algorithm", "data"):
        dir_pts = 8.0
    else:
        dir_pts = 0.0

    jd_skills = extract_jd_skills(title, desc)
    user_norm = {s.casefold() for s in user_skills}
    matched = [s for s in jd_skills if s.casefold() in user_norm]
    missing = [s for s in jd_skills if s.casefold() not in user_norm]
    if jd_skills:
        overlap_pts = round(12.0 * len(matched) / len(jd_skills), 1)
    else:
        overlap_pts = 6.0 if dir_pts > 0 else 0.0
    tech_pts = dir_pts + overlap_pts

    # 3. HR activity (0-20)
    days = job.get("recruiter_active_days")
    if days is not None and days <= 0:
        active_pts = 20.0
    elif days is not None and days <= 3:
        active_pts = 12.0
    elif days is not None and days <= 7:
        active_pts = 5.0
    else:
        active_pts = 0.0

    # 4. Compensation & schedule certainty (0-15)
    sched = _p9_val(p9, "schedule")
    ot = _p9_val(p9, "overtime")
    sched_pts = 8.0 if (sched == "two_days_off" or ot in ("minimal", "anti_heavy")) else 0.0
    smin = job.get("salary_min_k")
    if smin is not None and smin >= 10.0:
        pay_pts = 7.0
    elif smin is not None and smin >= 7.0:
        pay_pts = 3.0
    else:
        pay_pts = 0.0
    certainty_pts = sched_pts + pay_pts

    # Risk Penalties
    risk_flags: list[str] = []
    penalty = 0.0

    # Risk 1: Small workshop (founded <= 2 years AND registered capital < 100w RMB)
    cap_wan = job.get("registered_capital_wan")
    founded_str = job.get("founded_date")
    founded_age_days: int | None = None
    if founded_str:
        try:
            founded_dt = date.fromisoformat(founded_str[:10])
            founded_age_days = (today - founded_dt).days
        except ValueError:
            pass
    elif job.get("company_founded_year"):
        founded_age_days = (today.year - int(job["company_founded_year"])) * 365

    if (
        founded_age_days is not None
        and founded_age_days <= 730
        and cap_wan is not None
        and cap_wan < 100.0
    ):
        penalty += 15.0
        risk_flags.append(f"⚠️ 小微初创(成立≤2年&注册{cap_wan:g}万)")

    # Risk 2: Messy / jack-of-all-trades JD (-10 for 1 hit, -15 for >=2 hits)
    messy_hits = 0
    if role == "unclear" or primary == "unclear":
        messy_hits += 1
    if _p9_val(p9, "stage") == "unstated":
        messy_hits += 1
    tm = job.get("title_mismatch")
    if isinstance(tm, (int, float)) and tm >= 0.7:
        messy_hits += 1
    lowered_desc = f"{title}\n{desc}".lower()
    role_groups_hit = sum(1 for kws in _MULTI_ROLE_GROUPS.values() if any(kw in lowered_desc for kw in kws))
    if role_groups_hit >= 4:
        messy_hits += 1

    if messy_hits >= 2:
        penalty += 15.0
        risk_flags.append("⚠️ 职责混乱/身兼多职")
    elif messy_hits == 1:
        penalty += 10.0
        risk_flags.append("⚠️ 职责混乱/身兼多职")

    total = round(fresh_pts + tech_pts + active_pts + certainty_pts - penalty, 1)

    non_tech_score = fresh_pts + active_pts + certainty_pts
    gap_eligible = (len(risk_flags) == 0) and (non_tech_score >= 55.0) and (len(missing) > 0)

    breakdown = {
        "fresh_exp": fresh_pts,
        "tech_overlap": tech_pts,
        "hr_active": active_pts,
        "certainty": certainty_pts,
        "risk_penalty": -penalty,
        "non_tech_score": non_tech_score,
    }
    return StageBResult(
        rank_score=total,
        breakdown=breakdown,
        risk_flags=risk_flags,
        jd_skills=jd_skills,
        matched_skills=matched,
        missing_skills=missing,
        gap_eligible=gap_eligible,
    )
