"""机理智枢：Evidence Engine（Knowledge Engine 2.0，独立证据管理与语义评估）。

职责分层：
1. **确定性证据管理（Python，永远可用）**：
   - 证据 ID 生成与校验（``E1``… 只能来自本次检索候选，禁止 LLM 编造）；
   - 知识内容归属校验（候选必须属于当前检索范围、片段必须属于其父内容）；
   - 父子片段关系恢复（命中片段 + 父级完整内容 + 相邻片段上下文）；
   - 证据去重、上下文整理、适用条件记录、引用关系保存、证据包序列化。
2. **语义证据评估（可选 LLM，超时/不可用自动降级）**：
   - 理解问题要求与需要回答的方面；
   - 判断每条 claim 被哪些证据支持/反驳，识别互补、冲突与尚未支持的方面；
   - 只能使用系统提供的候选证据，不允许把模型自身记忆当知识库证据。
3. **六状态判定**：``SUFFICIENT`` / ``PARTIAL`` / ``INSUFFICIENT`` / ``CONFLICT`` /
   ``INPUT_INSUFFICIENT`` / ``UNCERTAIN``。
   - 无候选：确定性返回 ``INSUFFICIENT``；
   - 有候选但 LLM 未启用/不可用/超时/输出非法：返回 ``UNCERTAIN``，绝不默认充分；
   - LLM 输出经程序校验（引用 ID 必须存在、状态与 claim 是否自洽）后才采用。

Cross-Encoder 分数与向量余弦只用于检索/有限使用门槛（``usable``），
不直接当 Evidence 充分性概率，也不把 ``usable`` 冒充 ``SUFFICIENT``。
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlmodel import Session, select

from app.config import settings
from app.models import KnowledgeChunk
from app.services.knowledge import scope as scope_mod
from app.services.knowledge.retrieval import Candidate, RetrievalResponse

logger = logging.getLogger(__name__)

EVIDENCE_STATUSES: tuple[str, ...] = (
    "SUFFICIENT",
    "PARTIAL",
    "INSUFFICIENT",
    "CONFLICT",
    "INPUT_INSUFFICIENT",
    "UNCERTAIN",
)
CLAIM_SUPPORT_STATUSES: tuple[str, ...] = (
    "SUPPORTED",
    "PARTIAL",
    "UNSUPPORTED",
    "CONTRADICTED",
    "UNKNOWN",
)
# 证据包中父级正文上限（完整父内容仍在检索候选/数据库中，证据包序列化控制体积）
PARENT_CONTEXT_MAX_CHARS = 4000
# 默认送入证据包的候选上限
MAX_EVIDENCE_ITEMS = 8

EVIDENCE_LLM_SYSTEM_PROMPT = (
    "你是一名严谨的课程知识证据审核员。你只能依据【候选证据】判断证据对回答问题的支持程度，"
    "不得把模型自身记忆或候选证据之外的知识当作知识库证据，也不得编造证据编号。\n"
    "要求：\n"
    "1. 先识别用户问题需要回答的不同方面（requirements）；\n"
    "2. 逐条给出 claim：claim_id、claim（结论/命题）、support_status"
    "（SUPPORTED/PARTIAL/UNSUPPORTED/CONTRADICTED/UNKNOWN）、evidence_ids（必须来自候选证据编号）、"
    "rationale（支持或缺失依据）、conditions（适用条件/必要参数，数组）；\n"
    "3. 识别多条证据之间的实质冲突（conflicts，含 evidence_ids 与说明）；\n"
    "4. 识别尚未获得证据支持的方面（unsupported_aspects）；\n"
    "5. 如果知识依据存在但用户缺少必要参数/条件才能回答，填入 input_missing，并判定 "
    "INPUT_INSUFFICIENT；\n"
    "6. 综合判定 status，只能取：SUFFICIENT、PARTIAL、INSUFFICIENT、CONFLICT、"
    "INPUT_INSUFFICIENT、UNCERTAIN；\n"
    "7. 只输出一个 JSON 对象，不要输出解释文字或 Markdown 代码块，结构：\n"
    '{"status":"SUFFICIENT|PARTIAL|INSUFFICIENT|CONFLICT|INPUT_INSUFFICIENT|UNCERTAIN",'
    '"requirements":["..."],"claims":[{"claim_id":"C1","claim":"...",'
    '"support_status":"SUPPORTED|PARTIAL|UNSUPPORTED|CONTRADICTED|UNKNOWN",'
    '"evidence_ids":["E1"],"rationale":"...","conditions":["..."]}],'
    '"conflicts":[{"evidence_ids":["E1","E2"],"description":"..."}],'
    '"unsupported_aspects":["..."],"input_missing":["..."],"reason":"..."}'
)


@dataclass(slots=True)
class EvidenceItem:
    """一条经过确定性管理与校验的候选证据。"""

    evidence_id: str
    chunk_id: int
    segment_id: Optional[int]
    segment_index: Optional[int]
    title: str
    text: str  # 命中片段文本；没有片段时取父内容
    parent_content: str
    neighbor_context: dict
    heading_paths: list[str]
    kp_ids: list[int]
    course_uuid: str
    course_title: str
    content_type: str
    rank: int
    sources: list[str]
    channel_scores: dict
    fused_score: float
    rerank_score: Optional[float]
    semantic_score: float
    parent_recovered: bool
    conditions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "evidence_id": self.evidence_id,
            "chunk_id": self.chunk_id,
            "segment_id": self.segment_id,
            "segment_index": self.segment_index,
            "title": self.title,
            "text": self.text,
            "parent_content": self.parent_content,
            "neighbor_context": self.neighbor_context,
            "heading_paths": self.heading_paths,
            "kp_ids": self.kp_ids,
            "course_uuid": self.course_uuid,
            "course_title": self.course_title,
            "content_type": self.content_type,
            "rank": self.rank,
            "sources": self.sources,
            "channel_scores": self.channel_scores,
            "fused_score": self.fused_score,
            "rerank_score": self.rerank_score,
            "parent_recovered": self.parent_recovered,
            "conditions": self.conditions,
        }

    def citation(self, index: int) -> dict:
        return {
            "index": index,
            "evidence_id": self.evidence_id,
            "chunk_id": self.chunk_id,
            "segment_id": self.segment_id,
            "segment_index": self.segment_index,
            "kp_id": self.kp_ids[0] if self.kp_ids else None,
            "kp_ids": list(self.kp_ids),
            "title": self.title,
            "excerpt": self.text[:400],
            "content_type": self.content_type,
            "course_uuid": self.course_uuid,
            "course_title": self.course_title,
            "score": self.fused_score,
            "fused_score": self.fused_score,
            "rerank_score": self.rerank_score,
            "sources": list(self.sources),
            "heading_paths": list(self.heading_paths),
            "parent_recovered": self.parent_recovered,
        }


@dataclass
class EvidenceReport:
    """统一 EvidenceReport（可序列化，供业务、日志与测试使用）。"""

    status: str = "UNCERTAIN"
    query: str = ""
    scope_key: str = ""
    evidence: list[dict] = field(default_factory=list)
    citations: list[dict] = field(default_factory=list)
    requirements: list[str] = field(default_factory=list)
    claims: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    unsupported_aspects: list[str] = field(default_factory=list)
    input_missing: list[str] = field(default_factory=list)
    usable: bool = False
    llm_used: bool = False
    llm_degraded: bool = False
    degraded_reason: str = ""
    reason: str = ""
    validation_errors: list[str] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)

    @property
    def evidence_ids(self) -> list[str]:
        return [str(item.get("evidence_id")) for item in self.evidence]

    def claim_by_id(self, claim_id: str) -> Optional[dict]:
        return next(
            (claim for claim in self.claims if claim.get("claim_id") == claim_id), None
        )

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "query": self.query,
            "scope_key": self.scope_key,
            "usable": self.usable,
            "llm_used": self.llm_used,
            "llm_degraded": self.llm_degraded,
            "degraded_reason": self.degraded_reason,
            "reason": self.reason,
            "requirements": list(self.requirements),
            "claims": [dict(claim) for claim in self.claims],
            "conflicts": [dict(conflict) for conflict in self.conflicts],
            "unsupported_aspects": list(self.unsupported_aspects),
            "input_missing": list(self.input_missing),
            "evidence": [dict(item) for item in self.evidence],
            "citations": [dict(citation) for citation in self.citations],
            "validation_errors": list(self.validation_errors),
            "timings_ms": {k: round(v, 3) for k, v in self.timings_ms.items()},
        }


# ---------------------------------------------------------------------------
# 确定性证据管理（不依赖 LLM）
# ---------------------------------------------------------------------------


def _verify_candidate_ownership(
    session: Session, response: RetrievalResponse, candidates: list[Candidate]
) -> tuple[set[int], set[str]]:
    """验证候选确实存在且属于本次检索范围；返回 (合法 chunk_id, 错误说明)。"""
    errors: list[str] = []
    if not candidates:
        return set(), set()
    ids = [int(row.chunk_id) for row in candidates]
    existing = {
        int(row)
        for row in session.exec(
            select(KnowledgeChunk.id).where(KnowledgeChunk.id.in_(ids))  # type: ignore[attr-defined]
        ).all()
    }
    verified: set[int] = set()
    links = scope_mod.chunk_links(session, response.scope, ids)
    visible_in_scope = {int(row[0]) for row in links}
    for row in candidates:
        cid = int(row.chunk_id)
        if cid not in existing:
            errors.append(f"chunk {cid} 不存在")
            continue
        if cid not in visible_in_scope:
            errors.append(f"chunk {cid} 不属于当前检索范围 {response.scope_key}")
            continue
        verified.add(cid)
    return verified, set(errors)


def build_evidence_pack(
    session: Session,
    response: RetrievalResponse,
    *,
    max_items: int = MAX_EVIDENCE_ITEMS,
) -> tuple[list[EvidenceItem], list[str]]:
    """从检索候选构造去重、带父子上下文与归属校验的证据包。"""
    errors: list[str] = []
    candidates = list(response.candidates[:max_items])
    verified, verify_errors = _verify_candidate_ownership(session, response, candidates)
    errors.extend(sorted(verify_errors))
    items: list[EvidenceItem] = []
    seen_chunks: set[int] = set()
    seen_segments: set[tuple[int, int]] = set()
    for candidate in candidates:
        cid = int(candidate.chunk_id)
        if cid in seen_chunks or cid not in verified:
            continue
        seen_chunks.add(cid)
        segment_id = candidate.best_segment_id
        segment_index = candidate.best_segment_index
        if segment_id is not None and (cid, int(segment_id)) in seen_segments:
            segment_id = None
        if segment_id is not None:
            seen_segments.add((cid, int(segment_id)))
        best_segment = candidate.matched_segments[0] if candidate.matched_segments else None
        neighbor = (
            dict(best_segment.get("context") or {})
            if best_segment is not None
            else {}
        )
        # 相邻上下文只保留前后摘要与标题路径，避免整包过重
        context_clean = {
            "heading_path": neighbor.get("heading_path") or (
                candidate.heading_paths[0] if candidate.heading_paths else ""
            ),
            "before": str(neighbor.get("before") or "")[:180],
            "after": str(neighbor.get("after") or "")[:180],
            "position": neighbor.get("position", ""),
        }
        parent_content = (candidate.text or "").strip()
        if len(parent_content) > PARENT_CONTEXT_MAX_CHARS:
            parent_content = parent_content[:PARENT_CONTEXT_MAX_CHARS]
        items.append(
            EvidenceItem(
                evidence_id=f"E{len(items) + 1}",
                chunk_id=cid,
                segment_id=int(segment_id) if segment_id is not None else None,
                segment_index=segment_index,
                title=candidate.title,
                text=(candidate.best_segment_text or candidate.text or "").strip(),
                parent_content=parent_content,
                neighbor_context=context_clean,
                heading_paths=list(candidate.heading_paths),
                kp_ids=list(candidate.kp_ids),
                course_uuid=candidate.course_uuid,
                course_title=candidate.course_title,
                content_type=candidate.content_type,
                rank=len(items) + 1,
                sources=list(candidate.sources),
                channel_scores=dict(candidate.channel_scores),
                fused_score=candidate.fused_score,
                rerank_score=candidate.rerank_score,
                semantic_score=candidate.semantic_score,
                parent_recovered=bool(segment_id is not None),
            )
        )
    return items, errors


def build_citations(items: list[EvidenceItem]) -> list[dict]:
    return [item.citation(index) for index, item in enumerate(items, start=1)]


def evidence_usable(items: list[EvidenceItem]) -> bool:
    """确定性的“是否值得作为有限资料”语义相关门槛（不等于充分性）。

    精排可用时使用 Cross-Encoder logit 门槛；否则使用最佳通道余弦门槛。
    只影响学习助手/资源生成是否注入检索资料，不改变 Evidence 六状态。
    """
    if not items:
        return False
    top = items[0]
    if top.rerank_score is not None:
        return float(top.rerank_score) >= float(settings.evidence_usable_min_rerank_logit)
    return float(top.semantic_score) >= float(settings.evidence_usable_min_score)


def validate_evidence_ids(report: EvidenceReport | dict, allowed_ids: set[str]) -> list[str]:
    """校验报告中所有 evidence_ids 都属于本次检索证据集合；返回错误列表。"""
    data = report.to_dict() if isinstance(report, EvidenceReport) else report
    errors: list[str] = []
    for index, claim in enumerate(data.get("claims") or []):
        for evidence_id in claim.get("evidence_ids") or []:
            if str(evidence_id) not in allowed_ids:
                errors.append(f"claim[{index}] 引用未知证据编号 {evidence_id}")
    for index, conflict in enumerate(data.get("conflicts") or []):
        for evidence_id in conflict.get("evidence_ids") or []:
            if str(evidence_id) not in allowed_ids:
                errors.append(f"conflict[{index}] 引用未知证据编号 {evidence_id}")
    return errors


# ---------------------------------------------------------------------------
# LLM 语义证据评估（可选，失败降级）
# ---------------------------------------------------------------------------


def _extract_json_object(text: str) -> dict:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        value = json.loads(raw)
    except ValueError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("输出中未找到 JSON 对象")
        value = json.loads(raw[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("输出不是 JSON 对象")
    return value


def _as_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            if item is None:
                continue
            text = str(item).strip()
            if text:
                result.append(text)
        return result
    text = str(value).strip()
    return [text] if text else []


def _validate_llm_output(raw: dict, allowed_ids: set[str], report: EvidenceReport) -> None:
    """把 LLM 输出写入 report 并做确定性校验（校验失败抛 ValueError）。"""
    status = str(raw.get("status") or "").strip().upper()
    if status not in EVIDENCE_STATUSES:
        raise ValueError(f"非法 Evidence 状态：{raw.get('status')!r}")
    validation_errors: list[str] = []
    requirements = _as_string_list(raw.get("requirements") or raw.get("aspects"))
    claims_raw = raw.get("claims") or []
    if not isinstance(claims_raw, list):
        raise ValueError("claims 必须是数组")
    claims: list[dict] = []
    used_claim_ids: set[str] = set()
    for index, item in enumerate(claims_raw, start=1):
        if not isinstance(item, dict):
            validation_errors.append(f"claim[{index}] 不是对象，已忽略")
            continue
        claim_id = str(item.get("claim_id") or f"C{len(claims) + 1}").strip()
        if not claim_id or claim_id in used_claim_ids:
            claim_id = f"C{len(claims) + 1}"
        used_claim_ids.add(claim_id)
        support = str(item.get("support_status") or "UNKNOWN").strip().upper()
        if support not in CLAIM_SUPPORT_STATUSES:
            validation_errors.append(
                f"claim {claim_id} support_status 非法（{support}），改为 UNKNOWN"
            )
            support = "UNKNOWN"
        original_ids = _as_string_list(item.get("evidence_ids"))
        valid_ids: list[str] = []
        for evidence_id in original_ids:
            if evidence_id in allowed_ids:
                if evidence_id not in valid_ids:
                    valid_ids.append(evidence_id)
            else:
                validation_errors.append(
                    f"claim {claim_id} 引用不存在的证据 {evidence_id}（已剔除）"
                )
        if support in ("SUPPORTED", "PARTIAL") and not valid_ids:
            validation_errors.append(
                f"claim {claim_id} 无有效证据引用，support_status 降为 UNKNOWN"
            )
            support = "UNKNOWN"
        claim_text = str(item.get("claim") or "").strip()
        if not claim_text:
            validation_errors.append(f"claim {claim_id} 缺少 claim 内容")
            continue
        claims.append(
            {
                "claim_id": claim_id,
                "claim": claim_text,
                "support_status": support,
                "evidence_ids": valid_ids,
                "rationale": str(item.get("rationale") or "").strip(),
                "conditions": _as_string_list(item.get("conditions")),
            }
        )

    conflicts_raw = raw.get("conflicts") or []
    if not isinstance(conflicts_raw, list):
        raise ValueError("conflicts 必须是数组")
    conflicts: list[dict] = []
    for index, item in enumerate(conflicts_raw, start=1):
        if isinstance(item, str):
            description = item.strip()
            ids_raw: list[str] = []
        elif isinstance(item, dict):
            description = str(
                item.get("description") or item.get("detail") or item.get("claim") or ""
            ).strip()
            ids_raw = _as_string_list(item.get("evidence_ids"))
        else:
            continue
        valid_ids = [eid for eid in ids_raw if eid in allowed_ids]
        for eid in ids_raw:
            if eid not in allowed_ids:
                validation_errors.append(
                    f"conflict[{index}] 引用不存在的证据 {eid}（已剔除）"
                )
        if not description and valid_ids:
            description = "证据之间存在冲突"
        if not description:
            continue
        conflicts.append({"evidence_ids": valid_ids, "description": description})

    unsupported_aspects = _as_string_list(raw.get("unsupported_aspects"))
    input_missing = _as_string_list(raw.get("input_missing"))
    reason = str(raw.get("reason") or "").strip()

    # ---- 程序侧状态一致性校验（防止 LLM 声称充分却自相矛盾） ----
    if conflicts and status != "CONFLICT":
        validation_errors.append("存在实质冲突，状态从 %s 改为 CONFLICT" % status)
        status = "CONFLICT"
    if input_missing and status in ("SUFFICIENT", "PARTIAL"):
        validation_errors.append("存在必要输入缺失，状态从 %s 改为 INPUT_INSUFFICIENT" % status)
        status = "INPUT_INSUFFICIENT"
    if status == "SUFFICIENT":
        if not claims:
            validation_errors.append("SUFFICIENT 缺少任何 claim，降为 UNCERTAIN")
            status = "UNCERTAIN"
        elif any(claim["support_status"] != "SUPPORTED" for claim in claims):
            validation_errors.append("存在未完全支持的 claim，状态从 SUFFICIENT 降为 PARTIAL")
            status = "PARTIAL"
        elif unsupported_aspects:
            validation_errors.append("存在未覆盖方面，状态从 SUFFICIENT 降为 PARTIAL")
            status = "PARTIAL"
    if status in ("SUFFICIENT", "PARTIAL") and not claims:
        validation_errors.append("无 claim 支撑，状态改为 UNCERTAIN")
        status = "UNCERTAIN"
    if status == "CONFLICT" and not conflicts:
        validation_errors.append("CONFLICT 缺少冲突说明，状态改为 UNCERTAIN")
        status = "UNCERTAIN"

    report.status = status
    report.requirements = requirements
    report.claims = claims
    report.conflicts = conflicts
    report.unsupported_aspects = unsupported_aspects
    report.input_missing = input_missing
    report.reason = reason or "LLM 语义证据评估完成"
    report.validation_errors = validation_errors


def _llm_payload(query: str, items: list[EvidenceItem]) -> list[dict[str, str]]:
    evidence_payload = [
        {
            "evidence_id": item.evidence_id,
            "title": item.title,
            "segment_text": item.text[:1200],
            "parent_content": item.parent_content[:1600],
            "neighbor_context": item.neighbor_context,
            "heading_paths": item.heading_paths,
            "kp_ids": item.kp_ids,
        }
        for item in items
    ]
    user = (
        f"【用户问题】\n{query}\n\n"
        f"【候选证据】\n{json.dumps(evidence_payload, ensure_ascii=False, indent=2)}\n\n"
        "请只依据以上候选证据完成语义证据评估并输出 JSON。"
    )
    return [
        {"role": "system", "content": EVIDENCE_LLM_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _call_llm(
    session: Session,
    query: str,
    items: list[EvidenceItem],
    *,
    user_id: int,
    timeout_seconds: float,
) -> tuple[Optional[str], str]:
    """调用 LLM 并带硬超时；返回 ``(text, degraded_reason)``。"""
    import asyncio

    from app.services.llm import gateway
    from app.services.llm.async_bridge import run_async

    messages = _llm_payload(query, items)

    async def invoke():
        return await asyncio.wait_for(
            gateway.generate(
                session,
                user_id=user_id,
                messages=messages,
                model_tier="standard",
                json_schema={"type": "object"},
                temperature=0.0,
                timeout=max(1.0, timeout_seconds),
            ),
            timeout=max(0.5, timeout_seconds),
        )

    try:
        result = run_async(invoke())
    except (asyncio.TimeoutError, FutureTimeout):
        return None, "evidence_llm_timeout"
    except Exception as exc:  # noqa: BLE001 - 任何失败都必须降级
        return None, f"evidence_llm_error:{type(exc).__name__}"
    if getattr(result, "degraded", False):
        return None, f"llm_degraded:{getattr(result, 'reason', '')}"[:200]
    text = str(getattr(result, "text", "") or "").strip()
    if not text:
        return None, "llm_empty_output"
    return text, ""


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def evaluate_evidence(
    session: Session,
    query: str,
    response: RetrievalResponse,
    *,
    use_llm: bool = True,
    user_id: int = 0,
    timeout_seconds: Optional[float] = None,
    max_items: int = MAX_EVIDENCE_ITEMS,
) -> EvidenceReport:
    """统一 Evidence Engine 入口：确定性证据管理 + 可选语义证据评估。"""
    started = time.perf_counter()
    report = EvidenceReport(
        query=query,
        scope_key=response.scope_key,
        status="UNCERTAIN",
    )
    items, verify_errors = build_evidence_pack(session, response, max_items=max_items)
    report.evidence = [item.to_dict() for item in items]
    report.citations = build_citations(items)
    report.validation_errors.extend(verify_errors)
    report.usable = evidence_usable(items)
    report.timings_ms["deterministic_ms"] = (time.perf_counter() - started) * 1000.0

    if not items:
        report.status = "INSUFFICIENT"
        report.usable = False
        report.reason = (
            "检索无候选内容"
            if not response.degraded
            else f"检索不可用：{response.fallback_reason or 'unknown'}"
        )
        report.timings_ms["total_ms"] = (time.perf_counter() - started) * 1000.0
        return report

    if not use_llm:
        report.status = "UNCERTAIN"
        report.llm_used = False
        report.llm_degraded = False
        report.degraded_reason = "evidence_llm_disabled"
        report.reason = "未执行 LLM 语义证据评估；确定性证据包已整理，语义充分性无法确认"
        report.timings_ms["total_ms"] = (time.perf_counter() - started) * 1000.0
        return report

    llm_started = time.perf_counter()
    timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(settings.evidence_llm_timeout_seconds)
    )
    text, degraded_reason = _call_llm(
        session, query, items, user_id=user_id, timeout_seconds=timeout
    )
    report.timings_ms["llm_ms"] = (time.perf_counter() - llm_started) * 1000.0
    if text is None:
        report.status = "UNCERTAIN"
        report.llm_used = False
        report.llm_degraded = True
        report.degraded_reason = degraded_reason or "llm_unavailable"
        report.reason = "LLM 语义证据评估不可用，仅完成确定性证据整理；不能确认回答充分性"
        report.timings_ms["total_ms"] = (time.perf_counter() - started) * 1000.0
        return report

    try:
        parsed = _extract_json_object(text)
        _validate_llm_output(parsed, set(report.evidence_ids), report)
        report.llm_used = True
        report.llm_degraded = False
    except Exception as exc:  # noqa: BLE001 - 输出非法不得采用
        logger.warning("Evidence LLM 输出校验失败，降级为 UNCERTAIN：%s", exc)
        report.status = "UNCERTAIN"
        report.llm_used = False
        report.llm_degraded = True
        report.degraded_reason = f"invalid_llm_output:{exc}"
        report.reason = "LLM 证据评估输出不合法，无法确认证据充分性"
        report.requirements = []
        report.claims = []
        report.conflicts = []
        report.unsupported_aspects = []
        report.input_missing = []

    # 最终再校验一次所有引用 ID（防止任何路径留下虚构引用）
    final_errors = validate_evidence_ids(report, set(report.evidence_ids))
    if final_errors:
        report.validation_errors.extend(final_errors)
        report.status = "UNCERTAIN"
        report.reason = "证据引用校验失败，状态降为 UNCERTAIN"
    report.timings_ms["total_ms"] = (time.perf_counter() - started) * 1000.0
    return report


__all__ = [
    "CLAIM_SUPPORT_STATUSES",
    "EVIDENCE_LLM_SYSTEM_PROMPT",
    "EVIDENCE_STATUSES",
    "EvidenceItem",
    "EvidenceReport",
    "MAX_EVIDENCE_ITEMS",
    "build_citations",
    "build_evidence_pack",
    "evaluate_evidence",
    "evidence_usable",
    "validate_evidence_ids",
]
