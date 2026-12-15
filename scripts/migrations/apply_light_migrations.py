#!/usr/bin/env python3
"""SQLite 结构迁移（版本化、可重复执行、失败可恢复）。

背景
----
``SQLModel.metadata.create_all`` 只建缺失的表，不会给已有表补列。项目不引入
Alembic（保持零额外依赖），因此历史结构变更集中在这里：

* 每条迁移有独立版本号，成功后写入 ``mm_schema_migration``；
* 迁移与版本记录在**同一个事务**里提交：失败即回滚，重跑会从失败项继续；
* 已是目标结构的库会把对应版本记为已应用（幂等）；
* 补列只做"新增可空列/带默认值的 NOT NULL 列"这类安全场景。

应用启动**不再**隐式执行本脚本。升级已有数据库时先备份，再显式运行：

    docker compose run --rm api python scripts/migrations/apply_light_migrations.py --status
    docker compose run --rm api python scripts/migrations/apply_light_migrations.py

全新数据库的唯一索引由模型 ``app/models/user.py`` 里的 ``Index`` 随
``create_all`` 建立，不依赖本脚本。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
SERVER = PROJ / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

# 版本号 → (说明, [(表, 列, DDL), ...])
COLUMN_MIGRATIONS: dict[int, tuple[str, list[tuple[str, str, str]]]] = {
    1: ("用户令牌版本", [("mm_user", "token_version", "INTEGER NOT NULL DEFAULT 0")]),
    2: (
        "学习路径步骤理由",
        [("mm_learning_path_step", "reason", "VARCHAR(500) NOT NULL DEFAULT ''")],
    ),
    3: (
        "3D 资产目录与归属",
        [("mm_asset3d", "category_id", "INTEGER"), ("mm_asset3d", "owner_id", "INTEGER")],
    ),
    4: (
        "画像修订号与证据哈希",
        [
            ("mm_learning_profile", "revision", "INTEGER NOT NULL DEFAULT 0"),
            ("mm_learning_profile", "last_evidence_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ],
    ),
    5: (
        "课程分类与排序",
        [
            ("mm_course", "category", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("mm_course", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
        ],
    ),
    6: (
        "知识点章号/排序/状态",
        [
            ("mm_knowledge_point", "chapter_no", "INTEGER NOT NULL DEFAULT 0"),
            ("mm_knowledge_point", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
            ("mm_knowledge_point", "status", "VARCHAR(16) NOT NULL DEFAULT 'published'"),
        ],
    ),
    7: (
        "知识内容哈希/类型/状态/时间",
        [
            ("mm_knowledge_chunk", "content_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("mm_knowledge_chunk", "content_type", "VARCHAR(16) NOT NULL DEFAULT 'text'"),
            ("mm_knowledge_chunk", "quality_status", "VARCHAR(16) NOT NULL DEFAULT 'approved'"),
            ("mm_knowledge_chunk", "status", "VARCHAR(16) NOT NULL DEFAULT 'published'"),
            ("mm_knowledge_chunk", "token_count", "INTEGER NOT NULL DEFAULT 0"),
            (
                "mm_knowledge_chunk",
                "updated_at",
                "DATETIME NOT NULL DEFAULT '1970-01-01 00:00:00'",
            ),
        ],
    ),
    8: ("内容块知识点绑定", [("mm_content_block", "kp_id", "INTEGER")]),
    9: (
        "用户名大小写不敏感唯一索引",
        [],  # 特殊迁移，见 _apply_index_migration
    ),
    10: ("学习路径 active 唯一索引", []),
    11: ("知识内容哈希唯一索引", []),
    12: ("向量 (chunk, model, version) 唯一索引", []),
    13: ("删除已废弃的画像对话表", []),
    14: ("掌握度 (user, kp) 唯一索引（原子 upsert 依赖）", []),
    15: ("LLM 默认供应商唯一索引", []),
    16: ("用户邮箱大小写不敏感唯一索引", []),
    17: ("3D 目录同父级重名唯一索引", []),
    18: ("章节学习进度表 mm_knowledge_point_progress", []),
    19: ("知识内容在知识点内的教材顺序 order_index", []),
    20: ("课程负责人回填（owner_id 为空的课程归管理员）", []),
    21: ("知识点教材分组标签 group_label", []),
    22: ("删除已废弃的内容块表 mm_content_block", []),
    23: ("删除知识点简介列 description", []),
    24: ("FTS5 检索索引（mm_chunk_search / mm_chunk_fts）", []),
    25: ("班级教学工作台、教学任务与错题本表", []),
    26: ("虚拟实验中心：实验定义、知识点关联、学生实验记录与教学任务关联", []),
    27: ("知识点三维教学资源关联表 mm_knowledge_point_asset3d（旧单归属 kp_id 幂等回填）", []),
    28: ("Knowledge Engine 2.0：多粒度向量索引表与版本字段", []),
    29: ("删除 FTS5/BM25 词法检索索引", []),
}

MIGRATION_TABLE = "mm_schema_migration"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _ensure_version_table(conn) -> None:
    conn.exec_driver_sql(
        f"""
        CREATE TABLE IF NOT EXISTS {MIGRATION_TABLE} (
            version INTEGER PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            applied_at DATETIME NOT NULL
        )
        """
    )


def _applied_versions(conn) -> dict[int, str]:
    rows = conn.exec_driver_sql(
        f"SELECT version, applied_at FROM {MIGRATION_TABLE} ORDER BY version"
    ).fetchall()
    return {int(row[0]): str(row[1]) for row in rows}


def _table_columns(conn, table: str) -> set[str] | None:
    rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
    if not rows:
        return None
    return {str(row[1]) for row in rows}


def _record(conn, version: int, name: str) -> None:
    conn.exec_driver_sql(
        f"INSERT INTO {MIGRATION_TABLE}(version, name, applied_at) VALUES (?,?,?)",
        (version, name, _now()),
    )


KEEP_PROFILE_MESSAGES = False
PURGE_CONTENT_BLOCKS = False


def _export_table(conn, table: str) -> None:
    """DROP 前把旧表导出为 JSON 快照（默认 ``server/data/migration_backups``）。

    备份必须落在**挂载卷里**：迁移通常在 ``docker compose run --rm`` 的一次性容器中执行，
    写到 ``/tmp`` 会随容器删除一起消失。``server/data`` 是 bind mount，写在里面宿主可见。

    审计 P0-1：v13 直接 DROP 旧画像对话表，没有备份。导出是兜底，不是恢复路径；
    需要保留数据时用 ``--keep-profile-messages`` 跳过删除。
    """
    import json
    import os

    rows = conn.exec_driver_sql(f"SELECT * FROM {table}").fetchall()
    if not rows:
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(
        os.environ.get("MECHMIND_MIGRATION_BACKUP_DIR", str(PROJ / "server" / "data" / "migration_backups"))
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{table}_{stamp}.json"
    columns = [str(item[0]) for item in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()]
    payload = [dict(zip(columns, [str(value) if value is not None else None for value in row])) for row in rows]
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[INFO] 已导出 {table} → {target}（{len(rows)} 行）", file=sys.stderr)


def _apply_order_index_migration(conn, version: int, name: str) -> list[str]:
    """P1-3：给内容关联补教材顺序列并按 chunk_id 回填。"""
    names = _table_columns(conn, "mm_chunk_knowledge_point")
    if names is None:
        raise RuntimeError("表 mm_chunk_knowledge_point 不存在，请先启动应用完成建表")
    changed: list[str] = []
    if "order_index" not in names:
        conn.exec_driver_sql(
            "ALTER TABLE mm_chunk_knowledge_point ADD COLUMN order_index INTEGER NOT NULL DEFAULT 0"
        )
        changed.append("mm_chunk_knowledge_point.order_index")
    # 回填：历史数据没有显式顺序，chunk_id 自增顺序就是导入顺序
    backfilled = conn.exec_driver_sql(
        "UPDATE mm_chunk_knowledge_point SET order_index = chunk_id "
        "WHERE order_index = 0 OR order_index IS NULL"
    ).rowcount
    if backfilled:
        changed.append(f"backfill order_index={backfilled}")
    # 旧库已有同名两列索引 (kp_id, relation_type)：IF NOT EXISTS 会直接跳过，
    # 索引永远停在两列。必须先比对列，不一致就重建。
    if _index_columns(conn, "mm_chunk_knowledge_point", "ix_mm_chunk_kp_kp") != [
        "kp_id",
        "relation_type",
        "order_index",
    ]:
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_mm_chunk_kp_kp")
        conn.exec_driver_sql(
            "CREATE INDEX ix_mm_chunk_kp_kp "
            "ON mm_chunk_knowledge_point(kp_id, relation_type, order_index)"
        )
        changed.append("ix_mm_chunk_kp_kp(kp_id, relation_type, order_index)")
    _record(conn, version, name)
    return changed


def _apply_owner_backfill_migration(conn, version: int, name: str) -> list[str]:
    """P1-7：把 owner_id 为空的课程回填给管理员。"""
    if _table_columns(conn, "mm_course") is None:
        raise RuntimeError("表 mm_course 不存在，请先启动应用完成建表")
    admin = conn.exec_driver_sql(
        "SELECT id FROM mm_user WHERE role='admin' ORDER BY id LIMIT 1"
    ).fetchone()
    if admin is None:
        raise RuntimeError("没有管理员账号，无法回填课程负责人；请先创建管理员")
    cur = conn.exec_driver_sql(
        "UPDATE mm_course SET owner_id=? WHERE owner_id IS NULL", (int(admin[0]),)
    )
    changed = [f"owner_id<={admin[0]} ×{cur.rowcount}"] if cur.rowcount else []
    _record(conn, version, name)
    return changed


def _apply_group_label_migration(conn, version: int, name: str) -> list[str]:
    """P2-24：工程力学两本教材共用一门课，用 group_label 区分重复章号。"""
    names = _table_columns(conn, "mm_knowledge_point")
    if names is None:
        raise RuntimeError("表 mm_knowledge_point 不存在，请先启动应用完成建表")
    changed: list[str] = []
    if "group_label" not in names:
        conn.exec_driver_sql(
            "ALTER TABLE mm_knowledge_point ADD COLUMN group_label VARCHAR(64) NOT NULL DEFAULT ''"
        )
        changed.append("mm_knowledge_point.group_label")
    updates = (
        ("理论力学", "%（理力）%"),
        ("材料力学", "%（材力）%"),
    )
    for label, pattern in updates:
        cur = conn.exec_driver_sql(
            "UPDATE mm_knowledge_point SET group_label=? "
            "WHERE (group_label IS NULL OR group_label='') AND title LIKE ?",
            (label, pattern),
        )
        if cur.rowcount:
            changed.append(f"{label} ×{cur.rowcount}")
    _record(conn, version, name)
    return changed


def _apply_content_block_drop_migration(conn, version: int, name: str) -> list[str]:
    """P2-15：删除已无调用方的内容块表；非空时必须显式确认。"""
    names = _table_columns(conn, "mm_content_block")
    if names is None:
        _record(conn, version, name)
        return []
    count = int(conn.exec_driver_sql("SELECT COUNT(*) FROM mm_content_block").fetchone()[0])
    if count and not PURGE_CONTENT_BLOCKS:
        raise RuntimeError(
            f"mm_content_block 仍有 {count} 行数据；确认可丢弃后加 "
            "--purge-content-blocks 重跑，或先备份该表"
        )
    if count:
        _export_table(conn, "mm_content_block")
    conn.exec_driver_sql("DROP TABLE mm_content_block")
    _record(conn, version, name)
    return [f"drop mm_content_block（{count} 行）"]


def _apply_point_description_drop_migration(conn, version: int, name: str) -> list[str]:
    """删除章级知识点的 description 列。

    165 个知识点的简介全为空串，前端只能显示"本章暂无简介"这类占位文案；
    简介不参与教学，也不再参与资源生成的提示词，整列删除而不是留着空字段。
    """
    names = _table_columns(conn, "mm_knowledge_point")
    if names is None:
        raise RuntimeError("表 mm_knowledge_point 不存在，请先启动应用完成建表")
    changed: list[str] = []
    if "description" in names:
        conn.exec_driver_sql("ALTER TABLE mm_knowledge_point DROP COLUMN description")
        changed.append("drop mm_knowledge_point.description")
    _record(conn, version, name)
    return changed


def _apply_legacy_fts5_noop(conn, version: int, name: str) -> list[str]:
    """v24 词法索引已废弃：不再建立 FTS5 表；仅记录版本以兼容历史版本链。"""
    _record(conn, version, name)
    return ["FTS5 已废弃（不再建立词法索引）"]


def _apply_knowledge_engine_v2_migration(conn, version: int, name: str) -> list[str]:
    """v28：Knowledge Engine 2.0 多粒度向量表与版本字段（幂等）。

    - 扩展 ``mm_chunk_vector`` 为知识单元级向量表（编码配置/内容/索引版本与状态）；
    - 新建 ``mm_knowledge_point_vector``（知识点聚合向量）与
      ``mm_semantic_segment``（语义片段 + 父子上下文 + 向量）；
    - 旧向量行按当前 Granite 编码配置回填版本字段，内容已不匹配的标记 stale，
      不删除任何业务数据；索引本体仍由 ``scripts/ops/cli.py index-build`` 补齐。
    """
    changed: list[str] = []
    required = ("mm_knowledge_chunk", "mm_chunk_vector", "mm_knowledge_index", "mm_knowledge_point", "mm_course")
    for table in required:
        if _table_columns(conn, table) is None:
            raise RuntimeError(f"表 {table} 不存在，请先启动应用完成建表")

    chunk_vector_columns = _table_columns(conn, "mm_chunk_vector") or set()
    additions = [
        ("encoding_config_version", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("content_version", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("index_version", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("knowledge_point_ids", "TEXT NOT NULL DEFAULT '[]'"),
        ("status", "VARCHAR(16) NOT NULL DEFAULT 'ready'"),
    ]
    for column, ddl in additions:
        if column not in chunk_vector_columns:
            conn.exec_driver_sql(f"ALTER TABLE mm_chunk_vector ADD COLUMN {column} {ddl}")
            changed.append(f"mm_chunk_vector.{column}")

    index_columns = _table_columns(conn, "mm_knowledge_index") or set()
    for column, ddl in (
        ("encoding_config_version", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("index_version", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ):
        if column not in index_columns:
            conn.exec_driver_sql(f"ALTER TABLE mm_knowledge_index ADD COLUMN {column} {ddl}")
            changed.append(f"mm_knowledge_index.{column}")

    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS mm_knowledge_point_vector (
            id INTEGER PRIMARY KEY,
            kp_id INTEGER NOT NULL REFERENCES mm_knowledge_point(id) ON DELETE CASCADE,
            course_id INTEGER NOT NULL REFERENCES mm_course(id) ON DELETE CASCADE,
            model_name VARCHAR(128) NOT NULL DEFAULT '',
            model_version VARCHAR(64) NOT NULL DEFAULT '',
            embedding_dimension INTEGER NOT NULL DEFAULT 384,
            encoding_config_version VARCHAR(64) NOT NULL DEFAULT '',
            content_version VARCHAR(64) NOT NULL DEFAULT '',
            index_version VARCHAR(64) NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            source_chunk_count INTEGER NOT NULL DEFAULT 0,
            vector_data BLOB NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'ready',
            encoded_at DATETIME NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """
    )
    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS mm_semantic_segment (
            id INTEGER PRIMARY KEY,
            chunk_id INTEGER NOT NULL REFERENCES mm_knowledge_chunk(id) ON DELETE CASCADE,
            parent_knowledge_id INTEGER NOT NULL DEFAULT 0,
            knowledge_point_ids TEXT NOT NULL DEFAULT '[]',
            segment_index INTEGER NOT NULL DEFAULT 0,
            original_content TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            context TEXT NOT NULL DEFAULT '{}',
            heading_path VARCHAR(1000) NOT NULL DEFAULT '',
            content_hash VARCHAR(64) NOT NULL DEFAULT '',
            char_count INTEGER NOT NULL DEFAULT 0,
            token_count INTEGER NOT NULL DEFAULT 0,
            model_name VARCHAR(128) NOT NULL DEFAULT '',
            model_version VARCHAR(64) NOT NULL DEFAULT '',
            embedding_dimension INTEGER NOT NULL DEFAULT 384,
            encoding_config_version VARCHAR(64) NOT NULL DEFAULT '',
            content_version VARCHAR(64) NOT NULL DEFAULT '',
            index_version VARCHAR(64) NOT NULL DEFAULT '',
            vector_data BLOB NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'ready',
            encoded_at DATETIME NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """
    )
    for ddl in (
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_kp_vector ON mm_knowledge_point_vector(kp_id, model_name, model_version)",
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_vector_model ON mm_knowledge_point_vector(model_name, model_version)",
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_vector_status ON mm_knowledge_point_vector(status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_vector_course ON mm_knowledge_point_vector(course_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_semantic_segment ON mm_semantic_segment(chunk_id, segment_index, model_name, model_version)",
        "CREATE INDEX IF NOT EXISTS ix_mm_semantic_segment_parent ON mm_semantic_segment(chunk_id, segment_index)",
        "CREATE INDEX IF NOT EXISTS ix_mm_semantic_segment_kp_parent ON mm_semantic_segment(parent_knowledge_id)",
        "CREATE INDEX IF NOT EXISTS ix_mm_semantic_segment_model ON mm_semantic_segment(model_name, model_version)",
        "CREATE INDEX IF NOT EXISTS ix_mm_semantic_segment_status ON mm_semantic_segment(status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_chunk_vector_status ON mm_chunk_vector(status)",
    ):
        conn.exec_driver_sql(ddl)

    # 旧向量行：与 Granite 当前编码配置一致可复用（同一模型/Tokenizer/CLS/L2/分桶），
    # 内容已变或内容不可见/非 approved 的标记 stale，重建前不会被检索使用。
    conn.exec_driver_sql(
        """
        UPDATE mm_chunk_vector
        SET encoding_config_version = CASE WHEN encoding_config_version = '' THEN 'granite-r2-cls384-l2-v1'
                                          ELSE encoding_config_version END,
            content_version = CASE WHEN content_version = '' THEN content_hash ELSE content_version END,
            index_version = CASE WHEN index_version = '' THEN 'legacy-v27' ELSE index_version END
        WHERE model_name = 'ibm-granite/granite-embedding-97m-multilingual-r2'
          AND model_version = 'r2'
        """
    )
    conn.exec_driver_sql(
        """
        UPDATE mm_chunk_vector
        SET status = 'stale'
        WHERE NOT EXISTS (
            SELECT 1 FROM mm_knowledge_chunk k
            WHERE k.id = mm_chunk_vector.chunk_id
              AND k.content_hash = mm_chunk_vector.content_hash
              AND k.status = 'published'
              AND k.quality_status = 'approved'
        ) OR dimension <> 384
          OR model_name <> 'ibm-granite/granite-embedding-97m-multilingual-r2'
          OR model_version <> 'r2'
        """
    )
    # 回填知识单元向量快照中的关联知识点 id（JSON 数组；归属仍以关联表为准）
    import json as _json

    link_rows = conn.exec_driver_sql(
        "SELECT chunk_id, kp_id FROM mm_chunk_knowledge_point ORDER BY chunk_id, kp_id"
    ).fetchall()
    link_map: dict[int, list[int]] = {}
    for chunk_id, kp_id in link_rows:
        link_map.setdefault(int(chunk_id), []).append(int(kp_id))
    if link_map:
        conn.exec_driver_sql("DROP TABLE IF EXISTS temp._kp_backfill")
        conn.exec_driver_sql(
            "CREATE TEMP TABLE _kp_backfill (chunk_id INTEGER PRIMARY KEY, kp_json TEXT NOT NULL)"
        )
        for cid, kps in link_map.items():
            conn.exec_driver_sql(
                "INSERT INTO temp._kp_backfill(chunk_id, kp_json) VALUES (?, ?)",
                (cid, _json.dumps(sorted(set(kps)))),
            )
        conn.exec_driver_sql(
            "UPDATE mm_chunk_vector SET knowledge_point_ids = "
            "(SELECT kp_json FROM temp._kp_backfill b WHERE b.chunk_id = mm_chunk_vector.chunk_id) "
            "WHERE chunk_id IN (SELECT chunk_id FROM temp._kp_backfill) "
            "AND (knowledge_point_ids = '[]' OR knowledge_point_ids = '')"
        )
        conn.exec_driver_sql("DELETE FROM temp._kp_backfill")
    changed.append("回填旧向量版本/关联字段并标记不一致向量 stale")
    _record(conn, version, name)
    return changed


def _apply_drop_fts5_migration(conn, version: int, name: str) -> list[str]:
    """v29：删除 FTS5/BM25 词法检索索引与旧索引台账记录（业务数据不动）。"""
    changed: list[str] = []
    for trigger in ("mm_chunk_search_ai", "mm_chunk_search_ad", "mm_chunk_search_au"):
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger}")
    for table in ("mm_chunk_fts_vocab", "mm_chunk_fts", "mm_chunk_search"):
        exists = conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (table,)
        ).fetchone()
        if exists:
            conn.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
            changed.append(f"drop {table}")
    if _table_columns(conn, "mm_knowledge_index") is not None:
        removed = conn.exec_driver_sql(
            "DELETE FROM mm_knowledge_index WHERE index_type IN ('bm25','embedding')"
        ).rowcount
        if removed:
            changed.append(f"清理旧索引台账 {removed} 条")
    _record(conn, version, name)
    return changed


def _apply_column_migration(conn, version: int, name: str, columns: list[tuple[str, str, str]]) -> list[str]:
    """补列；返回实际执行的变更描述（空列表表示已满足）。"""
    changed: list[str] = []
    for table, column, ddl in columns:
        names = _table_columns(conn, table)
        if names is None:
            # 表还不存在：可能应用尚未建表；不记录版本，等建表后重跑。
            raise RuntimeError(f"表 {table} 不存在，请先启动应用完成建表再迁移")
        if column in names:
            continue
        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        changed.append(f"{table}.{column}")
    _record(conn, version, name)
    return changed


def _apply_index_migration(conn, version: int, name: str) -> list[str]:
    """建用户名唯一索引；已有重复数据时明确失败，避免带病运行。"""
    names = _table_columns(conn, "mm_user")
    if names is None:
        raise RuntimeError("表 mm_user 不存在，请先启动应用完成建表再迁移")
    duplicates = conn.exec_driver_sql(
        "SELECT lower(username), COUNT(*) AS n FROM mm_user "
        "GROUP BY lower(username) HAVING n > 1 LIMIT 5"
    ).fetchall()
    if duplicates:
        sample = "，".join(f"{row[0]!r}×{row[1]}" for row in duplicates)
        raise RuntimeError(
            "存在大小写不敏感的重名用户，无法建立唯一索引："
            f"{sample}。请先合并/改名后重跑本脚本。"
        )
    existing = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='index' AND name='ux_mm_user_username_lower'"
    ).fetchone()
    changed: list[str] = []
    if existing is None:
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX ux_mm_user_username_lower ON mm_user(lower(username))"
        )
        changed.append("ux_mm_user_username_lower")
    _record(conn, version, name)
    return changed


def _index_columns(conn, table: str, index: str) -> list[str]:
    rows = conn.exec_driver_sql(f"PRAGMA index_info({index})").fetchall()
    return [str(row[2]) for row in rows]


def _has_unique_index(conn, table: str, columns: list[str]) -> bool:
    index_rows = conn.exec_driver_sql(f"PRAGMA index_list({table})").fetchall()
    for row in index_rows:
        name, unique = str(row[1]), int(row[2])
        if not unique or name.startswith("sqlite_autoindex"):
            # autoindex 也要看：迁移脚本建的命名约束在 SQLite 里就是 autoindex。
            if not unique:
                continue
        if _index_columns(conn, table, name) == columns:
            return True
    return False


def _apply_unique_index_migration(conn, version: int, name: str) -> list[str]:
    """补齐模型里声明、但旧库可能缺失的唯一索引。"""
    changed: list[str] = []
    if version == 10:
        duplicates = conn.exec_driver_sql(
            "SELECT user_id, course_uuid, COUNT(*) AS n FROM mm_learning_path "
            "WHERE status='active' GROUP BY user_id, course_uuid HAVING n > 1 LIMIT 5"
        ).fetchall()
        if duplicates:
            sample = "，".join(f"user={r[0]} course={r[1]}×{r[2]}" for r in duplicates)
            raise RuntimeError(f"存在多条 active 路径，无法建立唯一索引：{sample}")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_path_active "
            "ON mm_learning_path(user_id, course_uuid) WHERE status='active'"
        )
        changed.append("ux_mm_path_active")
    elif version == 11:
        # pre-v7 旧库补列后 content_hash 全是空串：先按正文回填，再建唯一索引。
        # 不回填会让任何内容 >=2 条的旧库稳定失败在 v11（审计 P1-6）。
        from app.models.knowledge import content_hash as compute_hash

        rows = conn.exec_driver_sql(
            "SELECT id, content FROM mm_knowledge_chunk "
            "WHERE content_hash IS NULL OR content_hash = ''"
        ).fetchall()
        for chunk_id, content in rows:
            conn.exec_driver_sql(
                "UPDATE mm_knowledge_chunk SET content_hash=? WHERE id=?",
                (compute_hash(content or ""), int(chunk_id)),
            )
        duplicates = conn.exec_driver_sql(
            "SELECT content_hash, COUNT(*) AS n FROM mm_knowledge_chunk "
            "GROUP BY content_hash HAVING n > 1 LIMIT 5"
        ).fetchall()
        if duplicates:
            sample = "，".join(f"{str(r[0])[:12]}…×{r[1]}" for r in duplicates)
            raise RuntimeError(f"存在重复正文哈希，无法建立唯一索引：{sample}")
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_mm_chunk_content_hash")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_chunk_content_hash "
            "ON mm_knowledge_chunk(content_hash)"
        )
        changed.append("ux_mm_chunk_content_hash")
    elif version == 12:
        if not _has_unique_index(conn, "mm_chunk_vector", ["chunk_id", "model_name", "model_version"]):
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_chunk_vector "
                "ON mm_chunk_vector(chunk_id, model_name, model_version)"
            )
            changed.append("ux_mm_chunk_vector")
    elif version == 13:
        table = conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='mm_profile_message'"
        ).fetchone()
        if table is not None:
            if KEEP_PROFILE_MESSAGES:
                print(
                    "[SKIP] v13 保留 mm_profile_message（--keep-profile-messages）；"
                    "后续仍可重新执行本脚本删除。",
                    file=sys.stderr,
                )
            else:
                _export_table(conn, "mm_profile_message")
                conn.exec_driver_sql("DROP TABLE mm_profile_message")
                changed.append("export+drop mm_profile_message")
    elif version == 14:
        # 掌握度用 INSERT ... ON CONFLICT(user_id, kp_id) 原子更新；旧库若没有
        # 唯一索引，upsert 会直接报 "ON CONFLICT clause does not match"。
        # 有重复行时明确失败，先人工合并再迁移，不能悄悄丢学习记录。
        duplicates = conn.exec_driver_sql(
            "SELECT user_id, kp_id, COUNT(*) AS n FROM mm_mastery_record "
            "GROUP BY user_id, kp_id HAVING n > 1 LIMIT 5"
        ).fetchall()
        if duplicates:
            sample = "，".join(f"user={r[0]} kp={r[1]}×{r[2]}" for r in duplicates)
            raise RuntimeError(f"存在重复掌握度记录，无法建立唯一索引：{sample}")
        if not _has_unique_index(conn, "mm_mastery_record", ["user_id", "kp_id"]):
            conn.exec_driver_sql("DROP INDEX IF EXISTS ix_mm_mastery_user_kp")
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_mm_mastery_user_kp "
                "ON mm_mastery_record(user_id, kp_id)"
            )
            changed.append("ix_mm_mastery_user_kp")
    elif version == 15:
        duplicates = conn.exec_driver_sql(
            "SELECT id, name FROM mm_llm_provider WHERE is_default = 1 "
            "ORDER BY id LIMIT 5"
        ).fetchall()
        if len(duplicates) > 1:
            sample = "，".join(f"id={r[0]} {r[1]!r}" for r in duplicates)
            raise RuntimeError(f"存在多个默认供应商，请先保留一个：{sample}")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_llm_provider_default "
            "ON mm_llm_provider(is_default) WHERE is_default = 1"
        )
        changed.append("ux_mm_llm_provider_default")
    elif version == 16:
        duplicates = conn.exec_driver_sql(
            "SELECT lower(email), COUNT(*) AS n FROM mm_user "
            "GROUP BY lower(email) HAVING n > 1 LIMIT 5"
        ).fetchall()
        if duplicates:
            sample = "，".join(f"{r[0]!r}×{r[1]}" for r in duplicates)
            raise RuntimeError(f"存在大小写不敏感的重名邮箱，无法建立唯一索引：{sample}")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_user_email_lower "
            "ON mm_user(lower(email))"
        )
        changed.append("ux_mm_user_email_lower")
    elif version == 17:
        root_dup = conn.exec_driver_sql(
            "SELECT name, COUNT(*) AS n FROM mm_asset_category "
            "WHERE parent_id IS NULL GROUP BY name HAVING n > 1 LIMIT 5"
        ).fetchall()
        child_dup = conn.exec_driver_sql(
            "SELECT parent_id, name, COUNT(*) AS n FROM mm_asset_category "
            "WHERE parent_id IS NOT NULL GROUP BY parent_id, name "
            "HAVING n > 1 LIMIT 5"
        ).fetchall()
        if root_dup or child_dup:
            raise RuntimeError("3D 目录存在同父级重名，请先清理再迁移")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_asset_category_root "
            "ON mm_asset_category(name) WHERE parent_id IS NULL"
        )
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_asset_category_child "
            "ON mm_asset_category(parent_id, name) WHERE parent_id IS NOT NULL"
        )
        changed.append("ux_mm_asset_category_root, ux_mm_asset_category_child")
    _record(conn, version, name)
    return changed


def _apply_progress_table_migration(conn, version: int, name: str) -> list[str]:
    """建章节学习进度表（v18）。

    ``SQLModel.metadata.create_all`` 会在应用启动时补建缺失的表，因此这一步对
    新库是空操作；它的价值在于**不启动应用也能升级**：表结构与
    ``app.models.progress.KnowledgePointProgress`` 保持一致，唯一索引保证
    ``(user_id, knowledge_point_id)`` 一人一章一条记录。

    表已存在时只补缺失的唯一索引，绝不清空已有学习记录。
    """
    changed: list[str] = []
    table = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='mm_knowledge_point_progress'"
    ).fetchone()
    if table is None:
        conn.exec_driver_sql(
            """
            CREATE TABLE mm_knowledge_point_progress (
                id INTEGER NOT NULL PRIMARY KEY,
                user_id INTEGER NOT NULL,
                knowledge_point_id INTEGER NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'in_progress',
                first_accessed_at DATETIME NOT NULL,
                last_accessed_at DATETIME NOT NULL,
                completed_at DATETIME,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(user_id) REFERENCES mm_user (id) ON DELETE CASCADE,
                FOREIGN KEY(knowledge_point_id) REFERENCES mm_knowledge_point (id) ON DELETE CASCADE
            )
            """
        )
        changed.append("create mm_knowledge_point_progress")
    if not _has_unique_index(
        conn, "mm_knowledge_point_progress", ["user_id", "knowledge_point_id"]
    ):
        # 有重复记录时不能建唯一索引：明确失败让人工合并，不悄悄丢学习记录
        duplicates = conn.exec_driver_sql(
            "SELECT user_id, knowledge_point_id, COUNT(*) AS n "
            "FROM mm_knowledge_point_progress "
            "GROUP BY user_id, knowledge_point_id HAVING n > 1 LIMIT 5"
        ).fetchall()
        if duplicates:
            sample = "，".join(f"user={r[0]} kp={r[1]}×{r[2]}" for r in duplicates)
            raise RuntimeError(f"存在重复的章节进度记录，无法建立唯一索引：{sample}")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX ux_mm_kp_progress_user_kp "
            "ON mm_knowledge_point_progress(user_id, knowledge_point_id)"
        )
        changed.append("ux_mm_kp_progress_user_kp")
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_progress_user_status "
        "ON mm_knowledge_point_progress(user_id, status)"
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_progress_kp "
        "ON mm_knowledge_point_progress(knowledge_point_id)"
    )
    _record(conn, version, name)
    return changed


def _apply_teaching_tables_migration(conn, version: int, name: str) -> list[str]:
    """建教学组织、教学任务与错题本相关表（v25）。

    与 ``app/models`` 中 SQLModel 定义逐列对应，保证不启动应用也能完成迁移；
    已有表只补索引，不删改任何现有数据。重复执行幂等。
    """
    changed: list[str] = []
    table_statements: dict[str, str] = {
        "mm_academic_term": """
            CREATE TABLE IF NOT EXISTS mm_academic_term (
                id INTEGER NOT NULL PRIMARY KEY,
                academic_year VARCHAR(32) NOT NULL,
                term_name VARCHAR(64) NOT NULL,
                start_date DATE,
                end_date DATE,
                status VARCHAR(16) NOT NULL DEFAULT 'active',
                created_at DATETIME NOT NULL,
                CONSTRAINT ux_mm_term_year_name UNIQUE (academic_year, term_name)
            )
        """,
        "mm_student_cohort": """
            CREATE TABLE IF NOT EXISTS mm_student_cohort (
                id INTEGER NOT NULL PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                cohort_code VARCHAR(64) NOT NULL,
                major VARCHAR(120) NOT NULL DEFAULT '',
                grade VARCHAR(32) NOT NULL DEFAULT '',
                enrollment_year INTEGER,
                status VARCHAR(16) NOT NULL DEFAULT 'active',
                created_at DATETIME NOT NULL
            )
        """,
        "mm_cohort_member": """
            CREATE TABLE IF NOT EXISTS mm_cohort_member (
                id INTEGER NOT NULL PRIMARY KEY,
                cohort_id INTEGER NOT NULL REFERENCES mm_student_cohort (id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                joined_at DATETIME NOT NULL,
                left_at DATETIME,
                status VARCHAR(16) NOT NULL DEFAULT 'active'
            )
        """,
        "mm_course_offering": """
            CREATE TABLE IF NOT EXISTS mm_course_offering (
                id INTEGER NOT NULL PRIMARY KEY,
                course_id INTEGER NOT NULL REFERENCES mm_course (id) ON DELETE CASCADE,
                term_id INTEGER NOT NULL REFERENCES mm_academic_term (id) ON DELETE CASCADE,
                section_name VARCHAR(64) NOT NULL,
                name VARCHAR(200) NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                enrollment_code VARCHAR(64) NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'active',
                start_date DATE,
                end_date DATE,
                created_by INTEGER REFERENCES mm_user (id) ON DELETE SET NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT ux_mm_offering_section UNIQUE (course_id, term_id, section_name)
            )
        """,
        "mm_course_offering_cohort": """
            CREATE TABLE IF NOT EXISTS mm_course_offering_cohort (
                id INTEGER NOT NULL PRIMARY KEY,
                offering_id INTEGER NOT NULL REFERENCES mm_course_offering (id) ON DELETE CASCADE,
                cohort_id INTEGER NOT NULL REFERENCES mm_student_cohort (id) ON DELETE CASCADE,
                created_at DATETIME NOT NULL,
                CONSTRAINT ux_mm_offering_cohort UNIQUE (offering_id, cohort_id)
            )
        """,
        "mm_course_offering_teacher": """
            CREATE TABLE IF NOT EXISTS mm_course_offering_teacher (
                id INTEGER NOT NULL PRIMARY KEY,
                offering_id INTEGER NOT NULL REFERENCES mm_course_offering (id) ON DELETE CASCADE,
                teacher_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                teaching_role VARCHAR(16) NOT NULL DEFAULT 'instructor',
                assigned_at DATETIME NOT NULL,
                ended_at DATETIME,
                is_active BOOLEAN NOT NULL DEFAULT 1
            )
        """,
        "mm_course_offering_member": """
            CREATE TABLE IF NOT EXISTS mm_course_offering_member (
                id INTEGER NOT NULL PRIMARY KEY,
                offering_id INTEGER NOT NULL REFERENCES mm_course_offering (id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                enrollment_source VARCHAR(16) NOT NULL DEFAULT 'manual',
                enrolled_at DATETIME NOT NULL,
                withdrawn_at DATETIME,
                status VARCHAR(16) NOT NULL DEFAULT 'active',
                CONSTRAINT ux_mm_offering_member UNIQUE (offering_id, student_id)
            )
        """,
        "mm_teaching_task": """
            CREATE TABLE IF NOT EXISTS mm_teaching_task (
                id INTEGER NOT NULL PRIMARY KEY,
                offering_id INTEGER NOT NULL REFERENCES mm_course_offering (id) ON DELETE CASCADE,
                task_type VARCHAR(16) NOT NULL,
                title VARCHAR(300) NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                knowledge_point_id INTEGER REFERENCES mm_knowledge_point (id) ON DELETE SET NULL,
                start_at DATETIME,
                due_at DATETIME,
                status VARCHAR(16) NOT NULL DEFAULT 'draft',
                max_attempts INTEGER NOT NULL DEFAULT 1,
                total_points FLOAT NOT NULL DEFAULT 100.0,
                rubric_json JSON NOT NULL DEFAULT '[]',
                allow_resubmission BOOLEAN NOT NULL DEFAULT 0,
                created_by INTEGER REFERENCES mm_user (id) ON DELETE SET NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                published_at DATETIME
            )
        """,
        "mm_teaching_task_question": """
            CREATE TABLE IF NOT EXISTS mm_teaching_task_question (
                id INTEGER NOT NULL PRIMARY KEY,
                task_id INTEGER NOT NULL REFERENCES mm_teaching_task (id) ON DELETE CASCADE,
                quiz_item_id INTEGER NOT NULL REFERENCES mm_quiz_item (id) ON DELETE CASCADE,
                points FLOAT NOT NULL DEFAULT 1.0,
                order_index INTEGER NOT NULL DEFAULT 1,
                CONSTRAINT ux_mm_task_question UNIQUE (task_id, quiz_item_id)
            )
        """,
        "mm_teaching_task_participation": """
            CREATE TABLE IF NOT EXISTS mm_teaching_task_participation (
                id INTEGER NOT NULL PRIMARY KEY,
                task_id INTEGER NOT NULL REFERENCES mm_teaching_task (id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                status VARCHAR(16) NOT NULL DEFAULT 'not_started',
                started_at DATETIME,
                submitted_at DATETIME,
                completed_at DATETIME,
                updated_at DATETIME NOT NULL,
                CONSTRAINT ux_mm_task_participation UNIQUE (task_id, student_id)
            )
        """,
        "mm_teaching_task_submission": """
            CREATE TABLE IF NOT EXISTS mm_teaching_task_submission (
                id INTEGER NOT NULL PRIMARY KEY,
                task_id INTEGER NOT NULL REFERENCES mm_teaching_task (id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                submission_no INTEGER NOT NULL DEFAULT 1,
                answer_text TEXT NOT NULL DEFAULT '',
                attachment_refs JSON NOT NULL DEFAULT '[]',
                submitted_at DATETIME NOT NULL,
                grading_status VARCHAR(16) NOT NULL DEFAULT 'pending',
                ai_score_ratio FLOAT,
                teacher_score_ratio FLOAT,
                final_score FLOAT,
                rubric_result_json JSON NOT NULL DEFAULT '{}',
                ai_feedback TEXT NOT NULL DEFAULT '',
                teacher_feedback TEXT NOT NULL DEFAULT '',
                graded_by INTEGER REFERENCES mm_user (id) ON DELETE SET NULL,
                graded_at DATETIME,
                quiz_attempt_id INTEGER REFERENCES mm_quiz_attempt (id) ON DELETE SET NULL,
                created_at DATETIME NOT NULL,
                CONSTRAINT ux_mm_task_submission_no UNIQUE (task_id, student_id, submission_no)
            )
        """,
        "mm_wrong_question": """
            CREATE TABLE IF NOT EXISTS mm_wrong_question (
                id INTEGER NOT NULL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                quiz_item_id INTEGER NOT NULL REFERENCES mm_quiz_item (id) ON DELETE CASCADE,
                first_wrong_attempt_id INTEGER REFERENCES mm_quiz_attempt (id) ON DELETE SET NULL,
                latest_wrong_attempt_id INTEGER REFERENCES mm_quiz_attempt (id) ON DELETE SET NULL,
                wrong_count INTEGER NOT NULL DEFAULT 1,
                consecutive_correct_count INTEGER NOT NULL DEFAULT 0,
                review_status VARCHAR(16) NOT NULL DEFAULT 'new',
                first_wrong_at DATETIME NOT NULL,
                last_wrong_at DATETIME NOT NULL,
                last_reviewed_at DATETIME,
                mastered_at DATETIME,
                updated_at DATETIME NOT NULL,
                CONSTRAINT ux_mm_wrong_user_item UNIQUE (user_id, quiz_item_id)
            )
        """,
    }
    for table, ddl in table_statements.items():
        exists = conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists is None:
            conn.exec_driver_sql(ddl)
            changed.append(f"create {table}")
    index_statements = [
        "CREATE INDEX IF NOT EXISTS ix_mm_term_status ON mm_academic_term(status)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_mm_cohort_code ON mm_student_cohort(cohort_code)",
        "CREATE INDEX IF NOT EXISTS ix_mm_cohort_status ON mm_student_cohort(status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_cohort_member_cohort ON mm_cohort_member(cohort_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_cohort_member_user ON mm_cohort_member(user_id, status)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_cohort_member_active_user ON mm_cohort_member(user_id) WHERE status = 'active'",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_mm_course_offering_enrollment_code ON mm_course_offering(enrollment_code)",
        "CREATE INDEX IF NOT EXISTS ix_mm_offering_term ON mm_course_offering(term_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_offering_course ON mm_course_offering(course_id)",
        "CREATE INDEX IF NOT EXISTS ix_mm_offering_teacher_offering ON mm_course_offering_teacher(offering_id, is_active)",
        "CREATE INDEX IF NOT EXISTS ix_mm_offering_teacher_teacher ON mm_course_offering_teacher(teacher_id, is_active)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_offering_teacher_active ON mm_course_offering_teacher(offering_id, teacher_id) WHERE is_active = 1",
        "CREATE INDEX IF NOT EXISTS ix_mm_offering_member_offering ON mm_course_offering_member(offering_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_offering_member_student ON mm_course_offering_member(student_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_teaching_task_offering ON mm_teaching_task(offering_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_teaching_task_type ON mm_teaching_task(task_type)",
        "CREATE INDEX IF NOT EXISTS ix_mm_teaching_task_due ON mm_teaching_task(due_at)",
        "CREATE INDEX IF NOT EXISTS ix_mm_task_question_task ON mm_teaching_task_question(task_id, order_index)",
        "CREATE INDEX IF NOT EXISTS ix_mm_task_participation_student ON mm_teaching_task_participation(student_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_task_submission_task ON mm_teaching_task_submission(task_id, student_id)",
        "CREATE INDEX IF NOT EXISTS ix_mm_task_submission_grading ON mm_teaching_task_submission(grading_status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_wrong_user_status ON mm_wrong_question(user_id, review_status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_wrong_last_wrong ON mm_wrong_question(user_id, last_wrong_at)",
    ]
    for statement in index_statements:
        conn.exec_driver_sql(statement)
    already = conn.exec_driver_sql(
        "SELECT version FROM mm_schema_migration WHERE version = ?", (version,)
    ).fetchone()
    if already is None:
        _record(conn, version, name)
    return changed



def _apply_experiment_tables_migration(conn, version: int, name: str) -> list[str]:
    """建虚拟实验中心表并给教学任务补 experiment_id（v26）。幂等。

    同时为已有完整资产的库幂等写入内置实验（曲柄滑块/四杆/齿轮传动）；
    空库（自动化测试夹具）不写入，避免测试数据依赖。
    """
    import json as _json
    from datetime import datetime as _dt, timezone as _tz

    changed: list[str] = []
    table_statements = {
        "mm_3d_experiment": """
            CREATE TABLE IF NOT EXISTS mm_3d_experiment (
                id INTEGER NOT NULL PRIMARY KEY,
                asset_id INTEGER NOT NULL REFERENCES mm_asset3d (id) ON DELETE CASCADE,
                title VARCHAR(300) NOT NULL,
                description TEXT NOT NULL,
                experiment_type VARCHAR(32) NOT NULL,
                config_json JSON NOT NULL,
                config_version INTEGER NOT NULL,
                status VARCHAR(16) NOT NULL,
                created_by INTEGER REFERENCES mm_user (id) ON DELETE SET NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                published_at DATETIME
            )
        """,
        "mm_3d_experiment_knowledge_point": """
            CREATE TABLE IF NOT EXISTS mm_3d_experiment_knowledge_point (
                id INTEGER NOT NULL PRIMARY KEY,
                experiment_id INTEGER NOT NULL REFERENCES mm_3d_experiment (id) ON DELETE CASCADE,
                knowledge_point_id INTEGER NOT NULL REFERENCES mm_knowledge_point (id) ON DELETE CASCADE,
                is_primary BOOLEAN NOT NULL DEFAULT 0,
                display_order INTEGER NOT NULL DEFAULT 0,
                learning_note TEXT NOT NULL DEFAULT '',
                CONSTRAINT ux_mm_experiment_kp UNIQUE (experiment_id, knowledge_point_id)
            )
        """,
        "mm_3d_experiment_attempt": """
            CREATE TABLE IF NOT EXISTS mm_3d_experiment_attempt (
                id INTEGER NOT NULL PRIMARY KEY,
                experiment_id INTEGER NOT NULL REFERENCES mm_3d_experiment (id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES mm_user (id) ON DELETE CASCADE,
                teaching_task_id INTEGER REFERENCES mm_teaching_task (id) ON DELETE SET NULL,
                experiment_version INTEGER NOT NULL,
                parameter_values JSON NOT NULL,
                prediction_answers JSON NOT NULL,
                observation_data JSON NOT NULL,
                analysis_answers JSON NOT NULL,
                result_json JSON NOT NULL,
                config_snapshot JSON NOT NULL,
                score FLOAT,
                teacher_score FLOAT,
                teacher_feedback TEXT NOT NULL DEFAULT '',
                status VARCHAR(16) NOT NULL,
                started_at DATETIME NOT NULL,
                submitted_at DATETIME,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
        """,
    }
    for table, ddl in table_statements.items():
        exists = conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists is None:
            conn.exec_driver_sql(ddl)
            changed.append(f"create {table}")

    exp_link_cols = _table_columns(conn, "mm_3d_experiment_knowledge_point") or set()
    if "display_order" not in exp_link_cols:
        conn.exec_driver_sql(
            "ALTER TABLE mm_3d_experiment_knowledge_point ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0"
        )
        changed.append("mm_3d_experiment_knowledge_point.display_order")
    if "learning_note" not in exp_link_cols:
        conn.exec_driver_sql(
            "ALTER TABLE mm_3d_experiment_knowledge_point ADD COLUMN learning_note TEXT NOT NULL DEFAULT ''"
        )
        changed.append("mm_3d_experiment_knowledge_point.learning_note")

    task_cols = _table_columns(conn, "mm_teaching_task")
    if task_cols is None:
        raise RuntimeError("表 mm_teaching_task 不存在，请先启动应用完成建表")
    if "experiment_id" not in task_cols:
        conn.exec_driver_sql(
            "ALTER TABLE mm_teaching_task ADD COLUMN experiment_id INTEGER REFERENCES mm_3d_experiment (id) ON DELETE SET NULL"
        )
        changed.append("mm_teaching_task.experiment_id")

    index_statements = [
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_status ON mm_3d_experiment(status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_type ON mm_3d_experiment(experiment_type)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_asset ON mm_3d_experiment(asset_id)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_creator ON mm_3d_experiment(created_by)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_kp_kp ON mm_3d_experiment_knowledge_point(knowledge_point_id)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_attempt_exp_user ON mm_3d_experiment_attempt(experiment_id, user_id)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_attempt_user_status ON mm_3d_experiment_attempt(user_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_mm_experiment_attempt_task ON mm_3d_experiment_attempt(teaching_task_id)",
    ]
    for statement in index_statements:
        conn.exec_driver_sql(statement)

    # ---- 幂等写入内置实验（仅已有资产与管理员时） ----
    has_assets = conn.exec_driver_sql("SELECT COUNT(*) FROM mm_asset3d").fetchone()[0]
    admin = conn.exec_driver_sql(
        "SELECT id FROM mm_user WHERE role='admin' ORDER BY id LIMIT 1"
    ).fetchone()
    if has_assets and admin is not None:
        from app.services.experiments.builtin import (
            CRANK_SLIDER_NAME,
            build_builtin_experiments,
            build_crank_slider_manifest,
        )

        now = _dt.now(_tz.utc).strftime("%Y-%m-%d %H:%M:%S")
        admin_id = int(admin[0])
        course = conn.exec_driver_sql(
            "SELECT id, course_uuid FROM mm_course WHERE name LIKE '%机械原理%' ORDER BY id LIMIT 1"
        ).fetchone()
        course_id = int(course[0]) if course else None
        course_uuid = str(course[1]) if course else None
        category = conn.exec_driver_sql(
            "SELECT id FROM mm_asset_category WHERE name='平面四杆机构' AND parent_id IS NOT NULL LIMIT 1"
        ).fetchone()
        category_id = int(category[0]) if category else None
        cs_kp = None
        if course_id is not None:
            row = conn.exec_driver_sql(
                "SELECT id FROM mm_knowledge_point WHERE course_id=? AND title LIKE '%平面机构的运动分析%' LIMIT 1",
                (course_id,),
            ).fetchone()
            cs_kp = int(row[0]) if row else None
        existing_cs = conn.exec_driver_sql(
            "SELECT id FROM mm_asset3d WHERE name=? LIMIT 1", (CRANK_SLIDER_NAME,)
        ).fetchone()
        seed_asset_kp: dict[str, int] = {}
        if existing_cs is None:
            manifest_json = _json.dumps(build_crank_slider_manifest(), ensure_ascii=False)
            conn.exec_driver_sql(
                "INSERT INTO mm_asset3d (course_uuid, name, glb_path, manifest, hotspots, status, created_at, updated_at, category_id, owner_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    course_uuid, CRANK_SLIDER_NAME, "", manifest_json, "[]",
                    "published", now, now, category_id, admin_id,
                ),
            )
            if cs_kp is not None:
                seed_asset_kp[CRANK_SLIDER_NAME] = int(cs_kp)
            changed.append("seed asset 参数化曲柄滑块机构")

        asset_columns = _table_columns(conn, "mm_asset3d") or set()
        has_legacy_kp = "kp_id" in asset_columns
        if has_legacy_kp:
            asset_rows = conn.exec_driver_sql(
                "SELECT id, name, course_uuid, kp_id FROM mm_asset3d"
            ).fetchall()
        else:
            asset_rows = conn.exec_driver_sql(
                "SELECT id, name, course_uuid FROM mm_asset3d"
            ).fetchall()
        asset_ids = {str(row[1]): int(row[0]) for row in asset_rows}
        asset_meta = {
            str(row[1]): (
                str(row[2] or ""),
                (row[3] if has_legacy_kp and len(row) > 3 else None)
                or seed_asset_kp.get(str(row[1])),
            )
            for row in asset_rows
        }
        for item in build_builtin_experiments(asset_ids):
            asset_id = int(item["asset_id"])
            exists = conn.exec_driver_sql(
                "SELECT id FROM mm_3d_experiment WHERE asset_id=? AND title=? LIMIT 1",
                (asset_id, item["title"]),
            ).fetchone()
            if exists is not None:
                continue
            cfg_json = _json.dumps(item["config"], ensure_ascii=False)
            cursor = conn.exec_driver_sql(
                "INSERT INTO mm_3d_experiment (asset_id, title, description, experiment_type, config_json, config_version, status, created_by, created_at, updated_at, published_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    asset_id, item["title"], item["description"], item["experiment_type"],
                    cfg_json, 1, "published", admin_id, now, now, now,
                ),
            )
            exp_id = int(cursor.lastrowid)
            changed.append(f"seed experiment {item['title']}")
            # 关联知识点：优先实验资产自身 kp，其次课程内按类型匹配章节
            kp_id = asset_meta.get(item["asset_name"], ("", None))[1]
            if kp_id is None:
                a_course_uuid = asset_meta.get(item["asset_name"], ("", None))[0]
                a_course = conn.exec_driver_sql(
                    "SELECT id FROM mm_course WHERE course_uuid=? LIMIT 1", (a_course_uuid,)
                ).fetchone()
                if a_course is not None:
                    pattern = (
                        "%齿轮%或%轮系%" if item["experiment_type"] == "transmission"
                        else "%连杆机构%"
                    )
                    if "或" in pattern:
                        cond = "(title LIKE '%齿轮%' OR title LIKE '%轮系%')"
                    else:
                        cond = "title LIKE ?"
                    params: tuple = (int(a_course[0]),) if "或" in pattern else (int(a_course[0]), pattern)
                    row = conn.exec_driver_sql(
                        f"SELECT id FROM mm_knowledge_point WHERE course_id=? AND {cond} ORDER BY id LIMIT 1",
                        params,
                    ).fetchone()
                    kp_id = int(row[0]) if row else None
            if kp_id is not None:
                conn.exec_driver_sql(
                    "INSERT OR IGNORE INTO mm_3d_experiment_knowledge_point "
                    "(experiment_id, knowledge_point_id, is_primary, display_order, learning_note) "
                    "VALUES (?,?,?,?,?)",
                    (exp_id, int(kp_id), 1, 10, ""),
                )

    already = conn.exec_driver_sql(
        "SELECT version FROM mm_schema_migration WHERE version = ?", (version,)
    ).fetchone()
    if already is None:
        _record(conn, version, name)
    return changed


def _apply_teaching_resources_migration(conn, version: int, name: str) -> list[str]:
    """v27：建立知识点 ↔ 三维资产多对多关联，并幂等回填旧单归属 kp_id。

    - 旧 ``mm_asset3d.kp_id`` 中仍存在且指向真实知识点的关联，按资产 id 顺序
      迁入新表：每个知识点第一条作为 primary，其余 supplementary，display_order
      按 10 递增；已存在的 (kp_id, asset_id) 跳过，不重复插入；
    - 资产分类、所有者、发布状态、GLB 路径、Manifest 均不改动；
    - 回填后删除废弃列 ``mm_asset3d.kp_id`` 及其索引，避免两套关系来源并存；
    - 虚拟实验关联表不在本迁移创建（实验模块并行接入后再统一编号）。
    """
    changed: list[str] = []
    if _table_columns(conn, "mm_knowledge_point") is None or _table_columns(conn, "mm_asset3d") is None:
        raise RuntimeError("缺少 mm_knowledge_point / mm_asset3d，请先启动应用完成建表再迁移")
    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS mm_knowledge_point_asset3d (
            id INTEGER NOT NULL PRIMARY KEY,
            knowledge_point_id INTEGER NOT NULL REFERENCES mm_knowledge_point (id) ON DELETE CASCADE,
            asset_id INTEGER NOT NULL REFERENCES mm_asset3d (id) ON DELETE CASCADE,
            display_role VARCHAR(16) NOT NULL DEFAULT 'supplementary',
            focus_nodes JSON NOT NULL DEFAULT '[]',
            node_notes JSON NOT NULL DEFAULT '{}',
            learning_note TEXT NOT NULL DEFAULT '',
            display_order INTEGER NOT NULL DEFAULT 0,
            created_by INTEGER REFERENCES mm_user (id) ON DELETE SET NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            CONSTRAINT ux_mm_kp_asset UNIQUE (knowledge_point_id, asset_id)
        )
        """
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_asset_kp "
        "ON mm_knowledge_point_asset3d(knowledge_point_id, display_order)"
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_mm_kp_asset_asset "
        "ON mm_knowledge_point_asset3d(asset_id)"
    )

    asset_columns = _table_columns(conn, "mm_asset3d") or set()
    if "kp_id" in asset_columns:
        rows = conn.exec_driver_sql(
            "SELECT id, kp_id, owner_id FROM mm_asset3d "
            "WHERE kp_id IS NOT NULL ORDER BY kp_id, id"
        ).fetchall()
        copied = 0
        now = _now()
        for asset_id, kp_id, owner_id in rows:
            kp_row = conn.exec_driver_sql(
                "SELECT id FROM mm_knowledge_point WHERE id = ?", (int(kp_id),)
            ).fetchone()
            if kp_row is None:
                continue
            exists = conn.exec_driver_sql(
                "SELECT id FROM mm_knowledge_point_asset3d "
                "WHERE knowledge_point_id = ? AND asset_id = ?",
                (int(kp_id), int(asset_id)),
            ).fetchone()
            if exists is not None:
                continue
            has_primary = conn.exec_driver_sql(
                "SELECT id FROM mm_knowledge_point_asset3d "
                "WHERE knowledge_point_id = ? AND display_role = 'primary' LIMIT 1",
                (int(kp_id),),
            ).fetchone()
            max_order = conn.exec_driver_sql(
                "SELECT COALESCE(MAX(display_order), 0) FROM mm_knowledge_point_asset3d "
                "WHERE knowledge_point_id = ?",
                (int(kp_id),),
            ).fetchone()[0]
            valid_owner = None
            if owner_id is not None:
                owner_row = conn.exec_driver_sql(
                    "SELECT id FROM mm_user WHERE id = ?", (int(owner_id),)
                ).fetchone()
                valid_owner = int(owner_row[0]) if owner_row is not None else None
            role = "primary" if has_primary is None else "supplementary"
            conn.exec_driver_sql(
                "INSERT INTO mm_knowledge_point_asset3d "
                "(knowledge_point_id, asset_id, display_role, focus_nodes, node_notes, "
                "learning_note, display_order, created_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    int(kp_id),
                    int(asset_id),
                    role,
                    "[]",
                    "{}",
                    "",
                    int(max_order or 0) + 10,
                    valid_owner,
                    now,
                    now,
                ),
            )
            copied += 1
        if copied:
            changed.append(f"回填关联 {copied} 条")

    # 理论上每个知识点最多一个 primary：若历史表已有重复，保留 id 最小的一条
    duplicates = conn.exec_driver_sql(
        "SELECT knowledge_point_id FROM mm_knowledge_point_asset3d "
        "WHERE display_role = 'primary' GROUP BY knowledge_point_id HAVING COUNT(*) > 1"
    ).fetchall()
    for (kp_id,) in duplicates:
        keep = conn.exec_driver_sql(
            "SELECT id FROM mm_knowledge_point_asset3d "
            "WHERE knowledge_point_id = ? AND display_role = 'primary' ORDER BY id LIMIT 1",
            (int(kp_id),),
        ).fetchone()
        conn.exec_driver_sql(
            "UPDATE mm_knowledge_point_asset3d SET display_role = 'supplementary' "
            "WHERE knowledge_point_id = ? AND display_role = 'primary' AND id <> ?",
            (int(kp_id), int(keep[0])),
        )
        changed.append(f"规范 primary 唯一（kp={kp_id}）")
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_kp_asset_primary "
        "ON mm_knowledge_point_asset3d(knowledge_point_id) WHERE display_role = 'primary'"
    )

    if "kp_id" in asset_columns:
        # 旧列带外键约束，SQLite 无法直接 DROP COLUMN；关联已完整迁入多对多表，
        # 这里清空旧值并删除旧索引，模型与所有查询不再读写该列（单一关系来源）。
        cleared = conn.exec_driver_sql(
            "UPDATE mm_asset3d SET kp_id = NULL WHERE kp_id IS NOT NULL"
        ).rowcount
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_mm_asset3d_kp")
        if cleared:
            changed.append(f"清空旧 mm_asset3d.kp_id ×{cleared}（关联已迁入多对多表）")

    # 虚拟实验与知识点关联的展示顺序/教学说明（复用实验模块已有的多对多表作为唯一来源）
    exp_link_cols = _table_columns(conn, "mm_3d_experiment_knowledge_point")
    if exp_link_cols is not None:
        if "display_order" not in exp_link_cols:
            conn.exec_driver_sql(
                "ALTER TABLE mm_3d_experiment_knowledge_point ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0"
            )
            changed.append("mm_3d_experiment_knowledge_point.display_order")
        if "learning_note" not in exp_link_cols:
            conn.exec_driver_sql(
                "ALTER TABLE mm_3d_experiment_knowledge_point ADD COLUMN learning_note TEXT NOT NULL DEFAULT ''"
            )
            changed.append("mm_3d_experiment_knowledge_point.learning_note")
    _record(conn, version, name)
    return changed


def apply_migrations() -> int:
    from app.db import engine

    failures = 0
    with engine.begin() as conn:
        _ensure_version_table(conn)
        applied = _applied_versions(conn)

    pending = sorted(v for v in COLUMN_MIGRATIONS if v not in applied)
    if not pending:
        print("结构迁移已全部应用。")
        return 0

    for version in pending:
        name, columns = COLUMN_MIGRATIONS[version]
        try:
            with engine.begin() as conn:
                if version == 8:
                    # 旧表 mm_content_block 已在 v22 删除；新库由当前模型直接建表，
                    # 不存在该表时只需记录版本，不能阻断全新数据库迁移。
                    _record(conn, version, name)
                    changed = []
                elif version == 9:
                    changed = _apply_index_migration(conn, version, name)
                elif version == 18:
                    changed = _apply_progress_table_migration(conn, version, name)
                elif version == 19:
                    changed = _apply_order_index_migration(conn, version, name)
                elif version == 20:
                    changed = _apply_owner_backfill_migration(conn, version, name)
                elif version == 21:
                    changed = _apply_group_label_migration(conn, version, name)
                elif version == 22:
                    changed = _apply_content_block_drop_migration(conn, version, name)
                elif version == 23:
                    changed = _apply_point_description_drop_migration(conn, version, name)
                elif version == 24:
                    changed = _apply_legacy_fts5_noop(conn, version, name)
                elif version == 25:
                    changed = _apply_teaching_tables_migration(conn, version, name)
                elif version == 26:
                    changed = _apply_experiment_tables_migration(conn, version, name)
                elif version == 27:
                    changed = _apply_teaching_resources_migration(conn, version, name)
                elif version == 28:
                    changed = _apply_knowledge_engine_v2_migration(conn, version, name)
                elif version == 29:
                    changed = _apply_drop_fts5_migration(conn, version, name)
                elif version in (10, 11, 12, 13, 14, 15, 16, 17):
                    changed = _apply_unique_index_migration(conn, version, name)
                else:
                    changed = _apply_column_migration(conn, version, name, columns)
        except Exception as exc:  # noqa: BLE001 - 逐条报告，后续可重跑
            failures += 1
            print(f"[FAIL] v{version} {name}：{exc}", file=sys.stderr)
            continue
        detail = f"（{', '.join(changed)}）" if changed else "（已满足）"
        print(f"[OK]   v{version} {name}{detail}")

    if failures:
        print(f"\n{failures} 条迁移失败；修复后重跑本脚本即可从失败项继续。", file=sys.stderr)
        return 1
    return 0


def show_status() -> int:
    from app.db import engine

    with engine.begin() as conn:
        _ensure_version_table(conn)
        applied = _applied_versions(conn)
    for version, (name, _columns) in sorted(COLUMN_MIGRATIONS.items()):
        stamp = applied.get(version)
        print(f"v{version:<2} {'已应用 ' + stamp if stamp else '待应用'}  {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SQLite 结构迁移（版本化）")
    parser.add_argument("--db", default=None, help="覆盖 MECHMIND_DB_PATH（默认读 server/.env）")
    parser.add_argument("--status", action="store_true", help="只查看版本状态")
    parser.add_argument(
        "--keep-profile-messages",
        action="store_true",
        help="v13 保留旧画像对话表（不导出、不删除）",
    )
    parser.add_argument(
        "--purge-content-blocks",
        action="store_true",
        help="v22 确认丢弃 mm_content_block 中的历史数据",
    )
    args = parser.parse_args(argv)

    global KEEP_PROFILE_MESSAGES, PURGE_CONTENT_BLOCKS
    KEEP_PROFILE_MESSAGES = bool(args.keep_profile_messages)
    PURGE_CONTENT_BLOCKS = bool(args.purge_content_blocks)

    if args.db:
        import os

        os.environ["MECHMIND_DB_PATH"] = args.db

    if args.status:
        return show_status()
    return apply_migrations()


if __name__ == "__main__":
    raise SystemExit(main())