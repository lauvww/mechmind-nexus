"""机理智枢：学习资源生成 Agent（五类资源 + 结构校验 + 降级模板）。

生成链路：
``知识点 → BM25 检索 → 提示词 → LLM(JSON) → 结构校验 → (失败重试一次) → 落库``

两条硬性规则：
1. **引用必填**：``citations`` 来自真实检索候选，为空则直接拒绝生成；
2. **降级不伪装**：无可用 LLM 时用知识库原文汇编模板，``degraded=True``，
   ``content.notice`` 明确写明"AI 未配置，本内容由知识库原文汇编"。

结构校验失败（重试后仍失败）时资源以 ``status=draft`` 落库，并写
``validation_error``，供教师审核时看到失败原因。
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlmodel import Session, func, select

from app.models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePoint,
    LearningResource,
    QuizItem,
)
from app.models.resources import RESOURCE_TYPES
from app.models.user import utcnow
from app.services import gateway, retrieval
from app.services.agents.orchestrator import (
    RunContext,
    begin,
    finish_run,
    objective_lines,
)
from app.services.async_bridge import run_async
from app.services.trace import StepTimer
from app.services.validators import (
    ValidationFailure,
    extract_json,
    validate_resource,
)

logger = logging.getLogger(__name__)

# 每类资源的输出 schema 说明（以文本形式写进提示词，响应再用 pydantic 校验）
RESOURCE_SCHEMAS: dict[str, str] = {
    "doc": (
        '{"title": "标题", "summary": "一段摘要", '
        '"sections": [{"heading": "小节标题", "body": "小节正文（可含要点列表）"}]}'
    ),
    "mindmap": (
        '{"title": "根节点", "children": [{"title": "一级节点", "note": "可选说明", '
        '"children": [{"title": "二级节点", "children": []}]}]}'
    ),
    "quiz": (
        '{"title": "测验标题", "instructions": "作答说明", "questions": ['
        '{"stem": "题干", "question_type": "single_choice|multi_choice|true_false|short_answer", '
        '"options": ["A", "B", "C", "D"], "answer": "正确答案", '
        '"explanation": "解析（必须引用资料依据）", "difficulty": "easy|medium|hard", '
        '"rubric": ["主观题评分要点"]}]}'
    ),
    "reading": (
        '{"title": "阅读清单标题", "items": [{"title": "材料标题", "url": "可选链接", '
        '"why": "推荐理由", "source": "来源（必须是参考资料中的出处）"}]}'
    ),
    "animation": (
        '{"title": "动画标题", "scenes": [{"title": "场景标题", '
        '"description": "画面描述", "duration_seconds": 8, "narration": "旁白"}]}'
    ),
}

TYPE_LABELS = {
    "doc": "图文讲义",
    "mindmap": "思维导图",
    "quiz": "测验题",
    "reading": "拓展阅读清单",
    "animation": "教学动画脚本",
}

DEGRADED_NOTICE = "AI 未配置，本内容由知识库原文汇编"


# ---------------------------------------------------------------------------
# 检索与提示词
# ---------------------------------------------------------------------------


def query_from_point(point: KnowledgePoint) -> str:
    """用知识点标题、关键词与目标构造检索查询。

    刻意**不包含章节名**：章节名（如「模块二 连接与传动」）里的通用词
    （「传动」「连接」）会在整门课程的 BM25 里拉到带传动、蜗杆传动等无关分块，
    把真正对应的知识点挤出候选池。章节归属只用于组织展示，不参与检索。
    """
    parts = [point.title]
    parts.extend(point.objectives or [])
    parts.extend(point.keywords or [])
    return " ".join(part for part in parts if part)


def query_for_point(session: Session, point: KnowledgePoint, scope_ids: Optional[set[int]]) -> str:
    """构造检索查询；模块级知识点额外用所绑资料的标题做查询扩展。

    模块级知识点（``m6-1`` 等）只有一个概括性标题（「材料与热处理」），
    而它绑定的资料是英文的（MatEdU 系列）。中文标题的二元组在英文正文里
    一个也匹配不上，检索结果全为 0，于是被判定「无依据」而拒答。
    这里把所绑资料的标题并进查询，让 BM25 有可匹配的英文词。
    """
    base = query_from_point(point)
    if point.parent_code or not scope_ids:
        return base

    titles = session.exec(
        select(KnowledgeDocument.title).where(
            KnowledgeDocument.kp_id.in_(scope_ids),  # type: ignore[attr-defined]
            KnowledgeDocument.course_uuid == point.course_uuid,
        )
    ).all()
    # 只取前 3 个标题：查询越长，覆盖率分母越大，反而更容易被判成「无依据」。
    extra = " ".join(list(dict.fromkeys(title for title in titles if title))[:3])
    return f"{base} {extra}".strip()


def point_has_corpus(session: Session, point: KnowledgePoint, scope_ids: Optional[set[int]]) -> bool:
    """模块级知识点的整组兜底：范围内有足够资料即可生成。

    适用场景很窄：``m6-1 材料与热处理`` 这类模块级知识点只有一个概括标题，
    而它绑定的是英文资料（MatEdU 系列）。中文标题的二元组在英文正文里一个
    都匹配不上，加权覆盖率为 0，会被依据判定一律拒答。

    因此只对**模块级**（``parent_code`` 为空且**没有子节点**）放行；
    章级知识点（如 ``c1``，有 ``1-1``/``1-2`` 子节）不放行——它们有更具体的
    子节可用，不应该退回"整章随便抓"。

    早期实现只判断 ``parent_code``，章级知识点同样会被放行，
    实测 ``c1`` 在 ``has_evidence=False`` 时仍生成了资源。
    """
    if point.parent_code or not scope_ids:
        return False
    has_children = session.exec(
        select(KnowledgePoint.id).where(
            KnowledgePoint.course_uuid == point.course_uuid,
            KnowledgePoint.parent_code == point.code,
        )
    ).first()
    if has_children is not None:
        return False
    count = session.exec(
        select(func.count())
        .select_from(KnowledgeChunk)
        .where(
            KnowledgeChunk.course_uuid == point.course_uuid,
            KnowledgeChunk.kp_id.in_(scope_ids),  # type: ignore[attr-defined]
        )
    ).one()
    return bool(count)


def load_point(session: Session, kp_id: int) -> Optional[KnowledgePoint]:
    """按 id 取知识点。"""
    return session.get(KnowledgePoint, kp_id)


def related_point_ids(session: Session, point: KnowledgePoint) -> Optional[set[int]]:
    """返回与当前知识点同一父节点下的全部知识点 id，用于限定检索范围。

    - 节级知识点（有 ``parent_code``）：取同一章的全部知识点；
    - 章级知识点（无 ``parent_code``）：取以它为父的全部节；
    - 都没有时返回 ``None``，检索退回全课程。
    """
    codes = {point.code}
    if point.parent_code:
        # 资料是按章绑定的（document.kp_id = 章级知识点），所以检索范围必须
        # 同时包含章级父节点本身和它的全部子节点，否则范围内的分块为 0。
        codes.add(point.parent_code)
        siblings = session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_uuid == point.course_uuid,
                KnowledgePoint.parent_code == point.parent_code,
            )
        ).all()
        codes.update(sibling.code for sibling in siblings)
    else:
        children = session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_uuid == point.course_uuid,
                KnowledgePoint.parent_code == point.code,
            )
        ).all()
        codes.update(child.code for child in children)
        # 模块级知识点（m5-1 等）没有子节点，但它自己就绑着整组资料，
        # 因此范围至少包含它自己，不能返回 None 退回全课程检索。
        if not children:
            return {int(point.id)} if point.id is not None else None

    if not codes:
        return None
    rows = session.exec(
        select(KnowledgePoint).where(
            KnowledgePoint.course_uuid == point.course_uuid,
            KnowledgePoint.code.in_(codes),  # type: ignore[attr-defined]
        )
    ).all()
    ids = {int(row.id) for row in rows if row.id is not None}
    return ids or None


def build_prompt(
    point: KnowledgePoint, resource_type: str, context: str, profile_hint: str
) -> list[dict[str, str]]:
    """构造资源生成的系统/用户提示词。"""
    system = (
        "你是一名严谨的工程教育教学设计师，负责为职业院校《机械原理/机器人技术》课程"
        "编写学习资源。必须遵守：\n"
        "1) 只使用【参考资料】中的事实、术语与数据，不得引入资料之外的内容；\n"
        "2) 每个结论都要能在参考资料中找到依据；\n"
        "3) 只输出一个 JSON 对象，不要输出 Markdown 代码块或任何解释文字。\n"
        f"目标资源类型：{TYPE_LABELS.get(resource_type, resource_type)}\n"
        f"JSON 结构：{RESOURCE_SCHEMAS[resource_type]}"
    )
    user = (
        f"【知识点】{point.code} {point.title}\n"
        f"【所属章节】{point.chapter}\n"
        f"【学习目标】\n{objective_lines(point.objectives)}\n"
        f"【学习者画像】\n{profile_hint}\n\n"
        f"【参考资料】\n{context}\n\n"
        f"请生成一份{TYPE_LABELS.get(resource_type, resource_type)}，"
        "内容必须覆盖该知识点的学习目标，并严格返回上述 JSON 结构。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


# ---------------------------------------------------------------------------
# 降级模板：全部由知识库原文汇编
# ---------------------------------------------------------------------------


def first_sentence(text: str, limit: int = 160) -> str:
    """取一段文本的首句/首段，用于标题或提纲。

    会先去掉 Markdown 标记（标题井号、图片、链接、加粗），否则生成的小标题
    会出现「## 10-2 …」「![某车用变速箱](https://…)」这种对读者无意义的串。
    """
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)  # 图片
    cleaned = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cleaned)  # 链接只留文字
    cleaned = re.sub(r"^#{1,6}\s*", "", cleaned, flags=re.MULTILINE)  # 标题井号
    cleaned = re.sub(r"[*_`>]+", "", cleaned)  # 加粗/斜体/引用/代码
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    match = re.split(r"(?<=[。！？.!?])\s*", cleaned, maxsplit=1)
    first = match[0] if match else cleaned
    return first[:limit]


_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
# 噪声行：纯序号、纯标点、纯字母数字、OCR 残片（如 "."、"3."、"@ # $")
_NOISE_LINE = re.compile(r"^[\s\d.．、,，;；:：()（）\[\]【】<>《》@#$%^&*+=~|/\\\-_—]{0,8}$")


def meaningful_title(text: str, fallback: str = "", limit: int = 24) -> str:
    """从分块里挑一句能当标题的话。

    降级模板不能直接拿首句当标题：分块开头常常是 Markdown 标题行、纯序号、
    OCR 残片（实测出现过「.」「3.」「@ #」），或者半句被切断的句子。
    规则：逐行扫描，取第一行满足「去掉标记后 ≥6 个汉字」的内容；
    都不满足时回退到调用方给的 fallback（通常是知识点标题）。
    """
    for raw in (text or "").splitlines():
        line = first_sentence(raw, limit * 3)
        if not line:
            continue
        if len(_CJK_CHAR.findall(line)) < 6:
            continue
        if _NOISE_LINE.match(line):
            continue
        return line[:limit]
    return fallback or ""


def build_degraded_content(
    resource_type: str, point: KnowledgePoint, candidates: list[retrieval.Candidate]
) -> dict:
    """无 LLM 时的确定性模板：只做摘录与结构化，不生成任何新事实。"""
    excerpts = [candidate.text.strip() for candidate in candidates if candidate.text.strip()]
    titles = [candidate.title for candidate in candidates]

    if resource_type == "doc":
        sections = [
            {
                "heading": f"{index}. {meaningful_title(text, point.title, 40)}",
                "body": text,
            }
            for index, (text, title) in enumerate(zip(excerpts, titles), start=1)
        ]
        return {
            "title": f"{point.title}（原文汇编）",
            "summary": f"按知识库原文整理的{point.title}学习材料，共 {len(sections)} 节。",
            "sections": sections,
            "degraded": True,
            "notice": DEGRADED_NOTICE,
        }

    if resource_type == "mindmap":
        return {
            "title": point.title,
            "children": [
                {
                    "title": meaningful_title(text, f"要点 {index}", 24),
                    "note": text[:300],
                    "children": [],
                }
                for index, text in enumerate(excerpts, start=1)
            ],
            "degraded": True,
            "notice": DEGRADED_NOTICE,
        }

    if resource_type == "quiz":
        questions = []
        for index, text in enumerate(excerpts[:5], start=1):
            topic = meaningful_title(text, point.title, 40)
            questions.append(
                {
                    "stem": f"请依据课程资料，说明「{topic}」的主要内容。",
                    "question_type": "short_answer",
                    "options": [],
                    "answer": text[:600],
                    "explanation": f"答案直接摘自知识库资料《{titles[index - 1]}》原文。",
                    "difficulty": point.difficulty or "medium",
                    "rubric": ["覆盖原文关键术语", "表述与原文一致"],
                }
            )
        # 题库规则要求 ≥3 题：资料分块不足 3 条时，追加一道"综合复述"题，
        # 答案仍是原文拼接，不引入任何资料外内容。
        if len(questions) < 3 and excerpts:
            questions.append(
                {
                    "stem": f"请综合本知识点的资料，完整复述「{point.title}」的要点。",
                    "question_type": "short_answer",
                    "options": [],
                    "answer": "\n".join(excerpts)[:800],
                    "explanation": "答案为本知识点全部知识库资料的原文拼接。",
                    "difficulty": point.difficulty or "medium",
                    "rubric": [f"覆盖资料：《{title}》" for title in dict.fromkeys(titles)],
                }
            )
        return {
            "title": f"{point.title}·原文复述测验",
            "instructions": "本题组由知识库原文直接生成，用于检查对原文要点的掌握程度。",
            "questions": questions,
            "degraded": True,
            "notice": DEGRADED_NOTICE,
        }

    if resource_type == "reading":
        # 按**分块**而不是按去重后的文档标题生成条目：
        # 一个知识点通常只命中一两份资料，按标题去重后只有 1 条，
        # 会被校验规则（≥2 条）判为不合格，导致"该知识点资料不足"的假拒答。
        # 按分块列出，读者能看到具体段落，也满足条目数要求。
        items = [
            {
                "title": f"{title} · 第 {index} 段",
                "url": "",
                "why": (meaningful_title(text, f"与「{point.title}」直接相关的原文段落", 80)),
                "source": f"知识库资料：{title}",
            }
            for index, (text, title) in enumerate(zip(excerpts, titles), start=1)
        ]
        return {
            "title": f"{point.title}·延伸阅读（知识库原文）",
            "items": items,
            "degraded": True,
            "notice": DEGRADED_NOTICE,
        }

    # animation
    scenes = [
        {
            "title": f"场景 {index}：{meaningful_title(text, point.title, 24)}",
            "description": text[:400],
            "duration_seconds": 8,
            "narration": first_sentence(text, 120) or point.title,
        }
        for index, text in enumerate(excerpts[:5], start=1)
    ]
    return {
        "title": f"{point.title}·分镜脚本（原文汇编）",
        "scenes": scenes,
        "degraded": True,
        "notice": DEGRADED_NOTICE,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _insert_quiz_items(
    session: Session,
    *,
    resource: LearningResource,
    content: dict,
) -> None:
    """把测验题写入题库表，供后续批改按 id 取答案。"""
    for question in content.get("questions", []):
        session.add(
            QuizItem(
                resource_id=resource.id,
                kp_id=resource.kp_id,
                question_type=question.get("question_type", "single_choice"),
                stem=question.get("stem", ""),
                options=question.get("options", []),
                answer=question.get("answer", ""),
                explanation=question.get("explanation", ""),
                difficulty=question.get("difficulty", "medium"),
                rubric=question.get("rubric", []),
                created_at=utcnow(),
            )
        )


def _resource_payload(resource: LearningResource) -> dict:
    """资源的对外结构。"""
    return {
        "id": resource.id,
        "course_uuid": resource.course_uuid,
        "kp_id": resource.kp_id,
        "owner_user_id": resource.owner_user_id,
        "resource_type": resource.resource_type,
        "title": resource.title,
        "content": resource.content,
        "citations": resource.citations,
        "status": resource.status,
        "degraded": resource.degraded,
        "validation_error": resource.validation_error,
        "agent_run_id": resource.agent_run_id,
        "created_at": resource.created_at.isoformat() if resource.created_at else None,
    }


def run_resource_generation(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    kp_id: int,
    resource_type: str,
    profile_hint: str = "",
    queue=None,
) -> dict:
    """生成一份学习资源并落库。

    返回：``{"resource": {...}, "degraded": bool, "citations": [...], "run_id": int, "trace": [...]}``
    知识库无依据时返回 ``{"refused": True, "reason": ...}`` 且不落库。
    """
    if resource_type not in RESOURCE_TYPES:
        raise ValueError(f"不支持的资源类型：{resource_type}")

    point = load_point(session, kp_id)
    if point is None:
        raise ValueError("知识点不存在")
    if point.course_uuid != course_uuid:
        raise ValueError("知识点不属于该课程")

    ctx: RunContext = begin(
        session,
        user_id=user_id,
        agent_type="resource",
        course_uuid=course_uuid,
        input_payload={"kp_id": kp_id, "resource_type": resource_type},
        queue=queue,
    )

    try:
        timer = StepTimer()
        scope_ids = related_point_ids(session, point)
        candidates = retrieval.search(
            session,
            course_uuid,
            query_for_point(session, point, scope_ids),
            top_k=6,
            scope_kp_ids=scope_ids,
        )
        context, citations = retrieval.build_context(candidates)
        ctx.trace.emit_sync(
            "retrieval",
            f"检索到 {len(candidates)} 条资料，命中 {len(citations)} 条引用",
            step_ms=timer.ms(),
        )
        # 依据判定：正常走词面命中；模块级知识点若整组绑定了已索引资料，
        # 则「范围内有分块」即可生成（内容仍是原文摘录，不引入新事实）。
        if not retrieval.has_evidence(candidates) and not point_has_corpus(
            session, point, scope_ids
        ):
            ctx.trace.emit_sync("refusal", "知识库中没有足够依据，拒绝生成资源")
            result = {
                "refused": True,
                "reason": "知识库中没有与该知识点相关的资料，请先上传资料并建立索引",
                "degraded": False,
                "citations": [],
                "run_id": ctx.run_id,
                "trace": ctx.trace.events,
            }
            finish_run(
                session,
                ctx.run,
                status="refused",
                output={"refused": True, "reason": result["reason"]},
                trace=ctx.trace.events,
                error="知识库无依据",
            )
            return result

        prompt = build_prompt(point, resource_type, context, profile_hint or "（未提供画像）")
        timer = StepTimer()
        ctx.trace.emit_sync("llm_call", f"生成{TYPE_LABELS[resource_type]}", run_id=ctx.run_id)
        llm_result = run_async(
            gateway.generate(
                session,
                user_id=user_id,
                messages=prompt,
                model_tier="standard",
                json_schema={"type": "object"},
                agent_run=ctx.run,
            )
        )

        degraded = llm_result.degraded
        validation_error: Optional[str] = None
        content: Optional[dict] = None
        title = f"{point.title}·{TYPE_LABELS[resource_type]}"

        if llm_result.degraded:
            content = build_degraded_content(resource_type, point, candidates)
            ctx.trace.emit_sync(
                "degraded",
                f"LLM 不可用，改用知识库原文汇编：{llm_result.reason}",
                step_ms=timer.ms(),
            )
        else:
            try:
                content = validate_resource(resource_type, extract_json(llm_result.text))
            except ValidationFailure as first_error:
                ctx.trace.emit_sync(
                    "validation",
                    f"结构校验失败，重试一次：{first_error.reason}",
                    step_ms=timer.ms(),
                )
                retry = run_async(
                    gateway.generate(
                        session,
                        user_id=user_id,
                        messages=prompt
                        + [
                            {
                                "role": "user",
                                "content": (
                                    f"上一次输出不符合结构要求：{first_error.reason}。"
                                    "请严格按约定的 JSON 结构重新输出，不要包含解释文字。"
                                ),
                            }
                        ],
                        model_tier="standard",
                        json_schema={"type": "object"},
                        agent_run=ctx.run,
                    )
                )
                if retry.degraded:
                    degraded = True
                    content = build_degraded_content(resource_type, point, candidates)
                    ctx.trace.emit_sync(
                        "degraded", f"重试失败，降级为原文汇编：{retry.reason}", step_ms=timer.ms()
                    )
                else:
                    try:
                        content = validate_resource(resource_type, extract_json(retry.text))
                    except ValidationFailure as second_error:
                        validation_error = second_error.reason
                        # 保底：仍以草稿保存失败内容，供教师参考，但绝不标记为合格
                        try:
                            content = extract_json(retry.text)
                        except ValidationFailure:
                            content = {"raw": retry.text[:4000]}
                        ctx.trace.emit_sync(
                            "validation", f"重试仍不合格：{validation_error}", step_ms=timer.ms()
                        )

        if content is None:  # pragma: no cover - 逻辑兜底
            raise RuntimeError("资源内容为空")

        # 降级模板同样要过结构校验：早期版本不校验，候选为空时会落库
        # 一份 sections=[] / questions=[] 的空资源，却标记 succeeded。
        if degraded:
            try:
                content = validate_resource(resource_type, content)
            except ValidationFailure as degraded_error:
                ctx.trace.emit_sync("refusal", "降级内容结构不完整，拒绝生成")
                finish_run(
                    session,
                    ctx.run,
                    status="refused",
                    trace=ctx.trace.events,
                    error="知识库内容不足以汇编该资源",
                )
                return {
                    "refused": True,
                    "reason": "知识库中该知识点的资料不足以汇编出完整资源",
                    "degraded": True,
                    "detail": degraded_error.reason,
                }

        # 结构校验两次都失败时，不能把非法内容当作成功产物落库。
        # 早期版本只记 validation_error 字段，status 仍是 succeeded，
        # 审核页会把"结构非法但状态成功"的资源当成 AI 正常产出。
        if validation_error:
            degraded = True

        if content.get("title"):
            title = str(content["title"])[:500]
        content.setdefault("notice", DEGRADED_NOTICE if degraded else "")

        resource = LearningResource(
            course_uuid=course_uuid,
            kp_id=kp_id,
            owner_user_id=user_id,
            resource_type=resource_type,
            title=title,
            content=content,
            citations=citations,
            # 教师审核前一律 draft；只有 POST /resources/{id}/review 能改成 approved，
            # 避免 AI 产物未经审核就进入学习路径。
            status="draft",
            degraded=degraded,
            validation_error=validation_error,
            agent_run_id=ctx.run_id,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        session.add(resource)
        session.commit()
        session.refresh(resource)

        if resource_type == "quiz" and not validation_error:
            _insert_quiz_items(session, resource=resource, content=content)
            session.commit()

        status = "degraded" if degraded else "succeeded"
        output = {
            "resource_id": resource.id,
            "resource_type": resource_type,
            "title": resource.title,
            "status": resource.status,
            "degraded": degraded,
            "validation_error": validation_error,
            "citations": citations,
        }
        ctx.trace.emit_sync("agent_end", "资源生成完成", resource_id=resource.id)
        finish_run(
            session,
            ctx.run,
            status=status,
            output=output,
            citations=citations,
            trace=ctx.trace.events,
            error=validation_error,
        )

        return {
            "resource": _resource_payload(resource),
            "refused": False,
            "degraded": degraded,
            "citations": citations,
            "run_id": ctx.run_id,
            "trace": ctx.trace.events,
        }
    except Exception as exc:  # pragma: no cover - 兜底
        logger.exception("资源 Agent 执行失败")
        ctx.trace.emit_sync("error", f"资源生成失败：{exc}")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        raise


__all__ = [
    "DEGRADED_NOTICE",
    "RESOURCE_SCHEMAS",
    "TYPE_LABELS",
    "build_degraded_content",
    "build_prompt",
    "query_from_point",
    "run_resource_generation",
]
