#!/usr/bin/env python3
"""把旧知识库（资料-单知识点绑定）迁移到 v2 结构（规范知识内容 + 多对多知识点）。

用法
----
    # 只看计划与数量对账，不写库（默认）
    docker compose run --rm api python scripts/migrations/migrate_knowledge_v2.py --dry-run

    # 真正执行（先自动备份到 /tmp，项目目录不留备份）
    docker compose run --rm api python scripts/migrations/migrate_knowledge_v2.py --apply

    # 在副本上演练（推荐：先 --apply 到副本，验证通过再对主库执行）
    cp server/data/mechmind.db server/data/rehearsal.db
    docker compose run --rm api python scripts/migrations/migrate_knowledge_v2.py \
        --db data/rehearsal.db --apply

迁移内容
--------
1. **课程**：``title`` → ``name``，补 ``category`` / ``sort_order``；旧 7 门课按
   正式课程名对齐（机械原理/机械设计/工程力学/机械制造技术/材料科学基础/
   材料成型技术/汽车构造…），**改名只在映射表里发生**，新教材章节等 MD 解析。
2. **知识点**：旧 ``Chapter + KnowledgePoint`` 合并成章级知识点。
   - 一章一个知识点：``chapter.title`` 作 title、``chapter_no=order_index``；
   - 编码沿用旧 kp.code（一章多根时取第一个），缺失时按 "01"/"02" 生成；
   - 旧 ROOT 知识点（``chapter_id=NULL``）不下沉成章，作为课程总览丢弃，
     其内容按 doc 标题关键词分配不到具体章时挂到该课第一章并标注
     ``supplementary`` 关系，避免正文丢失。
3. **知识内容**：旧分块按 ``content_hash`` 去重成 ``mm_knowledge_chunk``，
   旧的 ``(chunk.kp_id)`` 写成 ``core`` 关联；一章多根时按文档标题关键词
   尝试分到对应章，分不到就留给章级知识点（core）。
4. **向量**：``mm_chunk_vector`` 改为 ``(id, chunk_id, model_name, model_version,
   dimension, vector_data, content_hash)``，旧向量按 chunk 映射直接搬。
5. **业务数据**：``mm_learning_resource.kp_id``、``mm_quiz_item.kp_id``、
   ``mm_mastery_record.kp_id``、``mm_learning_path_step.kp_id``、
   ``mm_asset3d.kp_id`` 全部按旧 kp → 新 kp 映射重写；多旧 kp 并成一个新 kp
   时掌握度按 attempts 加权平均、attempts 求和、其余取最近一次。
6. **删除旧结构**：``mm_chapter``、``mm_knowledge_document``、旧分块上的
   ``course_uuid/kp_id/document_id/chunk_index`` 列、旧知识点上的
   ``course_uuid/chapter_id/chapter/parent_code/objectives/difficulty/keywords/content/order_index`` 列。

幂等：脚本先检测 ``mm_knowledge_point`` 是否已是 v2 结构（有 ``course_id`` 列）；
已经是 v2 时直接退出并给出提示，不会重复迁移。迁移在单个事务内完成；
任何对账不通过都会回滚并抛错。

备份：``--apply`` 前把库复制到 ``/tmp/opencode/kb_refactor/backup-<时间>.db``
（``--db`` 指定副本时同样备份副本），项目目录不写任何 .bak/.orig 文件。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
SERVER = PROJ / "server"
DEFAULT_DB = SERVER / "data" / "mechmind.db"

BACKUP_DIR = Path("/tmp/opencode/kb_refactor")

# ---------------------------------------------------------------------------
# 正式课程映射（本次只对齐现有 7 门；其余 5 门等新教材 MD 解析后新建）
# ---------------------------------------------------------------------------
# 旧课程名 → (正式课程名, 专业方向, sort_order)
COURSE_MAP: dict[str, tuple[str, str, int]] = {
    "机械原理": ("机械原理", "机械基础与设计", 30),
    "机械设计": ("机械设计", "机械基础与设计", 40),
    "工程力学与动力学": ("工程力学", "机械基础与设计", 20),
    "机械制造工艺": ("机械制造技术", "机械制造与材料成型", 60),
    "材料与热处理": ("材料科学基础", "机械制造与材料成型", 70),
    # 这两门是辅助资料，不是正式课程：本次保留课程行（其内容尚未按知识点
    # 拆解），分类标为「辅助资料」，等新教材 MD 解析后再并入对应课程知识点。
    "润滑与轴承寿命": ("润滑与轴承寿命", "辅助资料", 900),
    "设备使用与维护": ("设备使用与维护", "辅助资料", 910),
}

# 尚未建立、等新教材 MD 的 8 门正式课程（只登记，不建空课）。
# 与已迁移的 5 门正式课程（机械原理 / 机械设计 / 工程力学 / 机械制造技术 /
# 材料科学基础）合计 13 门；液压与气动在 2026-11-29 教材增量入库时建成。
PLANNED_COURSES = [
    ("机械制图", "机械基础与设计", 10),
    ("机械控制工程", "机械基础与设计", 50),
    ("液压与气动", "机械基础与设计", 55),
    ("材料成型技术", "机械制造与材料成型", 80),
    ("冲压成形与模具设计", "机械制造与材料成型", 90),
    ("注射成型工艺与材料应用", "机械制造与材料成型", 100),
    ("汽车构造", "汽车工程", 110),
    ("汽车理论", "汽车工程", 120),
]

# 旧 ROOT 知识点（课程总览）不建章，内容按 doc 标题关键词尝试分配到章。
# 关键词 → 章标题片段（在旧课程内匹配），匹配不到就挂第一章 supplementary。
TITLE_HINTS: list[tuple[str, str]] = [
    ("齿轮", "齿轮"),
    ("蜗杆", "蜗杆"),
    ("轴承", "轴承"),
    ("带传动", "带传动"),
    ("链传动", "链传动"),
    ("轴", "轴"),
    ("弹簧", "弹簧"),
    ("螺纹", "螺纹"),
    ("键", "键"),
    ("联轴器", "联轴器"),
    ("凸轮", "凸轮"),
    ("连杆", "连杆"),
    ("轮系", "轮系"),
    ("平衡", "平衡"),
    ("摩擦", "摩擦"),
    ("焊接", "焊接"),
    ("铸造", "铸"),
    ("热处理", "热处理"),
    ("材料", "材料"),
    ("润滑", "润滑"),
    ("维护", "维护"),
    ("断裂", "断裂"),
    ("动力学", "动力学"),
]


def _hash(text: str) -> str:
    """与 app.models.knowledge.content_hash 完全一致的规范化哈希。"""
    normalized = "\n".join(
        " ".join(line.split()) for line in (text or "").replace("\r\n", "\n").split("\n")
    )
    normalized = "\n".join(line for line in normalized.split("\n") if line).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


# ---------------------------------------------------------------------------
# 结构重建（v2 schema 的 SQLite 版，与 SQLModel 定义逐列对应）
# ---------------------------------------------------------------------------

DDL = {
    "mm_course": """
        CREATE TABLE mm_course_v2 (
            id INTEGER PRIMARY KEY,
            course_uuid VARCHAR(64) NOT NULL UNIQUE,
            name VARCHAR(255) NOT NULL,
            category VARCHAR(64) NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(16) NOT NULL DEFAULT 'draft',
            owner_id INTEGER REFERENCES mm_user(id) ON DELETE SET NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
    """,
    "mm_knowledge_point": """
        CREATE TABLE mm_knowledge_point_v2 (
            id INTEGER PRIMARY KEY,
            course_id INTEGER NOT NULL REFERENCES mm_course(id) ON DELETE CASCADE,
            code VARCHAR(64) NOT NULL,
            title VARCHAR(255) NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            chapter_no INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(16) NOT NULL DEFAULT 'published',
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
    """,
    "mm_knowledge_chunk": """
        CREATE TABLE mm_knowledge_chunk_v2 (
            id INTEGER PRIMARY KEY,
            title VARCHAR(500) NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            content_hash VARCHAR(64) NOT NULL DEFAULT '',
            content_type VARCHAR(16) NOT NULL DEFAULT 'text',
            quality_status VARCHAR(16) NOT NULL DEFAULT 'approved',
            status VARCHAR(16) NOT NULL DEFAULT 'published',
            token_count INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
    """,
    "mm_chunk_knowledge_point": """
        CREATE TABLE mm_chunk_knowledge_point (
            id INTEGER PRIMARY KEY,
            chunk_id INTEGER NOT NULL REFERENCES mm_knowledge_chunk(id) ON DELETE CASCADE,
            kp_id INTEGER NOT NULL REFERENCES mm_knowledge_point(id) ON DELETE CASCADE,
            relation_type VARCHAR(16) NOT NULL DEFAULT 'core',
            review_status VARCHAR(16) NOT NULL DEFAULT 'approved',
            created_at DATETIME NOT NULL,
            CONSTRAINT ux_mm_chunk_kp UNIQUE (chunk_id, kp_id)
        )
    """,
    "mm_knowledge_point_relation": """
        CREATE TABLE mm_knowledge_point_relation (
            id INTEGER PRIMARY KEY,
            source_kp_id INTEGER NOT NULL REFERENCES mm_knowledge_point(id) ON DELETE CASCADE,
            target_kp_id INTEGER NOT NULL REFERENCES mm_knowledge_point(id) ON DELETE CASCADE,
            relation_type VARCHAR(16) NOT NULL DEFAULT 'related',
            weight FLOAT NOT NULL DEFAULT 1.0,
            created_at DATETIME NOT NULL,
            CONSTRAINT ux_mm_kp_relation UNIQUE (source_kp_id, target_kp_id, relation_type),
            CONSTRAINT ck_mm_kp_relation_self CHECK (source_kp_id <> target_kp_id)
        )
    """,
    "mm_chunk_vector": """
        CREATE TABLE mm_chunk_vector_v2 (
            id INTEGER PRIMARY KEY,
            chunk_id INTEGER NOT NULL REFERENCES mm_knowledge_chunk(id) ON DELETE CASCADE,
            model_name VARCHAR(128) NOT NULL DEFAULT '',
            model_version VARCHAR(64) NOT NULL DEFAULT '',
            dimension INTEGER NOT NULL DEFAULT 384,
            vector_data BLOB NOT NULL,
            content_hash VARCHAR(64) NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL,
            CONSTRAINT ux_mm_chunk_vector UNIQUE (chunk_id, model_name, model_version)
        )
    """,
    "mm_knowledge_index": """
        CREATE TABLE mm_knowledge_index (
            id INTEGER PRIMARY KEY,
            index_type VARCHAR(16) NOT NULL,
            model_name VARCHAR(128) NOT NULL DEFAULT '',
            model_version VARCHAR(64) NOT NULL DEFAULT '',
            corpus_revision VARCHAR(64) NOT NULL DEFAULT '',
            status VARCHAR(16) NOT NULL DEFAULT 'building',
            total_count INTEGER NOT NULL DEFAULT 0,
            built_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL,
            activated_at DATETIME
        )
    """,
    "mm_content_block": """
        CREATE TABLE mm_content_block_v2 (
            id INTEGER PRIMARY KEY,
            course_uuid VARCHAR(64) NOT NULL DEFAULT '',
            kp_id INTEGER REFERENCES mm_knowledge_point(id) ON DELETE SET NULL,
            block_type VARCHAR(32) NOT NULL DEFAULT 'markdown',
            title VARCHAR(255) NOT NULL DEFAULT '',
            payload JSON NOT NULL DEFAULT '{}',
            order_index INTEGER NOT NULL DEFAULT 0,
            origin VARCHAR(64) NOT NULL DEFAULT 'manual',
            visible BOOLEAN NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
    """,
}

INDEXES = [
    "CREATE INDEX ix_mm_course_status ON mm_course(status)",
    "CREATE INDEX ix_mm_course_category ON mm_course(category)",
    "CREATE UNIQUE INDEX ix_mm_kp_course_code ON mm_knowledge_point(course_id, code)",
    "CREATE INDEX ix_mm_kp_course_sort ON mm_knowledge_point(course_id, sort_order)",
    "CREATE INDEX ix_mm_chunk_content_hash ON mm_knowledge_chunk(content_hash)",
    "CREATE INDEX ix_mm_chunk_status ON mm_knowledge_chunk(status, quality_status)",
    "CREATE INDEX ix_mm_chunk_type ON mm_knowledge_chunk(content_type)",
    "CREATE INDEX ix_mm_chunk_kp_kp ON mm_chunk_knowledge_point(kp_id, relation_type)",
    "CREATE INDEX ix_mm_chunk_kp_review ON mm_chunk_knowledge_point(review_status)",
    "CREATE INDEX ix_mm_kp_relation_source ON mm_knowledge_point_relation(source_kp_id, relation_type)",
    "CREATE INDEX ix_mm_kp_relation_target ON mm_knowledge_point_relation(target_kp_id, relation_type)",
    "CREATE INDEX ix_mm_chunk_vector_model ON mm_chunk_vector(model_name, model_version)",
    "CREATE INDEX ix_mm_chunk_vector_chunk ON mm_chunk_vector(chunk_id)",
    "CREATE INDEX ix_mm_knowledge_index_type ON mm_knowledge_index(index_type, status)",
    "CREATE INDEX ix_mm_knowledge_index_revision ON mm_knowledge_index(corpus_revision)",
    "CREATE INDEX ix_mm_block_point_order ON mm_content_block(kp_id, order_index)",
    "CREATE INDEX ix_mm_block_course ON mm_content_block(course_uuid)",
]


def _course_target(name: str) -> tuple[str, str, int]:
    """旧课程名 → 正式课程。未登记的课程按原名保留在"未分类"。"""
    if name in COURSE_MAP:
        return COURSE_MAP[name]
    return (name, "", 1000)


def _pick_point_code(rows: list[sqlite3.Row], chapter_no: int) -> str:
    """一章内选一个编码：优先章级（无父节点）kp.code，其次任意 kp，最后按章号生成。"""
    ordered = sorted(
        rows,
        key=lambda row: (0 if not (row["parent_code"] or "") else 1, int(row["id"])),
    )
    for row in ordered:
        code = (row["code"] or "").strip()
        if code and code.upper() != "ROOT":
            return code
    return f"ch{chapter_no:02d}"


def _point_title(chapter, rows: list[sqlite3.Row]) -> str:
    """章级知识点标题：章名优先。

    章名缺失（旧数据里章只有 "第 1 章" 这类占位）时退到章内第一个知识点的标题，
    避免整门课出现十几个 "第 N 章" 而看不出教学主题。
    """
    title = (chapter["title"] or "").strip()
    # 章名有效：既不是 "第 N 章" 占位，也不是课程名本身（单章课常见）
    course_name = (chapter["course_name"] if "course_name" in chapter.keys() else "") or ""
    if (
        title
        and not re.fullmatch(r"第\s*\d+\s*章", title)
        and (not course_name or title != course_name)
    ):
        return title
    for row in rows:
        value = (row["title"] or "").strip()
        if value:
            return value
    return title or f"第{int(chapter['order_index'] or 0)}章"


def plan(conn: sqlite3.Connection) -> dict:
    """读取旧库并构造迁移计划（不写库）。"""
    conn.row_factory = sqlite3.Row
    courses = list(conn.execute("SELECT * FROM mm_course ORDER BY id"))
    chapters = list(conn.execute("SELECT * FROM mm_chapter ORDER BY course_id, order_index, id"))
    points = list(conn.execute("SELECT * FROM mm_knowledge_point ORDER BY id"))
    documents = list(conn.execute("SELECT id, course_uuid, kp_id, title FROM mm_knowledge_document"))
    chunks = list(
        conn.execute(
            "SELECT id, course_uuid, kp_id, document_id, chunk_index, text, tokens, created_at "
            "FROM mm_knowledge_chunk ORDER BY id"
        )
    )
    vectors = list(conn.execute("SELECT * FROM mm_chunk_vector ORDER BY chunk_id"))
    return {
        "courses": courses,
        "chapters": chapters,
        "points": points,
        "documents": documents,
        "chunks": chunks,
        "vectors": vectors,
    }


def build_mapping(conn: sqlite3.Connection, old: dict) -> dict:
    """构造旧 id → 新结构的所有映射。"""
    conn.row_factory = sqlite3.Row
    points_by_chapter: dict[int, list[sqlite3.Row]] = defaultdict(list)
    roots: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for point in old["points"]:
        if point["chapter_id"] is not None:
            points_by_chapter[int(point["chapter_id"])].append(point)
        else:
            roots[point["course_uuid"]].append(point)

    chapters_by_course: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for chapter in old["chapters"]:
        chapters_by_course[int(chapter["course_id"])].append(chapter)

    # 课程：uuid 保留，name 换成正式名；同 uuid 只建一条
    course_targets: dict[str, dict] = {}
    for course in old["courses"]:
        target_name, category, sort_order = _course_target(course["title"])
        course_targets[course["course_uuid"]] = {
            "old": course,
            "name": target_name,
            "category": category,
            "sort_order": sort_order,
        }

    # 章 → 新知识点；同一课程下若有同名正式课程被合并（如润滑并入机械设计），
    # 章序号从该课程已有最大值往后排，避免 chapter_no 冲突。
    chapter_to_point: dict[int, dict] = {}
    point_id_map: dict[int, int] = {}
    new_points: list[dict] = []
    next_point_id = 1
    next_sort: dict[int, int] = defaultdict(lambda: 0)
    next_chapter_no: dict[str, int] = defaultdict(lambda: 0)
    used_codes: dict[str, set[str]] = defaultdict(set)

    # 先按旧课程顺序处理，保证新 id 稳定（幂等重跑时顺序一致）
    course_id_by_uuid = {course["course_uuid"]: int(course["id"]) for course in old["courses"]}
    for course in old["courses"]:
        uuid = course["course_uuid"]
        target = course_targets[uuid]
        for chapter in chapters_by_course[int(course["id"])]:
            rows = points_by_chapter[int(chapter["id"])]
            # 把课程名挂在临时字段上，_point_title 用它识别"章名=课程名"的单章课
            chapter = dict(chapter)
            chapter["course_name"] = course["title"]
            chapter_no = int(chapter["order_index"] or 0)
            code = _pick_point_code(rows, chapter_no)
            # 合并到同一正式课程时，章序号顺延
            key = target["name"]
            next_chapter_no[key] += 1
            chapter_no = next_chapter_no[key]
            next_sort[key] += 10
            # 同课程内 code 必须唯一：重号时补章号后缀
            if code in used_codes[key]:
                code = f"{code}-{chapter_no:02d}"
            used_codes[key].add(code)
            new_id = next_point_id
            next_point_id += 1
            chapter_to_point[int(chapter["id"])] = {
                "id": new_id,
                "course_uuid": uuid,
                "course_name": target["name"],
                "code": code,
                "title": _point_title(chapter, rows),
                "description": chapter["description"] or "",
                "chapter_no": chapter_no,
                "sort_order": next_sort[key],
                "old_point_ids": [int(row["id"]) for row in rows],
            }
            for row in rows:
                point_id_map[int(row["id"])] = new_id
            new_points.append(chapter_to_point[int(chapter["id"])])

    # 旧 ROOT（课程总览）：不建新知识点，其内容按标题关键词分配
    root_assignments: dict[int, list[int]] = {}  # old chunk id → 候选新 kp id
    root_point_to_course: dict[int, str] = {}
    for uuid, rows in roots.items():
        for row in rows:
            root_point_to_course[int(row["id"])] = uuid
            # ROOT 自身也映射到该课第一章，保证业务外键不悬空
            chapters = [
                item
                for item in new_points
                if item["course_uuid"] == uuid
            ]
            if chapters:
                point_id_map[int(row["id"])] = chapters[0]["id"]

    # 行级知识点归属：旧 chunk.kp_id → 新 kp；ROOT 的内容按文档标题分到具体章
    chapter_lookup: dict[str, list[dict]] = defaultdict(list)
    for item in new_points:
        chapter_lookup[item["course_uuid"]].append(item)

    def assign_for_title(course_uuid: str, title: str) -> list[int]:
        candidates = chapter_lookup.get(course_uuid, [])
        if not candidates:
            return []
        hits = [
            item["id"]
            for item in candidates
            if any(hint in (title or "") and hint in item["title"] for hint, _ in TITLE_HINTS)
        ]
        return hits or [candidates[0]["id"]]

    return {
        "course_targets": course_targets,
        "new_points": new_points,
        "chapter_to_point": chapter_to_point,
        "point_id_map": point_id_map,
        "root_point_to_course": root_point_to_course,
        "assign_for_title": assign_for_title,
        "course_id_by_uuid": course_id_by_uuid,
    }


def migrate(db_path: Path, *, apply: bool) -> dict:
    """执行（或演练）迁移，返回对账报告。"""
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "mm_knowledge_point" not in tables:
            raise SystemExit("数据库里没有 mm_knowledge_point，无法迁移")
        if "course_id" in _columns(conn, "mm_knowledge_point"):
            print("检测到 mm_knowledge_point 已是 v2 结构（有 course_id），无需重复迁移。")
            return {"already_migrated": True}

        old = plan(conn)
        mapping = build_mapping(conn, old)
        report: dict = {
            "already_migrated": False,
            "db": str(db_path),
            "old": {
                "courses": len(old["courses"]),
                "chapters": len(old["chapters"]),
                "knowledge_points": len(old["points"]),
                "documents": len(old["documents"]),
                "chunks": len(old["chunks"]),
                "vectors": len(old["vectors"]),
            },
        }

        # ---- 内容去重计划 ----
        by_hash: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for chunk in old["chunks"]:
            by_hash[_hash(chunk["text"])].append(chunk)
        new_chunks = []  # (new_id, content_hash, [old chunk ids])
        next_chunk_id = 1
        for digest, rows in by_hash.items():
            new_chunks.append({"id": next_chunk_id, "hash": digest, "old_ids": [int(r["id"]) for r in rows]})
            next_chunk_id += 1
        old_chunk_to_new = {
            old_id: item["id"] for item in new_chunks for old_id in item["old_ids"]
        }

        # ---- 关联计划 ----
        documents_by_id = {int(row["id"]): row for row in old["documents"]}
        chunk_links: list[tuple[int, int, str]] = []
        seen_links: set[tuple[int, int]] = set()
        for chunk in old["chunks"]:
            new_chunk_id = old_chunk_to_new[int(chunk["id"])]
            old_kp = int(chunk["kp_id"]) if chunk["kp_id"] is not None else None
            if old_kp is not None and old_kp in mapping["root_point_to_course"]:
                document = documents_by_id.get(int(chunk["document_id"]))
                course_uuid = mapping["root_point_to_course"][old_kp]
                targets = mapping["assign_for_title"](
                    course_uuid, (document["title"] if document else "") or ""
                )
                relation = "supplementary" if len(targets) == 1 and targets[0] != mapping["point_id_map"].get(old_kp) else "core"
            else:
                target = mapping["point_id_map"].get(old_kp) if old_kp is not None else None
                targets = [target] if target else []
                relation = "core"
            for target in targets:
                if (new_chunk_id, target) in seen_links:
                    continue
                seen_links.add((new_chunk_id, target))
                chunk_links.append((new_chunk_id, target, relation))

        report["plan"] = {
            "new_courses": len(mapping["course_targets"]),
            "new_knowledge_points": len(mapping["new_points"]),
            "new_chunks": len(new_chunks),
            "merged_duplicates": len(old["chunks"]) - len(new_chunks),
            "chunk_links": len(chunk_links),
            "vectors": len(old["vectors"]),
        }
        report["courses"] = [
            {
                "old": item["old"]["title"],
                "new": item["name"],
                "category": item["category"],
                "uuid": item["old"]["course_uuid"],
            }
            for item in mapping["course_targets"].values()
        ]

        if not apply:
            conn.rollback()
            return report

        # ---- 事务内重建 ----
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        try:
            now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
            # 新表（先建，避免与旧表重名）
            conn.execute("DROP TABLE IF EXISTS mm_knowledge_index")
            for ddl in DDL.values():
                conn.execute(ddl)

            # 1) 课程
            for item in mapping["course_targets"].values():
                course = item["old"]
                conn.execute(
                    "INSERT INTO mm_course_v2 (id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        int(course["id"]),
                        course["course_uuid"],
                        item["name"],
                        item["category"],
                        course["description"] or "",
                        item["sort_order"],
                        course["status"],
                        course["owner_id"],
                        course["created_at"],
                        course["updated_at"],
                    ),
                )

            # 2) 知识点
            for point in mapping["new_points"]:
                course = mapping["course_targets"][point["course_uuid"]]["old"]
                conn.execute(
                    "INSERT INTO mm_knowledge_point_v2 (id, course_id, code, title, description, chapter_no, sort_order, status, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        point["id"],
                        int(course["id"]),
                        point["code"],
                        point["title"],
                        point["description"],
                        point["chapter_no"],
                        point["sort_order"],
                        "published",
                        now,
                        now,
                    ),
                )

            # 3) 内容（取第一个旧分块的标题/创建时间）
            old_chunk_by_id = {int(row["id"]): row for row in old["chunks"]}
            for item in new_chunks:
                first = old_chunk_by_id[item["old_ids"][0]]
                document = documents_by_id.get(int(first["document_id"]))
                title = (document["title"] if document else "") or ""
                title = re.sub(r"\s+\d+$", "", title).strip() or f"知识内容 {item['id']}"
                conn.execute(
                    "INSERT INTO mm_knowledge_chunk_v2 (id, title, content, content_hash, content_type, quality_status, status, token_count, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        item["id"],
                        title[:500],
                        first["text"],
                        item["hash"],
                        "text",
                        "approved",
                        "published",
                        int(first["tokens"] or 0),
                        first["created_at"] or now,
                        now,
                    ),
                )

            # 4) 内容 ↔ 知识点
            for chunk_id, kp_id, relation in chunk_links:
                conn.execute(
                    "INSERT INTO mm_chunk_knowledge_point (chunk_id, kp_id, relation_type, review_status, created_at) VALUES (?,?,?,?,?)",
                    (chunk_id, kp_id, relation, "approved", now),
                )

            # 5) 向量（旧表列：chunk_id, course_uuid, model, dim, text_sha, vector, created_at）
            vector_cols = _columns(conn, "mm_chunk_vector")
            if "vector" in vector_cols:
                vector_rows = conn.execute(
                    "SELECT chunk_id, model, dim, text_sha, vector, created_at FROM mm_chunk_vector"
                ).fetchall()
            else:  # pragma: no cover - 已是新结构的库不会走到这里
                vector_rows = []
            content_hash_by_chunk = {
                item["id"]: item["hash"] for item in new_chunks
            }
            for row in vector_rows:
                old_chunk_id = int(row[0])
                new_chunk_id = old_chunk_to_new.get(old_chunk_id)
                if new_chunk_id is None:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO mm_chunk_vector_v2 (chunk_id, model_name, model_version, dimension, vector_data, content_hash, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        new_chunk_id,
                        row[1] or "",
                        "r2",
                        int(row[2] or 384),
                        row[4],
                        content_hash_by_chunk.get(new_chunk_id, ""),
                        row[5] or now,
                    ),
                )

            # 6) 内容块：chapter_id → kp_id（章缺失时置空）
            if "mm_content_block" in tables:
                for row in conn.execute("SELECT * FROM mm_content_block").fetchall():
                    chapter_id = row["chapter_id"] if "chapter_id" in row.keys() else None
                    point = mapping["chapter_to_point"].get(int(chapter_id)) if chapter_id else None
                    conn.execute(
                        "INSERT INTO mm_content_block_v2 (id, course_uuid, kp_id, block_type, title, payload, order_index, origin, visible, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            row["id"],
                            row["course_uuid"],
                            point["id"] if point else None,
                            row["block_type"],
                            row["title"],
                            row["payload"],
                            row["order_index"],
                            row["origin"],
                            row["visible"],
                            row["created_at"],
                            row["updated_at"],
                        ),
                    )

            # 7) 业务表 kp_id 重映射
            def remap(table: str, column: str = "kp_id") -> None:
                if table not in tables:
                    return
                for row in conn.execute(f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():
                    new_id = mapping["point_id_map"].get(int(row[1]))
                    if new_id is None:
                        conn.execute(f"UPDATE {table} SET {column}=NULL WHERE id=?", (row[0],))
                    else:
                        conn.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (new_id, row[0]))

            remap("mm_learning_resource")
            remap("mm_quiz_item")
            remap("mm_learning_path_step")
            remap("mm_asset3d")
            # 3D manifest 里的节点 kp_id 也一起换（JSON 文本替换风险太高，逐节点改）
            _remap_asset_manifests(conn, mapping["point_id_map"])

            # 掌握度：多旧 kp 并成一个新 kp 时按 attempts 加权合并
            _merge_mastery(conn, mapping["point_id_map"], tables)

            # 8) 用新表替换旧表
            conn.execute("DROP TABLE mm_chapter")
            conn.execute("DROP TABLE mm_knowledge_document")
            conn.execute("DROP TABLE mm_knowledge_chunk")
            conn.execute("DROP TABLE mm_knowledge_point")
            conn.execute("DROP TABLE mm_course")
            conn.execute("DROP TABLE mm_chunk_vector")
            if "mm_content_block" in tables:
                conn.execute("DROP TABLE mm_content_block")
            conn.execute("ALTER TABLE mm_course_v2 RENAME TO mm_course")
            conn.execute("ALTER TABLE mm_knowledge_point_v2 RENAME TO mm_knowledge_point")
            conn.execute("ALTER TABLE mm_knowledge_chunk_v2 RENAME TO mm_knowledge_chunk")
            conn.execute("ALTER TABLE mm_chunk_vector_v2 RENAME TO mm_chunk_vector")
            if "mm_content_block" in tables:
                conn.execute("ALTER TABLE mm_content_block_v2 RENAME TO mm_content_block")
            for sql in INDEXES:
                conn.execute(sql)
            conn.execute(
                "INSERT INTO mm_knowledge_index (index_type, model_name, model_version, corpus_revision, status, total_count, built_count, failed_count, created_at, activated_at) "
                "VALUES ('bm25','','','migrate-v2','ready',?,?,0,?,?)",
                (len(new_chunks), len(new_chunks), now, now),
            )
            # 向量原样搬过来了，台账也要有一行，否则运维看不到"当前 embedding 是哪次构建"
            vector_rows = conn.execute(
                "SELECT model_name, model_version, COUNT(*) FROM mm_chunk_vector "
                "GROUP BY model_name, model_version"
            ).fetchall()
            for model_name, model_version, count in vector_rows:
                conn.execute(
                    "INSERT INTO mm_knowledge_index (index_type, model_name, model_version, corpus_revision, status, total_count, built_count, failed_count, created_at, activated_at) "
                    "VALUES ('embedding',?,?,?,'ready',?,?,0,?,?)",
                    (
                        model_name or "",
                        model_version or "",
                        f"chunks-{len(new_chunks)}",
                        int(count),
                        int(count),
                        now,
                        now,
                    ),
                )

            # 9) 对账（事务内，失败即回滚）
            checks = {
                "courses": (_count(conn, "SELECT COUNT(*) FROM mm_course"), len(mapping["course_targets"])),
                "knowledge_points": (_count(conn, "SELECT COUNT(*) FROM mm_knowledge_point"), len(mapping["new_points"])),
                "chunks": (_count(conn, "SELECT COUNT(*) FROM mm_knowledge_chunk"), len(new_chunks)),
                "chunk_links": (_count(conn, "SELECT COUNT(*) FROM mm_chunk_knowledge_point"), len(chunk_links)),
                # 向量按新内容去重：同一正文的多个旧分块只保留一行向量
                "vectors": (
                    _count(conn, "SELECT COUNT(*) FROM mm_chunk_vector"),
                    len({old_chunk_to_new[int(row["chunk_id"])] for row in old["vectors"]}),
                ),
                "old_vectors": (len(old["vectors"]), len(old["vectors"])),
                "kp_id_map": (len(mapping["point_id_map"]), len(old["points"])),
            }
            mismatched = {name: pair for name, pair in checks.items() if pair[0] != pair[1]}
            if mismatched:
                raise RuntimeError(f"迁移对账失败：{mismatched}")
            # 外键完整性
            orphans = {
                "content_without_link": _count(
                    conn,
                    "SELECT COUNT(*) FROM mm_knowledge_chunk c WHERE NOT EXISTS "
                    "(SELECT 1 FROM mm_chunk_knowledge_point l WHERE l.chunk_id=c.id)",
                ),
                "link_without_chunk": _count(
                    conn,
                    "SELECT COUNT(*) FROM mm_chunk_knowledge_point l WHERE NOT EXISTS "
                    "(SELECT 1 FROM mm_knowledge_chunk c WHERE c.id=l.chunk_id)",
                ),
                "link_without_kp": _count(
                    conn,
                    "SELECT COUNT(*) FROM mm_chunk_knowledge_point l WHERE NOT EXISTS "
                    "(SELECT 1 FROM mm_knowledge_point k WHERE k.id=l.kp_id)",
                ),
                "vector_without_chunk": _count(
                    conn,
                    "SELECT COUNT(*) FROM mm_chunk_vector v WHERE NOT EXISTS "
                    "(SELECT 1 FROM mm_knowledge_chunk c WHERE c.id=v.chunk_id)",
                ),
                "kp_without_course": _count(
                    conn,
                    "SELECT COUNT(*) FROM mm_knowledge_point k WHERE NOT EXISTS "
                    "(SELECT 1 FROM mm_course c WHERE c.id=k.course_id)",
                ),
            }
            if any(orphans.values()):
                raise RuntimeError(f"迁移后存在孤儿数据：{orphans}")
            fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_errors:
                raise RuntimeError(f"迁移后外键不完整：{fk_errors[:10]}")
            report["foreign_key_check"] = "ok"
            report["checks"] = {name: {"actual": pair[0], "expected": pair[1]} for name, pair in checks.items()}
            report["orphans"] = orphans
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")

        # 迁移后统计（事务外只读）
        conn.row_factory = sqlite3.Row
        _refresh_signatures(conn)
        report["after"] = {
            "courses": _count(conn, "SELECT COUNT(*) FROM mm_course"),
            "knowledge_points": _count(conn, "SELECT COUNT(*) FROM mm_knowledge_point"),
            "chunks": _count(conn, "SELECT COUNT(*) FROM mm_knowledge_chunk"),
            "chunk_links": _count(conn, "SELECT COUNT(*) FROM mm_chunk_knowledge_point"),
            "vectors": _count(conn, "SELECT COUNT(*) FROM mm_chunk_vector"),
            "point_relations": _count(conn, "SELECT COUNT(*) FROM mm_knowledge_point_relation"),
        }
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        report["integrity_check"] = integrity
        return report
    finally:
        conn.close()


def _refresh_signatures(conn: sqlite3.Connection) -> None:
    """重算向量索引指纹（id 与正文都变了，旧指纹必然不匹配）。

    向量本身是原样搬过来的、仍然有效；只有指纹用于判断"是否过期"，
    所以这里按新表重新计算，而不是让运维误以为需要全量重建。
    """
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "mm_embedding_meta" not in tables:
        return

    def digest(where: str, params: tuple = ()) -> str:
        count, id_sum, len_sum = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(id),0), COALESCE(SUM(LENGTH(content)),0) "
            f"FROM mm_knowledge_chunk {where}",
            params,
        ).fetchone()
        return f"{count}:{int(id_sum)}:{int(len_sum)}"

    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    rows = [("signature", f"all:{digest('')}")]
    for course_uuid, course_id in conn.execute(
        "SELECT course_uuid, id FROM mm_course"
    ).fetchall():
        ids = [
            int(row[0])
            for row in conn.execute(
                "SELECT DISTINCT l.chunk_id FROM mm_chunk_knowledge_point l "
                "JOIN mm_knowledge_point p ON p.id = l.kp_id WHERE p.course_id = ?",
                (course_id,),
            ).fetchall()
        ]
        if ids:
            placeholders = ",".join("?" * len(ids))
            value = digest(f"WHERE id IN ({placeholders})", tuple(ids))
        else:
            value = "0:0:0"
        rows.append((f"signature:course:{course_uuid}", value))
    conn.execute("DELETE FROM mm_embedding_meta WHERE key LIKE 'signature%'")
    for key, value in rows:
        conn.execute(
            "INSERT INTO mm_embedding_meta (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, now),
        )


def _merge_mastery(conn: sqlite3.Connection, point_map: dict[int, int], tables: set[str]) -> None:
    """掌握度按 (user_id, 新 kp_id) 合并：attempts 加权平均，其余取最近一次。"""
    if "mm_mastery_record" not in tables:
        return
    rows = conn.execute(
        "SELECT id, user_id, kp_id, mastery, attempts, last_score, updated_at FROM mm_mastery_record"
    ).fetchall()
    if not rows:
        return
    grouped: dict[tuple[int, int], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        new_kp = point_map.get(int(row[2]))
        if new_kp is None:
            continue
        grouped[(int(row[1]), new_kp)].append(row)
    conn.execute("DELETE FROM mm_mastery_record")
    for (user_id, kp_id), items in grouped.items():
        if len(items) == 1:
            row = items[0]
            conn.execute(
                "INSERT INTO mm_mastery_record (id, user_id, kp_id, mastery, attempts, last_score, updated_at) VALUES (?,?,?,?,?,?,?)",
                (row[0], user_id, kp_id, row[3], row[4], row[5], row[6]),
            )
            continue
        total_attempts = sum(int(item[4] or 0) for item in items) or len(items)
        weighted = sum(
            float(item[3] or 0) * (int(item[4] or 0) or 1) for item in items
        ) / sum(int(item[4] or 0) or 1 for item in items)
        latest = max(items, key=lambda item: (item[6] or "", item[0]))
        conn.execute(
            "INSERT INTO mm_mastery_record (id, user_id, kp_id, mastery, attempts, last_score, updated_at) VALUES (?,?,?,?,?,?,?)",
            (
                min(int(item[0]) for item in items),
                user_id,
                kp_id,
                round(weighted, 4),
                total_attempts,
                latest[5],
                latest[6],
            ),
        )


def _remap_asset_manifests(conn: sqlite3.Connection, point_map: dict[int, int]) -> None:
    """3D manifest 节点里的 kp_id 一并重映射（JSON 逐节点改，不做文本替换）。"""
    import json

    columns = {row[1] for row in conn.execute("PRAGMA table_info(mm_asset3d)")}
    if "manifest" not in columns:
        return
    for row in conn.execute("SELECT id, manifest FROM mm_asset3d WHERE manifest IS NOT NULL").fetchall():
        try:
            manifest = json.loads(row[1]) if isinstance(row[1], str) else row[1]
        except (TypeError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        nodes = manifest.get("nodes")
        changed = False
        if isinstance(nodes, dict):
            for node in nodes.values():
                if isinstance(node, dict) and node.get("kp_id") is not None:
                    try:
                        new_id = point_map.get(int(node["kp_id"]))
                    except (TypeError, ValueError):
                        continue
                    if new_id is not None and new_id != node["kp_id"]:
                        node["kp_id"] = new_id
                        changed = True
        if changed:
            conn.execute(
                "UPDATE mm_asset3d SET manifest=? WHERE id=?",
                (json.dumps(manifest, ensure_ascii=False), row[0]),
            )


def backup(db_path: Path) -> Path:
    """把库复制到 /tmp（项目目录不留备份文件）。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"backup-{stamp}-{db_path.name}"
    shutil.copy2(db_path, target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库 v2 结构迁移")
    parser.add_argument("--db", default=None, help="数据库路径（默认 server/data/mechmind.db）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="只输出计划与对账，不写库")
    group.add_argument("--apply", action="store_true", help="执行迁移（先备份到 /tmp）")
    args = parser.parse_args(argv)

    db_path = Path(args.db or DEFAULT_DB).resolve()
    if not db_path.is_file():
        print(f"数据库不存在：{db_path}")
        return 2
    if not args.apply:
        args.dry_run = True

    if args.apply:
        # 已经是 v2 结构就不再备份：重复执行不该在 /tmp 里堆无用的整库副本
        probe = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            columns = {
                row[1]
                for row in probe.execute("PRAGMA table_info(mm_knowledge_point)")
            }
        finally:
            probe.close()
        if "course_id" in columns:
            print("检测到已迁移，跳过备份。")
        else:
            target = backup(db_path)
            print(f"已备份到 {target}")
    report = migrate(db_path, apply=bool(args.apply))
    import json

    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
