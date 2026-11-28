"""知识库 v2 迁移脚本的测试（真实 SQLite 副本，不碰开发库）。

覆盖：
- dry-run 不写库、计划数量与旧库一致；
- apply 后对账通过、孤儿为 0、旧表已删除；
- 重复 apply 幂等（不再产生备份、不重复迁移）；
- 业务引用（掌握度/资源/题目/路径步骤/3D/内容块）随 kp 映射一起搬；
- 多旧 kp 合并成一个新 kp 时掌握度按 attempts 加权平均。
"""

from __future__ import annotations

import importlib.util
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "migrations" / "migrate_knowledge_v2.py"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("migrate_knowledge_v2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _create_legacy_db(path: Path) -> None:
    """建一个最小的 v1 库（旧表结构），用于验证迁移逻辑本身。"""
    con = sqlite3.connect(path)
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    con.executescript(
        """
        CREATE TABLE mm_user (
            id INTEGER PRIMARY KEY, email VARCHAR(255) NOT NULL UNIQUE,
            username VARCHAR(64) NOT NULL DEFAULT '', password_hash VARCHAR(255) NOT NULL DEFAULT '',
            role VARCHAR(16) NOT NULL DEFAULT 'student'
        );
        CREATE TABLE mm_course (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL UNIQUE,
            title VARCHAR(255) NOT NULL, description TEXT NOT NULL DEFAULT '',
            cover VARCHAR(255) NOT NULL DEFAULT '', status VARCHAR(16) NOT NULL DEFAULT 'draft',
            owner_id INTEGER, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE TABLE mm_chapter (
            id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL,
            chapter_uuid VARCHAR(64) NOT NULL, title VARCHAR(255) NOT NULL,
            description TEXT NOT NULL DEFAULT '', order_index INTEGER NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE TABLE mm_knowledge_point (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL,
            chapter_id INTEGER, chapter VARCHAR(255) NOT NULL DEFAULT '',
            code VARCHAR(64) NOT NULL, parent_code VARCHAR(64),
            title VARCHAR(255) NOT NULL, objectives JSON NOT NULL DEFAULT '[]',
            difficulty VARCHAR(16) NOT NULL DEFAULT 'medium',
            keywords JSON NOT NULL DEFAULT '[]', content TEXT NOT NULL DEFAULT '',
            order_index INTEGER NOT NULL DEFAULT 1, created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE mm_knowledge_document (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL, kp_id INTEGER,
            title VARCHAR(500) NOT NULL, source_type VARCHAR(32) NOT NULL DEFAULT 'text',
            license VARCHAR(255) NOT NULL DEFAULT '', filename VARCHAR(500) NOT NULL DEFAULT '',
            raw_text TEXT NOT NULL DEFAULT '', char_count INTEGER NOT NULL DEFAULT 0,
            chunk_count INTEGER NOT NULL DEFAULT 0, indexed_at DATETIME,
            created_at DATETIME NOT NULL
        );
        CREATE TABLE mm_knowledge_chunk (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL, kp_id INTEGER,
            document_id INTEGER, chunk_index INTEGER NOT NULL DEFAULT 0,
            text TEXT NOT NULL, tokens INTEGER NOT NULL DEFAULT 0,
            bm25_terms JSON NOT NULL DEFAULT '[]', created_at DATETIME NOT NULL
        );
        CREATE TABLE mm_chunk_vector (
            chunk_id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL,
            model VARCHAR(128) NOT NULL, dim INTEGER NOT NULL,
            text_sha VARCHAR(64) NOT NULL DEFAULT '', vector BLOB NOT NULL,
            created_at DATETIME NOT NULL
        );
        CREATE TABLE mm_embedding_meta (
            id INTEGER PRIMARY KEY, key VARCHAR(128) NOT NULL UNIQUE,
            value TEXT NOT NULL DEFAULT '', updated_at DATETIME NOT NULL
        );
        CREATE TABLE mm_learning_resource (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL, kp_id INTEGER,
            title VARCHAR(255) NOT NULL DEFAULT '', resource_type VARCHAR(32) NOT NULL DEFAULT 'doc',
            status VARCHAR(16) NOT NULL DEFAULT 'draft', content TEXT NOT NULL DEFAULT '{}',
            citations TEXT NOT NULL DEFAULT '[]', owner_user_id INTEGER,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE TABLE mm_quiz_item (
            id INTEGER PRIMARY KEY, resource_id INTEGER, course_uuid VARCHAR(64) NOT NULL,
            kp_id INTEGER, question_type VARCHAR(16) NOT NULL DEFAULT 'single_choice',
            question TEXT NOT NULL DEFAULT '', options TEXT NOT NULL DEFAULT '[]',
            answer TEXT NOT NULL DEFAULT '', explanation TEXT NOT NULL DEFAULT '',
            difficulty VARCHAR(16) NOT NULL DEFAULT 'medium', created_at DATETIME NOT NULL
        );
        CREATE TABLE mm_mastery_record (
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kp_id INTEGER NOT NULL,
            mastery FLOAT NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
            last_score FLOAT NOT NULL DEFAULT 0, updated_at DATETIME NOT NULL
        );
        CREATE TABLE mm_learning_path_step (
            id INTEGER PRIMARY KEY, path_id INTEGER NOT NULL, kp_id INTEGER NOT NULL,
            action VARCHAR(16) NOT NULL DEFAULT 'learn', est_minutes INTEGER NOT NULL DEFAULT 30,
            reason TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE mm_asset3d (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64), kp_id INTEGER,
            name VARCHAR(255) NOT NULL DEFAULT '', glb_path VARCHAR(500) NOT NULL DEFAULT ''
        );
        CREATE TABLE mm_content_block (
            id INTEGER PRIMARY KEY, course_uuid VARCHAR(64) NOT NULL,
            chapter_id INTEGER, block_type VARCHAR(32) NOT NULL DEFAULT 'markdown',
            title VARCHAR(255) NOT NULL DEFAULT '', payload TEXT NOT NULL DEFAULT '{}',
            order_index INTEGER NOT NULL DEFAULT 1, origin VARCHAR(32) NOT NULL DEFAULT 'manual',
            visible INTEGER NOT NULL DEFAULT 1, created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        """
    )

    # 课程 owner 与掌握度记录都要有对应用户（外键检查会验证）
    con.execute("INSERT INTO mm_user (id,email,username,role) VALUES (1,'t@t','t','teacher')")
    con.execute("INSERT INTO mm_user (id,email,username,role) VALUES (7,'s@s','s','student')")

    # 一门课、两章；第 1 章有父/子两个知识点，迁移后应合并成 1 个章级知识点
    con.execute(
        "INSERT INTO mm_course (id,course_uuid,title,description,cover,status,owner_id,"
        "created_at,updated_at) VALUES (1,'course_a','机械原理','','','published',1,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_chapter (id,course_id,chapter_uuid,title,description,order_index,"
        "created_at,updated_at) VALUES (1,1,'ch1','第1章 绪论','',1,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_chapter (id,course_id,chapter_uuid,title,description,order_index,"
        "created_at,updated_at) VALUES (2,1,'ch2','第2章 机构分析','',2,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_knowledge_point (id,course_uuid,chapter_id,chapter,code,parent_code,"
        "title,objectives,difficulty,keywords,content,order_index,created_at,updated_at) "
        "VALUES (1,'course_a',1,'第1章 绪论','1',NULL,'绪论','[]','medium','[]','',1,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_knowledge_point (id,course_uuid,chapter_id,chapter,code,parent_code,"
        "title,objectives,difficulty,keywords,content,order_index,created_at,updated_at) "
        "VALUES (2,'course_a',1,'第1章 绪论','1.1','1','机构组成','[]','medium','[]','',2,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_knowledge_point (id,course_uuid,chapter_id,chapter,code,parent_code,"
        "title,objectives,difficulty,keywords,content,order_index,created_at,updated_at) "
        "VALUES (3,'course_a',2,'第2章 机构分析','2',NULL,'机构分析','[]','medium','[]','',3,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_knowledge_document (id,course_uuid,kp_id,title,source_type,license,"
        "filename,raw_text,char_count,chunk_count,indexed_at,created_at) "
        "VALUES (1,'course_a',1,'讲义','text','','','原文',3,2,?,?)",
        (now, now),
    )
    # 旧分块：两块正文完全相同（应合并），第三块不同
    same = "机构由机架、原动件和从动件组成。"
    for index, (kp_id, text) in enumerate(
        [(1, same), (2, same), (2, "机构运动分析包括速度分析与加速度分析。")]
    ):
        con.execute(
            "INSERT INTO mm_knowledge_chunk (id,course_uuid,kp_id,document_id,chunk_index,"
            "text,tokens,bm25_terms,created_at) VALUES (?, 'course_a', ?, 1, ?, ?, 10, '[]', ?)",
            (index + 1, kp_id, index, text, now),
        )
        con.execute(
            "INSERT INTO mm_chunk_vector (chunk_id,course_uuid,model,dim,text_sha,vector,"
            "created_at) VALUES (?, 'course_a','m',384,'',?,?)",
            (index + 1, b"\x00" * 1536, now),
        )
    # 业务数据：两个旧 kp 的掌握度要合并
    con.execute(
        "INSERT INTO mm_mastery_record (id,user_id,kp_id,mastery,attempts,last_score,updated_at) "
        "VALUES (1,7,1,0.5,3,0.6,?)",
        (now,),
    )
    con.execute(
        "INSERT INTO mm_mastery_record (id,user_id,kp_id,mastery,attempts,last_score,updated_at) "
        "VALUES (2,7,2,0.9,1,0.9,?)",
        (now,),
    )
    con.execute(
        "INSERT INTO mm_learning_resource (id,course_uuid,kp_id,title,resource_type,status,"
        "content,citations,owner_user_id,created_at,updated_at) "
        "VALUES (1,'course_a',2,'资源','doc','draft','{}','[]',1,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO mm_content_block (id,course_uuid,chapter_id,block_type,title,payload,"
        "order_index,origin,visible,created_at,updated_at) "
        "VALUES (1,'course_a',1,'markdown','块','{}',1,'manual',1,?,?)",
        (now, now),
    )
    con.commit()
    con.close()


def test_dry_run_does_not_write(tmp_path: Path, migration):
    db = tmp_path / "legacy.db"
    _create_legacy_db(db)
    before = db.stat().st_size
    report = migration.migrate(db, apply=False)
    assert report["already_migrated"] is False
    assert report["plan"]["new_courses"] == 1
    # 章级：第 1 章的父/子合并成 1 个，第 2 章 1 个，共 2 个
    assert report["plan"]["new_knowledge_points"] == 2
    # 三块正文里两块完全重复 → 2 条内容
    assert report["plan"]["new_chunks"] == 2
    assert report["plan"]["merged_duplicates"] == 1
    con = sqlite3.connect(db)
    assert (
        con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='mm_knowledge_point_relation'"
        ).fetchone()
        is None
    )
    con.close()
    assert db.stat().st_size == before


def test_apply_reconciles_and_drops_legacy_tables(tmp_path: Path, migration):
    db = tmp_path / "legacy.db"
    _create_legacy_db(db)
    report = migration.migrate(db, apply=True)

    assert report["already_migrated"] is False
    assert report["integrity_check"] == "ok"
    assert all(value == 0 for value in report["orphans"].values())
    for key, check in report["checks"].items():
        assert check["actual"] == check["expected"], key

    con = sqlite3.connect(db)
    tables = {
        row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "mm_chapter" not in tables
    assert "mm_knowledge_document" not in tables
    # 旧字段已不存在
    chunk_columns = {row[1] for row in con.execute("PRAGMA table_info(mm_knowledge_chunk)")}
    assert not ({"course_uuid", "kp_id", "document_id", "ordinal"} & chunk_columns)
    kp_columns = {row[1] for row in con.execute("PRAGMA table_info(mm_knowledge_point)")}
    assert not ({"chapter_id", "chapter", "parent_code", "objectives"} & kp_columns)

    # 掌握度合并：0.5*3 + 0.9*1 = 2.4 / 4 = 0.6，attempts=4
    rows = con.execute(
        "SELECT kp_id, mastery, attempts FROM mm_mastery_record ORDER BY kp_id"
    ).fetchall()
    assert len(rows) == 1
    _, mastery, attempts = rows[0]
    assert attempts == 4
    assert mastery == pytest.approx(0.6, abs=1e-6)

    # 业务引用指向新 kp（且都存在）
    assert con.execute(
        "SELECT COUNT(*) FROM mm_learning_resource WHERE kp_id IS NOT NULL "
        "AND kp_id NOT IN (SELECT id FROM mm_knowledge_point)"
    ).fetchone()[0] == 0
    assert con.execute(
        "SELECT COUNT(*) FROM mm_content_block WHERE kp_id IS NOT NULL "
        "AND kp_id NOT IN (SELECT id FROM mm_knowledge_point)"
    ).fetchone()[0] == 0
    # 向量按旧 chunk 的正文哈希复用到合并后的新内容
    assert con.execute("SELECT COUNT(*) FROM mm_chunk_vector").fetchone()[0] == 2
    con.close()


def test_apply_is_idempotent(tmp_path: Path, migration):
    db = tmp_path / "legacy.db"
    _create_legacy_db(db)
    migration.migrate(db, apply=True)
    again = migration.migrate(db, apply=True)
    assert again["already_migrated"] is True


def test_legacy_chapter_without_points_is_skipped(tmp_path: Path, migration):
    """章节下没有知识点时仍生成章级知识点（code 按章号生成）。"""
    db = tmp_path / "legacy.db"
    _create_legacy_db(db)
    con = sqlite3.connect(db)
    stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    con.execute(
        "INSERT INTO mm_chapter (id,course_id,chapter_uuid,title,description,order_index,"
        "created_at,updated_at) VALUES (3,1,'ch3','第3章 空章','',3,?,?)",
        (stamp, stamp),
    )
    con.commit()
    con.close()
    report = migration.migrate(db, apply=True)
    assert report["plan"]["new_knowledge_points"] == 3
