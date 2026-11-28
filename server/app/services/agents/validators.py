"""机理智枢：LLM 结构化输出的校验与规范化。

所有 Agent 的 JSON 输出都必须先过这里的 pydantic 模型，再写库；
校验失败由 Agent 层重试一次，仍失败则降级为规则/模板结果，并显式标记，
绝不把"结构不可用"的内容当作成功结果返回。
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.models.profile import PROFILE_DIMENSIONS


class ValidationFailure(Exception):
    """结构化输出不合法；``reason`` 给上层写 trace 与 validation_error。"""

    def __init__(self, reason: str, payload: Any = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.payload = payload


def extract_json(text: str) -> dict:
    """从模型输出里提取 JSON 对象。

    兼容三种常见形态：纯 JSON、```json 代码块、以及 JSON 前后带解释文字。
    """
    if not text or not text.strip():
        raise ValidationFailure("模型返回空内容")
    candidate = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)\s*```", candidate, re.DOTALL)
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start < 0 or end <= start:
            raise ValidationFailure("模型输出中找不到 JSON 对象")
        try:
            data = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValidationFailure(f"JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise ValidationFailure("JSON 顶层必须是对象")
    return data


# ---------------------------------------------------------------------------
# 画像
# ---------------------------------------------------------------------------


class ProfileExtraction(BaseModel):
    """画像抽取的严格模式：六维齐全，且每维都要给出置信度。"""

    knowledge_base: str = ""
    cognitive_style: str = ""
    pace: str = ""
    goal: str = ""
    weaknesses: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    confidence: dict[str, float] = Field(default_factory=dict)
    reply: str = ""

    @field_validator("knowledge_base", "cognitive_style", "pace", "goal", mode="before")
    @classmethod
    def _stringify(cls, value: Any) -> str:
        """模型偶尔把单值维度写成数组，这里统一成字符串。"""
        if value is None:
            return ""
        if isinstance(value, list):
            return "、".join(str(item) for item in value if str(item).strip())
        return str(value).strip()

    @field_validator("weaknesses", "interests", mode="before")
    @classmethod
    def _listify(cls, value: Any) -> list[str]:
        """把字符串或列表归一成字符串列表。"""
        if value is None:
            return []
        if isinstance(value, str):
            return [item for item in re.split(r"[、,，;；\n]", value) if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [str(value)]

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, value: Any) -> dict[str, float]:
        """缺省维度补 0，并把置信度裁剪到 0~1。"""
        if not isinstance(value, dict):
            return {}
        cleaned: dict[str, float] = {}
        for key, raw in value.items():
            if str(key) not in PROFILE_DIMENSIONS:
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError):
                continue
            cleaned[str(key)] = max(0.0, min(1.0, number))
        return cleaned


def validate_profile(payload: dict) -> ProfileExtraction:
    """校验并补全画像抽取结果。

    缺少的维度补为空值、置信度补 0，保证写库结构永远是六维齐全。
    """
    try:
        parsed = ProfileExtraction.model_validate(payload)
    except ValidationError as exc:
        raise ValidationFailure(f"画像 JSON 校验失败：{exc.errors()[:3]}") from exc
    missing = [dim for dim in PROFILE_DIMENSIONS if dim not in parsed.model_dump()]
    if missing:  # pragma: no cover - pydantic 已保证字段存在
        raise ValidationFailure(f"画像缺少维度：{missing}")
    for dim in PROFILE_DIMENSIONS:
        parsed.confidence.setdefault(dim, 0.0)
    return parsed


# ---------------------------------------------------------------------------
# 资源
# ---------------------------------------------------------------------------

QUIZ_QUESTION_TYPES = {"single_choice", "multi_choice", "true_false", "short_answer"}


class QuizQuestion(BaseModel):
    """测验中的单道题（结构校验用）。"""
    stem: str
    question_type: str = "single_choice"
    options: list[str] = Field(default_factory=list)
    answer: str = ""
    explanation: str = ""
    difficulty: str = "medium"
    rubric: list[str] = Field(default_factory=list)

    @field_validator("stem", "answer", "explanation", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        """文本字段归一化：None → 空串。"""
        return "" if value is None else str(value).strip()

    @field_validator("options", "rubric", mode="before")
    @classmethod
    def _options(cls, value: Any) -> list[str]:
        """选项归一化：缺省为空列表。"""
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [str(value)]

    @field_validator("question_type", mode="before")
    @classmethod
    def _type(cls, value: Any) -> str:
        raw = str(value or "single_choice").strip().lower()
        aliases = {
            "single": "single_choice",
            "choice": "single_choice",
            "multi": "multi_choice",
            "multiple_choice": "multi_choice",
            "judge": "true_false",
            "boolean": "true_false",
            "short": "short_answer",
            "essay": "short_answer",
        }
        raw = aliases.get(raw, raw)
        return raw if raw in QUIZ_QUESTION_TYPES else "single_choice"


class QuizContent(BaseModel):
    """测验整体结构。"""
    title: str = ""
    instructions: str = ""
    questions: list[QuizQuestion] = Field(default_factory=list)


class MindmapNode(BaseModel):
    """思维导图节点（递归 children）。"""
    title: str
    note: str = ""
    children: list["MindmapNode"] = Field(default_factory=list)

    @field_validator("title", mode="before")
    @classmethod
    def _title(cls, value: Any) -> str:
        return str(value or "").strip()


class MindmapContent(BaseModel):
    """思维导图整体结构。"""
    title: str = ""
    children: list[MindmapNode] = Field(default_factory=list)


class DocSection(BaseModel):
    """讲义的一个小节。"""
    heading: str = ""
    body: str = ""

    @field_validator("heading", "body", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        """文本字段归一化：None → 空串。"""
        return "" if value is None else str(value).strip()


class DocContent(BaseModel):
    """讲义整体结构。"""
    title: str = ""
    summary: str = ""
    sections: list[DocSection] = Field(default_factory=list)


class ReadingItem(BaseModel):
    """拓展阅读的一条推荐。"""
    title: str = ""
    url: str = ""
    why: str = ""
    source: str = ""


class ReadingContent(BaseModel):
    """拓展阅读清单整体结构。"""
    title: str = ""
    items: list[ReadingItem] = Field(default_factory=list)


class AnimationScene(BaseModel):
    """动画脚本的一个镜头。"""
    title: str = ""
    description: str = ""
    duration_seconds: int = 5
    narration: str = ""

    @field_validator("duration_seconds", mode="before")
    @classmethod
    def _duration(cls, value: Any) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return 5
        return max(1, min(120, number))


class AnimationContent(BaseModel):
    """动画脚本整体结构。"""
    title: str = ""
    scenes: list[AnimationScene] = Field(default_factory=list)


def _validate_mindmap_tree(nodes: list[MindmapNode], depth: int = 0) -> int:
    """递归校验思维导图：节点必须有标题（顶层除外），深度不超过 5 层。"""
    if depth > 5:
        raise ValidationFailure("思维导图层级超过 5 层")
    total = 0
    for node in nodes:
        if depth > 0 and not node.title:
            raise ValidationFailure("思维导图存在空标题节点")
        total += 1 + _validate_mindmap_tree(node.children, depth + 1)
    return total


def validate_resource(resource_type: str, payload: dict) -> dict:
    """按资源类型做结构校验，返回可直接入库的规范化 content。

    校验规则（与赛题要求一致）：
    - quiz：至少 3 题，每题必须有答案与解析，选择题必须有 ≥2 个选项；
    - mindmap：必须是 ``{title, children[]}`` 树形，节点非空、层级 ≤5；
    - doc：必须有 ``sections[]``，每节有正文；
    - reading：必须有 ``items[]``，每条有标题与来源说明；
    - animation：必须有 ``scenes[]``，场景有时长与描述。
    """
    if not isinstance(payload, dict):
        raise ValidationFailure("资源内容必须是 JSON 对象")

    if resource_type == "quiz":
        try:
            content = QuizContent.model_validate(payload)
        except ValidationError as exc:
            raise ValidationFailure(f"quiz 结构校验失败：{exc.errors()[:3]}") from exc
        if len(content.questions) < 3:
            raise ValidationFailure(f"quiz 至少需要 3 题，当前 {len(content.questions)} 题")
        for index, question in enumerate(content.questions, start=1):
            if not question.stem:
                raise ValidationFailure(f"第 {index} 题缺少题干")
            if not question.answer:
                raise ValidationFailure(f"第 {index} 题缺少答案")
            if not question.explanation:
                raise ValidationFailure(f"第 {index} 题缺少解析")
            if question.question_type in ("single_choice", "multi_choice"):
                if len(question.options) < 2:
                    raise ValidationFailure(f"第 {index} 题选项少于 2 个")
        return content.model_dump()

    if resource_type == "mindmap":
        root_title = str(payload.get("title") or "").strip()
        children_raw = payload.get("children")
        if not root_title:
            raise ValidationFailure("mindmap 缺少根节点标题")
        if not isinstance(children_raw, list) or not children_raw:
            raise ValidationFailure("mindmap 必须包含 children 数组")
        try:
            content = MindmapContent.model_validate(payload)
        except ValidationError as exc:
            raise ValidationFailure(f"mindmap 结构校验失败：{exc.errors()[:3]}") from exc
        if _validate_mindmap_tree(content.children) == 0:
            raise ValidationFailure("mindmap 没有任何子节点")
        return content.model_dump()

    if resource_type == "doc":
        try:
            content = DocContent.model_validate(payload)
        except ValidationError as exc:
            raise ValidationFailure(f"doc 结构校验失败：{exc.errors()[:3]}") from exc
        if not content.sections:
            raise ValidationFailure("doc 必须包含 sections 数组")
        if not any(section.body for section in content.sections):
            raise ValidationFailure("doc 的 sections 全部为空")
        return content.model_dump()

    if resource_type == "reading":
        try:
            content = ReadingContent.model_validate(payload)
        except ValidationError as exc:
            raise ValidationFailure(f"reading 结构校验失败：{exc.errors()[:3]}") from exc
        if len(content.items) < 2:
            raise ValidationFailure("reading 至少需要 2 条阅读材料")
        if not any(item.title and (item.why or item.source) for item in content.items):
            raise ValidationFailure("reading 条目缺少标题或推荐理由/来源")
        return content.model_dump()

    if resource_type == "animation":
        try:
            content = AnimationContent.model_validate(payload)
        except ValidationError as exc:
            raise ValidationFailure(f"animation 结构校验失败：{exc.errors()[:3]}") from exc
        if len(content.scenes) < 2:
            raise ValidationFailure("animation 至少需要 2 个场景")
        if not any(scene.description for scene in content.scenes):
            raise ValidationFailure("animation 场景缺少描述")
        return content.model_dump()

    raise ValidationFailure(f"不支持的资源类型：{resource_type}")


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------

PATH_ACTIONS = {"learn", "practice", "review", "assess"}


class PathStepSpec(BaseModel):
    """路径中的一步（校验用）。"""
    kp_code: str = ""
    kp_id: Optional[int] = None
    action: str = "learn"
    est_minutes: int = 30
    reason: str = ""

    @field_validator("action", mode="before")
    @classmethod
    def _action(cls, value: Any) -> str:
        raw = str(value or "learn").strip().lower()
        return raw if raw in PATH_ACTIONS else "learn"

    @field_validator("est_minutes", mode="before")
    @classmethod
    def _minutes(cls, value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 30


class PathPlan(BaseModel):
    """学习路径整体结构。"""
    goal: str = ""
    rationale: str = ""
    steps: list[PathStepSpec] = Field(default_factory=list)


def validate_path(payload: dict, valid_kp_ids: set[int], code_to_id: dict[str, int]) -> PathPlan:
    """校验路径规划结果。

    硬性要求：至少 2 步；每步的 kp 必须真实存在于本课程；
    ``est_minutes`` 落在 1~120 分钟。``kp_code`` 与 ``kp_id`` 至少给出一个。
    """
    try:
        plan = PathPlan.model_validate(payload)
    except ValidationError as exc:
        raise ValidationFailure(f"路径 JSON 校验失败：{exc.errors()[:3]}") from exc
    if len(plan.steps) < 2:
        raise ValidationFailure("路径至少需要 2 个步骤")
    if len(plan.steps) > 20:
        raise ValidationFailure("路径步骤超过 20 个，请拆分课程")

    resolved: list[PathStepSpec] = []
    seen: dict[int, int] = {}
    for index, step in enumerate(plan.steps, start=1):
        kp_id = step.kp_id
        if kp_id is None and step.kp_code:
            kp_id = code_to_id.get(step.kp_code.strip())
        if kp_id is None or kp_id not in valid_kp_ids:
            raise ValidationFailure(f"第 {index} 步引用了不存在的知识点：{step.kp_code or step.kp_id}")
        if not 1 <= step.est_minutes <= 120:
            raise ValidationFailure(f"第 {index} 步时长 {step.est_minutes} 不在 1~120 分钟")
        # 同一知识点允许"学习 + 复习"两步，但最多出现两次，防止模型灌水。
        seen[kp_id] = seen.get(kp_id, 0) + 1
        if seen[kp_id] > 2:
            raise ValidationFailure(f"知识点 {kp_id} 在路径中重复超过 2 次")
        step.kp_id = kp_id
        resolved.append(step)

    plan.steps = resolved
    if not plan.goal.strip():
        plan.goal = "按知识点顺序完成课程学习"
    return plan


# ---------------------------------------------------------------------------
# 主观题批改
# ---------------------------------------------------------------------------


class GradingResult(BaseModel):
    """主观题批改结果。"""
    score_ratio: float = 0.0
    matched_points: list[str] = Field(default_factory=list)
    missing_points: list[str] = Field(default_factory=list)
    feedback: str = ""

    @field_validator("score_ratio", mode="before")
    @classmethod
    def _ratio(cls, value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        if number < 0:
            return 0.0
        # 只把**明显的百分制**（>10，如 85、100）换算成比例。
        # 旧写法 `if number > 1.0: number /= 100` 会把模型轻微越界的
        # 1.5 变成 0.015（"答得不错"被打 1.5 分），整题判错。
        if number > 10.0:
            number = number / 100.0
        return max(0.0, min(1.0, number))

    @field_validator("matched_points", "missing_points", mode="before")
    @classmethod
    def _points(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [str(value)]


def validate_grading(payload: dict) -> GradingResult:
    """校验并归一化主观题批改结果（score_ratio 被裁剪到 0~1）。"""
    try:
        return GradingResult.model_validate(payload)
    except ValidationError as exc:
        raise ValidationFailure(f"批改 JSON 校验失败：{exc.errors()[:3]}") from exc


__all__ = [
    "AnimationContent",
    "DocContent",
    "GradingResult",
    "MindmapContent",
    "PathPlan",
    "PathStepSpec",
    "ProfileExtraction",
    "QuizContent",
    "QuizQuestion",
    "ReadingContent",
    "ValidationFailure",
    "extract_json",
    "validate_grading",
    "validate_path",
    "validate_profile",
    "validate_resource",
]
