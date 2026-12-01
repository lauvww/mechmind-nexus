"""机理智枢：检索范围（scope）。

**为什么要一个独立对象**：早期用 ``course_uuid=None`` 表示"全库"，用具体 uuid 表示
"某门课"，这等于把"范围"隐式编码进一个可空字符串里——调用方看不出自己拿到的是
哪一种语义，也表达不了"全库可见"与"全库含草稿"的区别。

现在三种范围各有明确的构造器：

====================  ==================================================
场景                  范围
====================  ==================================================
学习助手              :data:`GLOBAL_VISIBLE`（全部**已发布**课程的知识内容）
课程资料页检索        :func:`for_course`
资源生成 / 评测       :func:`for_points`（指定知识点 + 其 related/extension 关联）
学习路径              :func:`for_points`（当前课程 + 相关知识点）
====================  ==================================================

"已发布"是这里的权限边界：草稿课程是教师的备课内容，学习助手不检索；
课程内的资料页仍由课程自己的权限校验决定谁能看。

范围在 SQL 上落到同一条链路：``mm_knowledge_chunk`` →
``mm_chunk_knowledge_point`` → ``mm_knowledge_point``（→ ``mm_course``）。
知识内容本身没有课程字段，所有课程过滤都经由关联表完成。

本模块只做范围描述与"可见 chunk id 集合"的查询，不导入检索服务，
避免循环引用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from sqlmodel import Session, select

from app.models import (
    UNDIRECTED_POINT_RELATIONS,
    ChunkKnowledgePoint,
    Course,
    CourseStatus,
    KnowledgeChunk,
    KnowledgePoint,
    KnowledgePointRelation,
    PointStatus,
)

SCOPE_GLOBAL = "global"
SCOPE_COURSE = "course"
SCOPE_POINT = "knowledge_point"


@dataclass(frozen=True, slots=True)
class RetrievalScope:
    """一片语料的范围描述（不可变，可作缓存键）。

    - ``kind=global``：全库可见课程（已发布）的知识内容；
    - ``kind=course``：``course_uuid`` 指定的课程；
    - ``kind=knowledge_point``：``course_uuid`` 内指定知识点及其关联知识点。

    ``kp_ids`` 在 course 范围下是"范围内再收窄到这些知识点"（资源生成 / 评测），
    在 knowledge_point 范围下是"种子知识点"（查询时会自动并入关联知识点）。
    """

    kind: str
    course_uuid: str = ""
    kp_ids: frozenset[int] = frozenset()

    @property
    def is_global(self) -> bool:
        return self.kind == SCOPE_GLOBAL

    @property
    def is_point_scope(self) -> bool:
        return self.kind == SCOPE_POINT

    @property
    def cache_key(self) -> str:
        """缓存键：全库与每门课各一份索引；知识点范围按种子 id 集合区分。"""
        if self.is_global:
            return SCOPE_GLOBAL
        if self.kind == SCOPE_COURSE and not self.kp_ids:
            return f"course:{self.course_uuid}"
        points = ",".join(str(kp) for kp in sorted(self.kp_ids))
        return f"{self.kind}:{self.course_uuid}:{points}"

    def __post_init__(self) -> None:
        if self.kind not in (SCOPE_GLOBAL, SCOPE_COURSE, SCOPE_POINT):
            raise ValueError(f"未知检索范围：{self.kind}")
        if self.kind != SCOPE_GLOBAL and not self.course_uuid:
            raise ValueError("课程/知识点范围必须提供 course_uuid")
        if self.kind == SCOPE_POINT and not self.kp_ids:
            raise ValueError("知识点范围必须提供至少一个 kp_id")


GLOBAL_VISIBLE = RetrievalScope(kind=SCOPE_GLOBAL)


def for_course(course_uuid: str) -> RetrievalScope:
    """单门课程（课程资料页、课程内检索）。"""
    return RetrievalScope(kind=SCOPE_COURSE, course_uuid=course_uuid)


def for_points(course_uuid: str, kp_ids: Optional[Iterable[int]]) -> RetrievalScope:
    """课程内 + 限定知识点（资源生成、评测、学习路径）。

    ``kp_ids`` 为空直接抛 ``ValueError``：设计明确要求"没有命中时不退回
    整门课"——跨章串味比少召回更糟。调用方应先判断有没有知识点/关联。
    """
    ids = frozenset(int(i) for i in (kp_ids or ()))
    if not ids:
        raise ValueError("知识点范围不能为空")
    return RetrievalScope(kind=SCOPE_POINT, course_uuid=course_uuid, kp_ids=ids)


def related_point_ids(session: Session, kp_id: int) -> set[int]:
    """一个知识点的同主题关联知识点（``related`` / ``extension``，双向）。

    无向关系在写入时按 (min, max) 归一化，但查询仍两头都看一遍，
    以防历史数据或人工插入的方向不统一。``prerequisite`` 不参与检索扩展。
    """
    rows = session.exec(
        select(KnowledgePointRelation).where(
            KnowledgePointRelation.relation_type.in_(
                tuple(UNDIRECTED_POINT_RELATIONS)  # type: ignore[attr-defined]
            ),
            (KnowledgePointRelation.source_kp_id == kp_id)
            | (KnowledgePointRelation.target_kp_id == kp_id),
        )
    ).all()
    related: set[int] = set()
    for row in rows:
        if row.source_kp_id == kp_id:
            related.add(int(row.target_kp_id))
        elif row.target_kp_id == kp_id:
            related.add(int(row.source_kp_id))
    related.discard(int(kp_id))
    return related


def expand_point_ids(session: Session, kp_ids: Iterable[int]) -> set[int]:
    """把种子知识点扩展为"种子 + 相关/拓展知识点"。

    ``prerequisite`` 只表达学习顺序，不并入同主题检索范围——否则每一章都会
    把相邻章拉进来，正是旧实现"跨章串味"的根因。
    """
    seeds = {int(kp) for kp in kp_ids}
    expanded = set(seeds)
    for kp_id in seeds:
        expanded |= related_point_ids(session, kp_id)
    return expanded


def scope_point_ids(session: Session, scope: RetrievalScope) -> Optional[set[int]]:
    """范围内允许的 kp_id 集合；``None`` 表示不限（整门课/全库）。

    - 知识点范围：种子 + 关联知识点；
    - 课程范围且带 kp_ids：只用这些知识点（不再扩展）；
    - 其它：``None``。
    """
    if scope.kind == SCOPE_POINT:
        return expand_point_ids(session, scope.kp_ids)
    if scope.kp_ids:
        return {int(kp) for kp in scope.kp_ids}
    return None


def _visibility_conditions(session: Session, scope: RetrievalScope) -> list:
    """范围可见性的 SQL 条件（``scope_links`` 与 FTS5 EXISTS 共用一套语义）。

    可见性判定只有一个入口：内容必须已发布且质量已通过；知识点必须已发布；
    关联行的 review_status 是审核流程的记录，不参与检索过滤。
    """
    conditions = [
        KnowledgeChunk.status == "published",
        KnowledgeChunk.quality_status == "approved",
        KnowledgePoint.status == PointStatus.PUBLISHED,
    ]
    if scope.kind == SCOPE_GLOBAL:
        conditions.append(Course.status == CourseStatus.PUBLISHED)
    elif scope.kind == SCOPE_COURSE:
        conditions.append(KnowledgePoint.course_id == _course_id(session, scope))
        allowed_points = scope_point_ids(session, scope)
        if allowed_points is not None:
            conditions.append(KnowledgePoint.id.in_(allowed_points))  # type: ignore[attr-defined]
    else:  # SCOPE_POINT
        # 种子知识点可能属于当前课程（教师备课中的草稿课也允许）；关联扩展
        # 只能来自已发布课程，否则会把别人草稿课程的内容带进已发布课程。
        conditions.append(
            KnowledgePoint.id.in_(scope_point_ids(session, scope))  # type: ignore[attr-defined]
        )
        conditions.append(
            (Course.status == CourseStatus.PUBLISHED)
            | (Course.course_uuid == scope.course_uuid)
        )
    return conditions


def scope_links(session: Session, scope: RetrievalScope) -> list[tuple[int, int, str, int, str, str]]:
    """范围内可见的关联行：``(chunk_id, kp_id, relation_type, course_id, course_uuid, course_name)``。

    这是"范围 → 内容"的唯一过滤入口：FTS5 候选与向量矩阵都拿它算可见集合，
    两条召回路径的边界因此完全一致。

    知识点范围（``for_points``）按"种子知识点 + 关联知识点"过滤，**不限制课程**，
    这样跨课程的辅助资料才能真正被召回；课程范围只保留该课程下的关联。
    """
    statement = (
        select(
            ChunkKnowledgePoint.chunk_id,
            ChunkKnowledgePoint.kp_id,
            ChunkKnowledgePoint.relation_type,
            KnowledgePoint.course_id,
            Course.course_uuid,
            Course.name,
        )
        .join(KnowledgePoint, KnowledgePoint.id == ChunkKnowledgePoint.kp_id)
        .join(Course, Course.id == KnowledgePoint.course_id)
        .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
        .where(*_visibility_conditions(session, scope))
    )
    return [tuple(row) for row in session.exec(statement).all()]


def chunk_links(
    session: Session,
    scope: RetrievalScope,
    chunk_ids: Iterable[int],
) -> list[tuple[int, int, str, int, str, str]]:
    """指定 chunk 在范围内可见的关联行（候选回表用，不扫全库）。"""
    ids = sorted({int(cid) for cid in chunk_ids})
    if not ids:
        return []
    rows: list[tuple] = []
    for start in range(0, len(ids), 5000):
        part = ids[start : start + 5000]
        statement = (
            select(
                ChunkKnowledgePoint.chunk_id,
                ChunkKnowledgePoint.kp_id,
                ChunkKnowledgePoint.relation_type,
                KnowledgePoint.course_id,
                Course.course_uuid,
                Course.name,
            )
            .join(KnowledgePoint, KnowledgePoint.id == ChunkKnowledgePoint.kp_id)
            .join(Course, Course.id == KnowledgePoint.course_id)
            .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
            .where(
                ChunkKnowledgePoint.chunk_id.in_(part),  # type: ignore[attr-defined]
                *_visibility_conditions(session, scope),
            )
        )
        rows.extend(tuple(row) for row in session.exec(statement).all())
    return rows


def scope_exists_sql(
    session: Session,
    scope: RetrievalScope,
    chunk_id_expr: str,
) -> tuple[str, list]:
    """返回 ``EXISTS(...)`` SQL 片段与参数，供 FTS5 原始 SQL 做 scope 过滤。

    ``chunk_id_expr`` 是内部可信的列表达式（如 ``mm_chunk_fts.rowid``），
    不接受用户输入。条件与 :func:`scope_links` 完全同源，避免两条路径边界漂移。
    """
    base = (
        "ch.status='published' AND ch.quality_status='approved' "
        "AND kp.status='published'"
    )
    params: list = []
    if scope.kind == SCOPE_GLOBAL:
        base += " AND co.status='published'"
    elif scope.kind == SCOPE_COURSE:
        base += " AND kp.course_id=?"
        params.append(_course_id(session, scope))
        allowed_points = scope_point_ids(session, scope)
        if allowed_points is not None:
            values = sorted(int(point) for point in allowed_points)
            base += f" AND kp.id IN ({','.join('?' * len(values))})"
            params.extend(values)
    else:  # SCOPE_POINT
        values = sorted(int(point) for point in scope_point_ids(session, scope))
        base += f" AND kp.id IN ({','.join('?' * len(values))})"
        params.extend(values)
        base += " AND (co.status='published' OR co.course_uuid=?)"
        params.append(scope.course_uuid)
    sql = (
        "EXISTS (SELECT 1 FROM mm_chunk_knowledge_point l "
        "JOIN mm_knowledge_point kp ON kp.id=l.kp_id "
        "JOIN mm_course co ON co.id=kp.course_id "
        "JOIN mm_knowledge_chunk ch ON ch.id=l.chunk_id "
        f"WHERE l.chunk_id={chunk_id_expr} AND {base})"
    )
    return sql, params


def visible_chunk_ids(session: Session, scope: RetrievalScope) -> Optional[set[int]]:
    """范围内可见的 chunk id 集合；``None`` 表示全库（已发布课程）。"""
    return {int(row[0]) for row in scope_links(session, scope)}


def course_uuids_of_points(
    session: Session, kp_ids: Iterable[int]
) -> tuple[set[str], bool]:
    """这些知识点所属课程的 uuid，以及其中是否含已发布课程。

    缓存失效用：一条内容可能同时挂在多门课的知识点下（生产库有 1,220 条跨课程
    复用），改它必须让所有相关课程的索引失效；而只有已发布课程的内容会进入
    全库可见范围，草稿课的内容改动不该把全库索引打掉。
    """
    ids = {int(kp) for kp in kp_ids}
    if not ids:
        return set(), False
    rows = session.exec(
        select(Course.course_uuid, Course.status)
        .join(KnowledgePoint, KnowledgePoint.course_id == Course.id)
        .where(KnowledgePoint.id.in_(ids))  # type: ignore[attr-defined]
    ).all()
    return (
        {str(uuid) for uuid, _ in rows},
        any(str(status) == CourseStatus.PUBLISHED for _, status in rows),
    )


def _course_id(session: Session, scope: RetrievalScope) -> int:
    """course_uuid → 内部 id（范围构造时已校验非空）。"""
    course = session.exec(
        select(Course).where(Course.course_uuid == scope.course_uuid)
    ).first()
    if course is None or course.id is None:
        raise ValueError(f"课程不存在：{scope.course_uuid}")
    return int(course.id)


__all__ = [
    "GLOBAL_VISIBLE",
    "RetrievalScope",
    "SCOPE_COURSE",
    "SCOPE_GLOBAL",
    "SCOPE_POINT",
    "chunk_links",
    "course_uuids_of_points",
    "expand_point_ids",
    "for_course",
    "for_points",
    "related_point_ids",
    "scope_exists_sql",
    "scope_links",
    "scope_point_ids",
    "visible_chunk_ids",
]
