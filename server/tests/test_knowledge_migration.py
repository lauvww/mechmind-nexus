"""Knowledge Engine 2.0 数据库迁移（v28/v29）测试：在临时 SQLite 库上验证。

不触碰开发/生产库；验证：
- v28 扩展知识单元向量版本字段、创建知识点向量/语义片段表、回填关联知识点与版本、
  内容不一致的旧向量标 stale；
- v29 删除 FTS5/BM25 表与触发器、清理旧索引台账，业务表数据保持不变。
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "migrations" / "apply_light_migrations.py"


def _load_migration_module():
    spec = importlib.util.spec_from_file_location("apply_light_migrations_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_v28_v29_migration_on_versioned_copy(tmp_path):
    db_path = tmp_path / "legacy.db"
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE mm_course (id INTEGER PRIMARY KEY, course_uuid VARCHAR(64), name VARCHAR(255), status VARCHAR(16));
        CREATE TABLE mm_knowledge_point (id INTEGER PRIMARY KEY, course_id INTEGER, code VARCHAR(64), title VARCHAR(255), status VARCHAR(16));
        CREATE TABLE mm_knowledge_chunk (
            id INTEGER PRIMARY KEY, title VARCHAR(500), content TEXT, content_hash VARCHAR(64),
            content_type VARCHAR(16), quality_status VARCHAR(16), status VARCHAR(16), token_count INTEGER
        );
        CREATE TABLE mm_chunk_knowledge_point (
            id INTEGER PRIMARY KEY, chunk_id INTEGER, kp_id INTEGER, relation_type VARCHAR(16), order_index INTEGER
        );
        CREATE TABLE mm_chunk_vector (
            id INTEGER PRIMARY KEY, chunk_id INTEGER, model_name VARCHAR(128), model_version VARCHAR(64),
            dimension INTEGER, vector_data BLOB, content_hash VARCHAR(64), created_at DATETIME
        );
        CREATE TABLE mm_knowledge_index (
            id INTEGER PRIMARY KEY, index_type VARCHAR(16), model_name VARCHAR(128), model_version VARCHAR(64),
            corpus_revision VARCHAR(64), status VARCHAR(16), total_count INTEGER, built_count INTEGER,
            failed_count INTEGER, created_at DATETIME, activated_at DATETIME
        );
        CREATE TABLE mm_schema_migration (version INTEGER PRIMARY KEY, name VARCHAR(200), applied_at DATETIME);
        CREATE TABLE mm_chunk_search (chunk_id INTEGER PRIMARY KEY, search_text TEXT, doc_len INTEGER);
        CREATE TABLE mm_chunk_fts (x);
        CREATE TABLE mm_chunk_fts_vocab (x);
        CREATE TRIGGER mm_chunk_search_ai AFTER INSERT ON mm_chunk_search BEGIN SELECT 1; END;
        """
    )
    con.execute("INSERT INTO mm_course VALUES (1,'c1','课程', 'published')")
    con.execute("INSERT INTO mm_knowledge_point VALUES (1,1,'1.1','知识点','published')")
    con.execute("INSERT INTO mm_knowledge_chunk VALUES (1,'A','甲内容','hash1','text','approved','published',10)")
    con.execute("INSERT INTO mm_knowledge_chunk VALUES (2,'B','乙内容','hash2','text','approved','published',10)")
    con.execute("INSERT INTO mm_chunk_knowledge_point VALUES (1,1,1,'core',1)")
    con.execute("INSERT INTO mm_chunk_knowledge_point VALUES (2,2,1,'supplementary',2)")
    blob = b"\x00" * (384 * 4)
    con.execute(
        "INSERT INTO mm_chunk_vector VALUES (1,1,'ibm-granite/granite-embedding-97m-multilingual-r2','r2',384,?,'hash1','2026-01-01')",
        (blob,),
    )
    con.execute(
        "INSERT INTO mm_chunk_vector VALUES (2,2,'ibm-granite/granite-embedding-97m-multilingual-r2','r2',384,?,'old-hash','2026-01-01')",
        (blob,),
    )
    con.execute("INSERT INTO mm_knowledge_index VALUES (1,'bm25','fts5','unicode61','r','ready',2,2,0,'2026-01-01',NULL)")
    con.execute("INSERT INTO mm_knowledge_index VALUES (2,'embedding','granite','r2','r','ready',2,2,0,'2026-01-01',NULL)")
    con.commit()
    con.close()

    module = _load_migration_module()
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        changed_v28 = module._apply_knowledge_engine_v2_migration(conn, 28, "KE2 v28")
        assert changed_v28
        changed_v29 = module._apply_drop_fts5_migration(conn, 29, "drop FTS5")
        assert changed_v29

    check = sqlite3.connect(db_path)
    cols = {row[1] for row in check.execute("PRAGMA table_info(mm_chunk_vector)")}
    assert {
        "encoding_config_version",
        "content_version",
        "index_version",
        "knowledge_point_ids",
        "status",
    } <= cols
    tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"mm_knowledge_point_vector", "mm_semantic_segment"} <= tables
    assert not ({"mm_chunk_search", "mm_chunk_fts", "mm_chunk_fts_vocab"} & tables)
    triggers = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert "mm_chunk_search_ai" not in triggers
    rows = dict(
        (row[0], row[1:])
        for row in check.execute(
            "SELECT chunk_id, status, encoding_config_version, content_version, index_version, knowledge_point_ids FROM mm_chunk_vector"
        )
    )
    assert rows[1][0] == "ready"
    assert rows[1][1] == "granite-r2-cls384-l2-v1"
    assert rows[1][2] == "hash1"
    assert rows[1][4] == "[1]"
    # 内容哈希不匹配的旧向量必须 stale，不能继续参与检索
    assert rows[2][0] == "stale"
    assert check.execute("SELECT COUNT(*) FROM mm_knowledge_index").fetchone()[0] == 0
    assert check.execute("SELECT COUNT(*) FROM mm_knowledge_chunk").fetchone()[0] == 2
    assert check.execute("SELECT COUNT(*) FROM mm_chunk_knowledge_point").fetchone()[0] == 2
    versions = [row[0] for row in check.execute("SELECT version FROM mm_schema_migration ORDER BY version")]
    assert versions == [28, 29]
    check.close()
