"""机理智枢：批改与掌握度评估 Agent。

批改规则：
- **客观题**（单选/多选/判断）：按题库答案精确比对，多选题要求集合完全一致，
  判断题做 true/false 归一化；
- **主观题**（简答）：调用 LLM 按 ``rubric`` 评分，返回 ``score_ratio`` 与
  命中/缺失要点；LLM 不可用时降级为"关键词覆盖率"评分（明确标记 degraded）。

掌握度更新使用**指数滑动平均（EMA）**：

    mastery_new = (1 - α) * mastery_old + α * score

α 取 0.4：单次测验不足以断言掌握程度，但也不至于迟迟不更新。
首次作答直接取本次得分。
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import text
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    Course,
    KnowledgePoint,
    LearningResource,
    MasteryRecord,
    QuizAttempt,
    QuizItem,
)
from app.models.user import utcnow
from app.services.llm import gateway
from app.services.agents.runtime import RunContext, begin, dumps, finish_run
from app.services.llm.async_bridge import run_async
from app.services.agents.runtime import StepTimer
from app.services.agents.validators import ValidationFailure, extract_json, validate_grading

logger = logging.getLogger(__name__)

# 掌握度滑动平均系数
EMA_ALPHA = 0.4
# 主观题降级评分：题目关键词在作答中的覆盖率阈值
KEYWORD_MATCH_MIN = 0.5
# 掌握度低于该值的知识点作为"薄弱点"返回
WEAK_THRESHOLD = 0.6

GRADING_SYSTEM_PROMPT = (
    "你是一名严谨、公正的机械类专业教学评测专家，"
    "具备机械工程及相关工程技术领域的专业知识和教学评价经验，"
    "熟悉机械设计、机械原理、工程力学、机械制造、材料科学、"
    "模具技术、汽车工程、机械控制及机器人技术等相关领域。\n"

    "请依据题目、参考答案和评分要点（rubric），"
    "对学生的简答进行客观评价，并给出合理分数和针对性反馈。\n"

    "只输出符合以下结构的 JSON，不得输出其他文字：\n"
    '{"score_ratio": 0.0, "matched_points": ["命中的要点"], '
    '"missing_points": ["缺失的要点"], "feedback": "针对性反馈"}\n'

    "评分规则：\n"
    "1. 内容正确：依据专业概念、基本原理和技术事实判断答案，不以关键词是否完全一致作为评分依据。\n"
    "2. 要点覆盖：按照 rubric 逐项评价，完整覆盖且表述正确的要点得相应分数，"
    "部分正确或解释不完整的内容给予合理部分分数。\n"
    "3. 专业准确：关注专业术语、公式、符号、单位及技术逻辑的准确性。"
    "存在实质性错误的对应要点不得分。\n"
    "4. 评分公正：学生采用不同但含义正确的表达方式，应视为有效答案；"
    "不得因表达顺序、措辞差异或非关键性语言问题随意扣分。\n"
    "5. 错误处理：答非所问、核心概念错误或编造关键专业知识的，"
    "根据错误程度扣分；完全无关或没有有效作答时记 0 分。\n"
    "6. 评分依据：matched_points 只记录学生实际正确覆盖的要点，"
    "missing_points 只记录未覆盖或存在实质性错误的要点，不得虚构学生的作答内容。\n"
    "7. 反馈要求：简明指出答题中的正确之处、主要遗漏或错误，以及必要的改进方向。\n"
    "8. 分数范围：score_ratio 必须为 0~1 之间的数值，"
    "根据实际要点覆盖和正确程度确定，不得随意给分。\n"
    "9. 信息不足：评分要点或参考答案无法支持可靠判断时，不得自行编造评分标准。"
)

_TRUE_WORDS = {"true", "t", "对", "正确", "是", "yes", "y", "1"}
_FALSE_WORDS = {"false", "f", "错", "错误", "否", "no", "n", "0"}


def normalize_answer(value: str) -> str:
    """答案归一化：去空白、转小写、去常见标点，便于客观题比对。"""
    if value is None:
        return ""
    text = str(value).strip().lower()
    text = re.sub(r"[\s。，,.;；:：、\"'“”‘’()（）\[\]【】]", "", text)
    return text


def _option_key(value: str, options: list[str]) -> str:
    """把 ``A`` / ``选项原文`` 统一成"选项内容"形式，便于比对。"""
    raw = normalize_answer(value)
    if not raw:
        return ""
    if len(raw) == 1 and raw.isalpha() and options:
        index = ord(raw) - ord("a")
        if 0 <= index < len(options):
            return normalize_answer(options[index])
    return raw


def grade_objective(item: QuizItem, answer: str) -> tuple[bool, str]:
    """客观题判定，返回 ``(是否正确, 反馈)``。"""
    expected = item.answer or ""
    if item.question_type == "true_false":
        given = normalize_answer(answer)
        truth = normalize_answer(expected)
        if given not in _TRUE_WORDS and given not in _FALSE_WORDS:
            return False, f"答案「{answer}」不是有效判断值"
        correct = (given in _TRUE_WORDS) == (truth in _TRUE_WORDS)
        return correct, "判断正确" if correct else f"正确答案是「{expected}」"

    if item.question_type == "multi_choice":
        given = {
            _option_key(part, item.options or [])
            for part in re.split(r"[,，、;；\s]+", answer or "")
            if part.strip()
        }
        truth = {
            _option_key(part, item.options or [])
            for part in re.split(r"[,，、;；\s]+", expected)
            if part.strip()
        }
        correct = bool(given) and given == truth
        return correct, "选择正确" if correct else f"正确答案是「{expected}」"

    given = _option_key(answer, item.options or [])
    truth = _option_key(expected, item.options or [])
    correct = bool(given) and given == truth
    return correct, "选择正确" if correct else f"正确答案是「{expected}」"


def keyword_overlap(answer: str, item: QuizItem) -> float:
    """降级评分：用 rubric/答案中的关键词覆盖率近似主观题得分。"""
    text = normalize_answer(answer)
    if not text:
        return 0.0
    keywords: list[str] = []
    for point in item.rubric or []:
        keywords.extend(word for word in re.split(r"[、,，;；\s]+", str(point)) if len(word) >= 2)
    for word in re.split(r"[、,，;；。\s]+", item.answer or ""):
        if len(word) >= 2:
            keywords.append(word)
    if not keywords:
        # 没有 rubric 也没有参考答案时无法客观评分。
        # 旧逻辑对任何 ≥10 字的作答一律给 0.6（恰好等于"薄弱阈值"），
        # 导致"我不知道我不知道我不知道"也能及格，掌握度被系统性抬高。
        # 现在给很低的保底分并标记为降级，避免污染掌握度。
        return 0.0 if len(text) < 10 else 0.3
    hits = sum(1 for word in set(keywords) if normalize_answer(word) in text)
    return min(1.0, hits / max(1, len(set(keywords))) * 1.5)


def grade_subjective(
    session: Session,
    *,
    user_id: int,
    item: QuizItem,
    answer: str,
    ctx: RunContext,
) -> tuple[float, dict, bool]:
    """主观题批改，返回 ``(得分比例, 批改明细, 是否降级)``。"""
    prompt = [
        {"role": "system", "content": GRADING_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"【题目】{item.stem}\n"
                f"【参考答案】{item.answer}\n"
                f"【评分要点】{dumps(item.rubric or [])}\n"
                f"【学生作答】{answer}"
            ),
        },
    ]
    result = run_async(
        gateway.generate(
            session,
            user_id=user_id,
            messages=prompt,
            model_tier="standard",
            json_schema={"type": "object"},
            agent_run=ctx.run,
            temperature=0.0,
        )
    )
    if result.degraded:
        ratio = keyword_overlap(answer, item)
        return (
            ratio,
            {
                "matched_points": [],
                "missing_points": item.rubric or [],
                "feedback": f"按要点关键词覆盖率估算得分（覆盖率 {ratio:.0%}）。",
            },
            True,
        )

    try:
        graded = validate_grading(extract_json(result.text))
    except ValidationFailure as first_error:
        ctx.trace.emit_sync("validation", f"批改 JSON 校验失败，重试一次：{first_error.reason}")
        retry = run_async(
            gateway.generate(
                session,
                user_id=user_id,
                messages=prompt
                + [{"role": "user", "content": "请只输出约定的 JSON 对象，score_ratio 取 0~1。"}],
                model_tier="standard",
                json_schema={"type": "object"},
                agent_run=ctx.run,
                temperature=0.0,
            )
        )
        if retry.degraded:
            ratio = keyword_overlap(answer, item)
            return (
                ratio,
                {
                    "matched_points": [],
                    "missing_points": item.rubric or [],
                    "feedback": "批改重试失败，已按关键词覆盖率估算得分。",
                },
                True,
            )
        try:
            graded = validate_grading(extract_json(retry.text))
        except ValidationFailure:
            ratio = keyword_overlap(answer, item)
            return (
                ratio,
                {
                    "matched_points": [],
                    "missing_points": item.rubric or [],
                    "feedback": "批改输出结构不合法，已按关键词覆盖率估算得分。",
                },
                True,
            )

    return graded.score_ratio, {
        "matched_points": graded.matched_points,
        "missing_points": graded.missing_points,
        "feedback": graded.feedback,
    }, False


_MASTERY_UPSERT_SQL = text(
    """
    INSERT INTO mm_mastery_record
        (user_id, kp_id, mastery, attempts, last_score, updated_at)
    VALUES
        (:user_id, :kp_id, :score, 1, :score, :now)
    ON CONFLICT(user_id, kp_id) DO UPDATE SET
        mastery = round(
            (1.0 - :alpha) * mm_mastery_record.mastery + :alpha * excluded.mastery,
            4
        ),
        attempts = mm_mastery_record.attempts + 1,
        last_score = excluded.last_score,
        updated_at = excluded.updated_at
    RETURNING mastery, attempts, last_score
    """
)


def apply_mastery_score(
    session: Session, *, user_id: int, kp_id: int, score: float
) -> dict:
    """原子更新掌握度并返回本次变化。

    SQLite 的 ``INSERT ... ON CONFLICT DO UPDATE`` 在同一条语句里完成
    "首次插入 / 后续 EMA 累加"，两个并发请求不会互相覆盖 attempts，
    首次并发插入也不会撞唯一约束。``before`` 取本语句执行前读到的值。
    """
    safe_score = round(max(0.0, min(1.0, float(score))), 4)
    existing = session.exec(
        select(MasteryRecord).where(
            MasteryRecord.user_id == user_id, MasteryRecord.kp_id == kp_id
        )
    ).first()
    before = float(existing.mastery) if existing is not None else 0.0
    now = utcnow()
    row = session.execute(
        _MASTERY_UPSERT_SQL,
        {
            "user_id": user_id,
            "kp_id": kp_id,
            "score": safe_score,
            "alpha": EMA_ALPHA,
            "now": now.isoformat(" "),
        },
    ).one()
    return {
        "kp_id": kp_id,
        "kp_code": "",
        "kp_title": "",
        "before": round(before, 4),
        "after": round(float(row[0]), 4),
        "attempts": int(row[1]),
        "last_score": round(float(row[2]), 4),
    }


def run_assessment(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    resource_id: Optional[int],
    answers: list[dict],
    queue=None,
    allow_unapproved: bool = True,
) -> dict:
    """批改一次作答并更新掌握度。

    ``answers`` 形如 ``[{"quiz_item_id": 1, "answer": "A"}, ...]``。
    返回逐题结果、总分、掌握度变化与薄弱知识点。
    """
    ctx: RunContext = begin(
        session,
        user_id=user_id,
        agent_type="assess",
        course_uuid=course_uuid,
        input_payload={"resource_id": resource_id, "answers": answers},
        queue=queue,
    )
    try:
        timer = StepTimer()
        if resource_id is not None:
            resource = session.get(LearningResource, resource_id)
            if resource is None:
                finish_run(
                    session, ctx.run, status="failed", trace=ctx.trace.events, error="资源不存在"
                )
                return {
                    "error": "资源不存在",
                    "run_id": ctx.run_id,
                    "trace": ctx.trace.events,
                }

        # 必须限定题目范围在本课程内。
        # 题目在本课程下刷作答与掌握度。QuizItem 本身没有 course_uuid，
        # 通过所属资源间接限定。
        resource_query = select(LearningResource).where(
            LearningResource.course_uuid == course_uuid,
            LearningResource.resource_type == "quiz",
        )
        if not allow_unapproved:
            # 未指定资源时也必须把范围限制在已审核测验，否则学生可借提交接口
            # 拿到草稿测验的答案与解析（详情接口是 403，提交接口却 200）。
            resource_query = resource_query.where(LearningResource.status == "approved")
        course_resource_ids = [
            int(row.id)
            for row in session.exec(resource_query).all()
            if row.id is not None
        ]
        if resource_id is not None:
            if resource_id not in course_resource_ids:
                finish_run(
                    session,
                    ctx.run,
                    status="refused",
                    trace=ctx.trace.events,
                    error="资源不属于该课程",
                )
                return {
                    "attempt_id": None,
                    "refused": True,
                    "reason": "该测验不属于当前课程",
                    "trace": ctx.trace.events,
                }
            course_resource_ids = [resource_id]

        items = (
            list(
                session.exec(
                    select(QuizItem).where(
                        QuizItem.resource_id.in_(course_resource_ids)  # type: ignore[attr-defined]
                    )
                ).all()
            )
            if course_resource_ids
            else []
        )
        item_map = {int(item.id): item for item in items if item.id is not None}

        ctx.trace.emit_sync(
            "retrieval",
            f"加载 {len(item_map)} 道题目，收到 {len(answers)} 份作答",
            step_ms=timer.ms(),
        )
        if not item_map:
            finish_run(
                session,
                ctx.run,
                status="failed",
                trace=ctx.trace.events,
                error="没有可批改的题目",
            )
            return {
                "error": "该资源下没有题目，无法批改",
                "run_id": ctx.run_id,
                "trace": ctx.trace.events,
            }

        details: list[dict] = []
        total_score = 0.0
        graded_count = 0
        degraded_count = 0
        kp_scores: dict[int, list[float]] = {}

        seen_items: set[int] = set()
        for answer in answers:
            item_id = int(answer.get("quiz_item_id") or 0)
            if item_id in seen_items:
                # 兜底：绕过 API 直接调服务时也不重复计分
                continue
            seen_items.add(item_id)
            item = item_map.get(item_id)
            if item is None:
                details.append(
                    {
                        "quiz_item_id": item_id,
                        "correct": False,
                        "score": 0.0,
                        "feedback": "题目不存在或不属于本资源",
                    }
                )
                continue
            given = str(answer.get("answer") or "")
            graded_count += 1
            item_degraded = False
            if item.question_type == "short_answer":
                ratio, grading, item_degraded = grade_subjective(
                    session, user_id=user_id, item=item, answer=given, ctx=ctx
                )
                correct = ratio >= KEYWORD_MATCH_MIN
            else:
                correct, feedback = grade_objective(item, given)
                ratio = 1.0 if correct else 0.0
                grading = {"matched_points": [], "missing_points": [], "feedback": feedback}
            if item_degraded:
                degraded_count += 1
            total_score += ratio
            if item.kp_id is not None:
                kp_scores.setdefault(int(item.kp_id), []).append(ratio)
            details.append(
                {
                    "quiz_item_id": item.id,
                    "kp_id": item.kp_id,
                    "question_type": item.question_type,
                    "answer": given,
                    "correct": bool(correct),
                    "score": round(ratio, 4),
                    "explanation": item.explanation,
                    **grading,
                    "degraded": item_degraded,
                }
            )

        # 分母必须是"本次应答题数"，而不是"实际批改了几题"。
        # 旧写法下，5 道题只提交 1 道且答对，就记 100 分。
        # 指定测验时，分母是该测验的全部题目；课程范围提交时，分母是本次
        # 实际提交的题目数，避免“提交 2 题却被全课程 5 题摊薄”的语义漂移。
        expected_count = (
            len(items) if resource_id is not None else len(seen_items & set(item_map))
        ) or 1
        overall = min(1.0, total_score / expected_count)
        if graded_count < expected_count:
            ctx.trace.emit_sync(
                "validation",
                f"本次只提交 {graded_count}/{expected_count} 题，未作答按 0 分计入",
            )
        ctx.trace.emit_sync(
            "validation",
            f"批改完成：{graded_count} 题，得分 {total_score:.2f}/{expected_count}",
        )

        # 更新掌握度（按知识点聚合本次得分）。先读 before 仅用于返回展示；
        # 写入用原子 upsert，两个并发批改不会丢 attempts。
        mastery_changes: list[dict] = []
        for kp_id, scores in kp_scores.items():
            score = sum(scores) / len(scores)
            mastery_changes.append(
                apply_mastery_score(
                    session, user_id=user_id, kp_id=kp_id, score=score
                )
            )

        # 掌握度与作答记录必须同一个事务：先提交掌握度、再插 attempt 的写法
        # 在第二步失败时会留下"掌握度涨了但没有作答记录"的脏数据。
        # 掌握度变化表要显示知识点名称，不能把内部 id 直接给用户。
        point_rows = session.exec(
            select(KnowledgePoint).where(KnowledgePoint.id.in_([c["kp_id"] for c in mastery_changes]))  # type: ignore[attr-defined]
        ).all()
        point_titles = {int(row.id): (row.code, row.title) for row in point_rows if row.id}
        for change in mastery_changes:
            code, title = point_titles.get(int(change["kp_id"]), ("", ""))
            change["kp_code"] = code
            change["kp_title"] = title

        weak_kp_ids = [
            change["kp_id"] for change in mastery_changes if change["after"] < WEAK_THRESHOLD
        ]
        titles: dict[int, str] = {}
        if weak_kp_ids:
            rows = session.exec(
                select(KnowledgePoint).where(KnowledgePoint.id.in_(weak_kp_ids))  # type: ignore[attr-defined]
            ).all()
            titles = {int(row.id): f"{row.code} {row.title}".strip() for row in rows if row.id}

        attempt = QuizAttempt(
            user_id=user_id,
            course_uuid=course_uuid,
            resource_id=resource_id,
            score=round(overall, 4),
            total=expected_count,
            correct=sum(1 for detail in details if detail.get("correct")),
            details=details,
            weak_kp_ids=weak_kp_ids,
            degraded=degraded_count > 0,
            agent_run_id=ctx.run_id,
            created_at=utcnow(),
        )
        session.add(attempt)
        # 先 flush 拿到 attempt.id，供错题本记录关联原始作答；仍在同一事务内提交，
        # 作答记录、掌握度与错题本不会出现部分写入。
        session.flush()
        from app.services.learning import wrong_questions

        affected_wrong_ids = wrong_questions.record_attempt(session, attempt)
        session.commit()
        session.refresh(attempt)

        ctx.trace.emit_sync("agent_end", "批改与掌握度更新完成", attempt_id=attempt.id)
        output = {
            "attempt_id": attempt.id,
            "score": attempt.score,
            "total": attempt.total,
            "correct": attempt.correct,
            "details": details,
            "mastery": mastery_changes,
            "weak_knowledge_points": [
                {"kp_id": kp_id, "title": titles.get(kp_id, "")} for kp_id in weak_kp_ids
            ],
            "wrong_question_ids": affected_wrong_ids,
            "degraded": attempt.degraded,
        }
        finish_run(
            session,
            ctx.run,
            status="degraded" if attempt.degraded else "succeeded",
            output=output,
            trace=ctx.trace.events,
        )
        return {**output, "run_id": ctx.run_id, "trace": ctx.trace.events}
    except Exception as exc:  # pragma: no cover
        logger.exception("批改 Agent 执行失败")
        ctx.trace.emit_sync("error", f"批改失败：{exc}")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        raise


def list_mastery(
    session: Session, *, user_id: int, course_uuid: Optional[str] = None
) -> list[dict]:
    """返回用户掌握度记录（含知识点标题与薄弱标记）。

    ``course_uuid`` 用于按课程过滤：掌握度表只有 kp_id，不按课程过滤时
    课程 A 的测评页会显示课程 B 的薄弱点（实测两门课的知识点混在一起）。
    """
    records = list(
        session.exec(select(MasteryRecord).where(MasteryRecord.user_id == user_id)).all()
    )
    if not records:
        return []
    kp_ids = [record.kp_id for record in records]
    statement = select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids))  # type: ignore[attr-defined]
    if course_uuid:
        course = session.exec(
            select(Course).where(Course.course_uuid == course_uuid)
        ).first()
        statement = statement.where(
            KnowledgePoint.course_id == int(course.id if course and course.id else 0)
        )
    points = session.exec(statement).all()
    point_map = {int(point.id): point for point in points if point.id is not None}
    if course_uuid:
        # 课程过滤必须作用在 records 上，而不是只作用于标题查询：
        # 否则别的课程的掌握度仍会以空标题混进本课程的薄弱点列表。
        records = [record for record in records if record.kp_id in point_map]
    return [
        {
            "kp_id": record.kp_id,
            "kp_code": point_map[record.kp_id].code if record.kp_id in point_map else "",
            "kp_title": point_map[record.kp_id].title if record.kp_id in point_map else "",
            "mastery": record.mastery,
            "attempts": record.attempts,
            "last_score": record.last_score,
            "updated_at": iso_utc(record.updated_at),
            "weak": record.mastery < WEAK_THRESHOLD,
        }
        for record in records
    ]


__all__ = [
    "EMA_ALPHA",
    "GRADING_SYSTEM_PROMPT",
    "WEAK_THRESHOLD",
    "apply_mastery_score",
    "grade_objective",
    "keyword_overlap",
    "list_mastery",
    "normalize_answer",
    "run_assessment",
]
