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

    .venv/bin/python scripts/migrations/apply_light_migrations.py --status
    .venv/bin/python scripts/migrations/apply_light_migrations.py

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
            conn.exec_driver_sql("DROP TABLE mm_profile_message")
            changed.append("drop mm_profile_message")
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
                if version == 9:
                    changed = _apply_index_migration(conn, version, name)
                elif version == 18:
                    changed = _apply_progress_table_migration(conn, version, name)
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
    args = parser.parse_args(argv)

    if args.db:
        import os

        os.environ["MECHMIND_DB_PATH"] = args.db

    if args.status:
        return show_status()
    return apply_migrations()


if __name__ == "__main__":
    raise SystemExit(main())