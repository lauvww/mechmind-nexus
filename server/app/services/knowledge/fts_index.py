"""SQLite FTS5 检索索引：磁盘倒排召回 + BM25Plus 精确重排。

职责边界
--------
- **持久化倒排**：``mm_chunk_search`` 存 ``tokenize(content)`` 的空格连接结果与
  ``doc_len``；``mm_chunk_fts`` 是 external-content FTS5 表；触发器负责把
  ``mm_chunk_search`` 的增删改同步到 FTS5。
- **召回**：:func:`candidate_ids` 用同一套 ``tokenize`` 构造安全 MATCH，按 FTS5
  ``bm25()`` 取候选；``bm25()`` 只用于候选排序，绝不作为业务分数。
- **精确重排**：:func:`score_documents` 按 BM25Plus 公式计算，
  N / df / avgdl 全部按 scope 统计。
- **统计**：N 与 sum(doc_len) 来自可见 chunk 集合；df 来自 FTS5（全局用
  ``fts5vocab`` 减去不可见块，课程/知识点用带 EXISTS 的 MATCH count）。

为什么 df 不能直接用全局 ``fts5vocab``
--------------------------------------
``GLOBAL_VISIBLE`` 只含已发布课程、已发布知识点、published+approved 的内容。
生产库有 5 条 draft+pending 内容，它们仍在 FTS 里，但不在检索范围。直接拿
``fts5vocab.doc`` 会把它们的词频算进 N/df，导致分数偏离 scope 口径。全局范围用
``vocab.doc - 不可见块词频`` 修正；课程/知识点范围直接用 MATCH + EXISTS 统计。

为什么 search_text 只存 token
-----------------------------
正文、标题、课程名都不进 FTS。FTS 只承担"哪些 chunk 含这些 token"的倒排
职责；候选的正文与元数据在命中后按 id 回表读取。这样既避免把来源信息写进
索引，也让 ``doc_len`` 与 ``len(tokenize(content))`` 完全一致。
"""

from __future__ import annotations

import logging
import math
import time
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

import numpy as np

from app.services.knowledge import scope as scope_mod

logger = logging.getLogger(__name__)

SEARCH_TABLE = "mm_chunk_search"
FTS_TABLE = "mm_chunk_fts"
VOCAB_TABLE = "mm_chunk_fts_vocab"

# FTS5 召回候选数。85 条探针上对离线基线 top-50 的召回：
#   K=150 及以上为 1.0000；取 300 留出语料增长与查询分布变化的余量。
# 精确重排只对候选做，不扫全库。
CANDIDATE_K = 300

# 统计缓存上限（只缓存查询词，不建全量 Python 词频字典）
_DF_CACHE_MAX = 50_000
_VISIBLE_CACHE_MAX = 32

_DDL = (
    f"""
    CREATE TABLE IF NOT EXISTS {SEARCH_TABLE} (
        chunk_id INTEGER PRIMARY KEY
            REFERENCES mm_knowledge_chunk(id) ON DELETE CASCADE,
        search_text TEXT NOT NULL,
        doc_len INTEGER NOT NULL
    )
    """,
    f"""
    CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
        search_text,
        content='{SEARCH_TABLE}',
        content_rowid='chunk_id',
        tokenize='unicode61'
    )
    """,
    f"""
    CREATE VIRTUAL TABLE IF NOT EXISTS {VOCAB_TABLE}
    USING fts5vocab('{FTS_TABLE}', 'row')
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS mm_chunk_search_ai
    AFTER INSERT ON {SEARCH_TABLE} BEGIN
        INSERT INTO {FTS_TABLE}(rowid, search_text)
        VALUES (new.chunk_id, new.search_text);
    END
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS mm_chunk_search_ad
    AFTER DELETE ON {SEARCH_TABLE} BEGIN
        INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, search_text)
        VALUES ('delete', old.chunk_id, old.search_text);
    END
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS mm_chunk_search_au
    AFTER UPDATE ON {SEARCH_TABLE} BEGIN
        INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, search_text)
        VALUES ('delete', old.chunk_id, old.search_text);
        INSERT INTO {FTS_TABLE}(rowid, search_text)
        VALUES (new.chunk_id, new.search_text);
    END
    """,
)

_TRIGGER_NAMES = (
    "mm_chunk_search_ai",
    "mm_chunk_search_ad",
    "mm_chunk_search_au",
)

_UPSERT_SQL = (
    f"INSERT INTO {SEARCH_TABLE}(chunk_id, search_text, doc_len) VALUES(?,?,?) "
    "ON CONFLICT(chunk_id) DO UPDATE SET "
    "search_text=excluded.search_text, doc_len=excluded.doc_len"
)
_ENSURE_SQL = (
    f"INSERT INTO {SEARCH_TABLE}(chunk_id, search_text, doc_len) VALUES(?,?,?) "
    "ON CONFLICT(chunk_id) DO NOTHING"
)


# ---------------------------------------------------------------------------
# 连接适配：SQLAlchemy Session/Connection 与 DBAPI 连接共用一套 SQL
# ---------------------------------------------------------------------------


def _exec(conn, sql: str, params: tuple = ()):
    if hasattr(conn, "exec_driver_sql"):
        return conn.exec_driver_sql(sql, params)
    if hasattr(conn, "connection") and hasattr(conn, "exec"):
        # SQLModel/SQLAlchemy Session：原始 SQL 必须走底层 Connection
        return conn.connection().exec_driver_sql(sql, params)
    return conn.execute(sql, params)


def _executemany(conn, sql: str, rows: list[tuple]):
    if hasattr(conn, "exec_driver_sql"):
        return conn.exec_driver_sql(sql, rows)
    if hasattr(conn, "connection") and hasattr(conn, "exec"):
        return conn.connection().exec_driver_sql(sql, rows)
    return conn.executemany(sql, rows)


def _bounded_put(cache: dict, key, value) -> None:
    """简单 LRU-ish 上限：插入新 key 前淘汰最早插入项，不引入新依赖。"""
    if key not in cache and len(cache) >= _DF_CACHE_MAX:
        cache.pop(next(iter(cache)))
    cache[key] = value


def ensure_schema(conn) -> None:
    """建表/触发器（幂等）。不会自动回填，回填走迁移或 ``rebuild``。"""
    for statement in _DDL:
        _exec(conn, statement)


def _drop_triggers(conn) -> None:
    for name in _TRIGGER_NAMES:
        _exec(conn, f"DROP TRIGGER IF EXISTS {name}")


def drop_schema(conn) -> None:
    """删除 FTS 相关对象（仅测试重置与显式运维使用）。"""
    _drop_triggers(conn)
    for statement in (
        f"DROP TABLE IF EXISTS {VOCAB_TABLE}",
        f"DROP TABLE IF EXISTS {FTS_TABLE}",
        f"DROP TABLE IF EXISTS {SEARCH_TABLE}",
    ):
        _exec(conn, statement)


# ---------------------------------------------------------------------------
# tokenize / MATCH 构造
# ---------------------------------------------------------------------------


def _tokenize(text: str) -> list[str]:
    """延迟导入 retrieval.tokenize，避免模块循环引用。"""
    from app.services.knowledge.retrieval import tokenize

    return tokenize(text)


def search_text_and_len(content: str, title: str = "") -> tuple[str, int]:
    """把正文转成索引存储形态：空格连接的 token 与 token 数。

    ``title`` 参数保留只为调用方签名兼容，不参与词法索引：标题已经随
    引用展示，FTS 仍只索引正文，保持与 BM25Plus 离线基准完全一致。
    纯公式/符号块没有中文 token 时补一个占位词，保证 FTS 行数不少于
    有效内容行数，重建对账不会因空 token 失败。
    """
    terms = _tokenize(content or "")
    if not terms:
        terms = ["内容"]
    return " ".join(terms), len(terms)


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def match_query(terms: Iterable[str]) -> str:
    """把 token 列表构造成安全的 FTS5 OR 查询。

    - 每个 token 用双引号包住，内部双引号转义；
    - 去重、去空、过滤纯数字（纯数字查询在上层已被拒答；混合查询里数字
      仍参与精确打分，只是不作为召回词）；
    - 空结果返回空串，调用方必须直接返回空候选，不能把空串交给 MATCH。
    """
    seen: list[str] = []
    for term in terms:
        if not term or term.isdigit() or term in seen:
            continue
        seen.append(term)
    if not seen:
        return ""
    return " OR ".join(_quote(term) for term in seen)


# ---------------------------------------------------------------------------
# 写入：与内容写入同事务
# ---------------------------------------------------------------------------


def upsert_chunk_session(session, chunk_id: int, content: str, title: str = "") -> None:
    """写入/更新一条索引行（SQLModel Session；调用方负责 commit）。"""
    text, doc_len = search_text_and_len(content, title)
    _exec(session, _UPSERT_SQL, (int(chunk_id), text, doc_len))


def upsert_chunk_conn(conn, chunk_id: int, content: str, title: str = "") -> None:
    """写入/更新一条索引行（DBAPI 连接；与内容写入同一事务）。"""
    text, doc_len = search_text_and_len(content, title)
    _exec(conn, _UPSERT_SQL, (int(chunk_id), text, doc_len))


def ensure_chunk_session(session, chunk_id: int, content: str, title: str = "") -> None:
    """确保索引行存在；已存在则不改写（避免无谓的 FTS 删除+插入）。"""
    text, doc_len = search_text_and_len(content, title)
    _exec(session, _ENSURE_SQL, (int(chunk_id), text, doc_len))


def ensure_chunk_conn(conn, chunk_id: int, content: str, title: str = "") -> None:
    text, doc_len = search_text_and_len(content, title)
    _exec(conn, _ENSURE_SQL, (int(chunk_id), text, doc_len))


def delete_chunk_session(session, chunk_id: int) -> None:
    """删除一条索引行；DELETE 触发器同步删除 FTS 行。"""
    _exec(session, f"DELETE FROM {SEARCH_TABLE} WHERE chunk_id=?", (int(chunk_id),))


# ---------------------------------------------------------------------------
# 全量重建 / 运维对账
# ---------------------------------------------------------------------------


def rebuild(conn, *, progress: Optional[Callable[[str], None]] = None) -> dict:
    """从 ``mm_knowledge_chunk`` 全量重建索引（调用方负责事务提交）。

    流程：暂停触发器 → 清空 ``mm_chunk_search`` → 重写索引行 → FTS5
    ``rebuild`` 从 content table 重建整个倒排 → 恢复触发器。

    直接 DELETE 现有 FTS 行只能清掉「有 search 行」的部分；如果 FTS 自身已有
    孤儿 rowid（手工改库、异常中断），必须用 FTS5 ``rebuild`` 整表重建。
    当前 SQLite 3.46 支持 ``INSERT INTO fts(fts) VALUES('rebuild')``；若该命令
    失败（索引损坏），回退到 drop/recreate FTS 表后再重建，不会静默成功。
    """
    started = time.time()
    ensure_schema(conn)
    _drop_triggers(conn)
    _exec(conn, f"DELETE FROM {SEARCH_TABLE}")
    cursor = _exec(
        conn,
        "SELECT id, content FROM mm_knowledge_chunk "
        "WHERE status='published' AND quality_status='approved' ORDER BY id",
    )
    batch: list[tuple[int, str, int]] = []
    total = 0
    for chunk_id, content in cursor:
        text, doc_len = search_text_and_len(content or "")
        batch.append((int(chunk_id), text, doc_len))
        if len(batch) >= 500:
            _executemany(
                conn,
                f"INSERT INTO {SEARCH_TABLE}(chunk_id, search_text, doc_len) VALUES(?,?,?)",
                batch,
            )
            total += len(batch)
            batch.clear()
            if progress and total % 5000 == 0:
                progress(f"FTS5 回填 {total} 条")
    if batch:
        _executemany(
            conn,
            f"INSERT INTO {SEARCH_TABLE}(chunk_id, search_text, doc_len) VALUES(?,?,?)",
            batch,
        )
        total += len(batch)
    try:
        _exec(conn, f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('rebuild')")
    except Exception as exc:  # noqa: BLE001 - FTS 损坏时回退到 drop/recreate
        logger.warning("FTS5 rebuild 失败，回退 drop/recreate：%s", exc)
        _exec(conn, f"DROP TABLE IF EXISTS {VOCAB_TABLE}")
        _exec(conn, f"DROP TABLE IF EXISTS {FTS_TABLE}")
        ensure_schema(conn)
        _drop_triggers(conn)
        _exec(conn, f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('rebuild')")
    finally:
        # 无论成功/回退，都恢复触发器（CREATE IF NOT EXISTS 幂等）。
        ensure_schema(conn)
    expected = int(
        _exec(
            conn,
            "SELECT COUNT(*) FROM mm_knowledge_chunk "
            "WHERE status='published' AND quality_status='approved'",
        ).fetchone()[0]
    )
    actual = int(_exec(conn, f"SELECT COUNT(*) FROM {SEARCH_TABLE}").fetchone()[0])
    fts_actual = len(_fts_rowids(conn))
    if expected != actual or expected != fts_actual:
        raise RuntimeError(
            f"FTS5 回填不完整：内容 {expected} 条，search {actual} 条，fts {fts_actual} 条"
        )
    seconds = time.time() - started
    logger.info("FTS5 全量重建完成：%s 条，%.1fs", actual, seconds)
    if progress:
        progress(f"FTS5 回填完成：{actual} 条，{seconds:.1f}s")
    return {"chunks": actual, "seconds": round(seconds, 2)}


def _fts_rowids(conn) -> set[int]:
    """FTS 索引里真实存在的 rowid 集合（含 external-content 孤儿行）。

    ``SELECT rowid FROM mm_chunk_fts`` 对 external-content 表会回表读内容，
    没有 content 行的孤儿 rowid 不会出现；``fts5vocab(..., 'instance')`` 直接
    读倒排，能看到孤儿。用 temp 虚拟表，避免在正式 schema 里留对象。
    """
    name = "mm_chunk_fts_rowids_tmp"
    _exec(conn, f"DROP TABLE IF EXISTS temp.{name}")
    _exec(
        conn,
        f"CREATE VIRTUAL TABLE temp.{name} "
        f"USING fts5vocab('main', '{FTS_TABLE}', 'instance')",
    )
    try:
        rows = _exec(conn, f"SELECT DISTINCT doc FROM temp.{name}").fetchall()
    finally:
        _exec(conn, f"DROP TABLE temp.{name}")
    return {int(row[0]) for row in rows}


def fts_row_count(conn) -> int:
    """FTS 倒排里真实 rowid 数（不是 external-content 回表的 content 行数）。"""
    return len(_fts_rowids(conn))


def reconcile(conn) -> dict:
    """文档数/差异/完整性对账；返回可判定的计数与样本。"""
    chunk_count = int(
        _exec(
            conn,
            "SELECT COUNT(*) FROM mm_knowledge_chunk "
            "WHERE status='published' AND quality_status='approved'",
        ).fetchone()[0]
    )
    search_count = int(_exec(conn, f"SELECT COUNT(*) FROM {SEARCH_TABLE}").fetchone()[0])
    fts_ids = _fts_rowids(conn)
    fts_count = len(fts_ids)
    search_ids = {
        int(row[0])
        for row in _exec(conn, f"SELECT chunk_id FROM {SEARCH_TABLE}").fetchall()
    }
    missing = int(
        _exec(
            conn,
            f"SELECT COUNT(*) FROM mm_knowledge_chunk ch WHERE "
            f"ch.status='published' AND ch.quality_status='approved' AND NOT EXISTS "
            f"(SELECT 1 FROM {SEARCH_TABLE} s WHERE s.chunk_id=ch.id)",
        ).fetchone()[0]
    )
    orphan = int(
        _exec(
            conn,
            f"SELECT COUNT(*) FROM {SEARCH_TABLE} s WHERE NOT EXISTS "
            f"(SELECT 1 FROM mm_knowledge_chunk ch WHERE ch.id=s.chunk_id "
            f"AND ch.status='published' AND ch.quality_status='approved')",
        ).fetchone()[0]
    )
    # FTS 自身与 content table 的 rowid 对账：external-content 表允许出现
    # 「search 有行、FTS 没索引」或「FTS 有孤儿 rowid、search 没行」。
    fts_orphan = len(fts_ids - search_ids)
    fts_missing = len(search_ids - fts_ids)
    stale_ids: list[int] = []
    stale = 0
    cursor = _exec(
        conn,
        f"SELECT ch.id, ch.content, s.search_text, s.doc_len "
        f"FROM mm_knowledge_chunk ch JOIN {SEARCH_TABLE} s ON s.chunk_id=ch.id "
        f"WHERE ch.status='published' AND ch.quality_status='approved' ORDER BY ch.id",
    )
    for chunk_id, content, search_text, doc_len in cursor:
        expected, expected_len = search_text_and_len(content or "")
        if expected != (search_text or "") or expected_len != int(doc_len):
            stale += 1
            if len(stale_ids) < 20:
                stale_ids.append(int(chunk_id))
    return {
        "chunk_count": chunk_count,
        "search_count": search_count,
        "fts_count": fts_count,
        "missing": missing,
        "orphan": orphan,
        "fts_orphan": fts_orphan,
        "fts_missing": fts_missing,
        "stale": stale,
        "stale_sample": stale_ids,
        "consistent": (
            chunk_count == search_count == fts_count
            and missing == 0
            and orphan == 0
            and fts_orphan == 0
            and fts_missing == 0
            and stale == 0
        ),
    }


def integrity_check(conn) -> tuple[bool, str]:
    """FTS5 内部完整性检查；失败返回 (False, 原因)，绝不静默成功。"""
    try:
        _exec(
            conn,
            f"INSERT INTO {FTS_TABLE}({FTS_TABLE}, rank) VALUES('integrity-check', 1)",
        )
    except Exception as exc:  # noqa: BLE001 - 运维检查要把原因带出去
        return False, str(exc)
    return True, "ok"


def optimize(conn) -> None:
    """合并 FTS5 段（大量增删后执行）。"""
    _exec(conn, f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('optimize')")


def _dbstat_bytes(conn, prefix: str) -> Optional[int]:
    try:
        row = _exec(
            conn,
            "SELECT COALESCE(SUM(pgsize),0) FROM dbstat WHERE name LIKE ?",
            (prefix + "%",),
        ).fetchone()
        return int(row[0]) if row else None
    except Exception:  # noqa: BLE001 - dbstat 不是所有 SQLite 构建都启用
        return None


def status(conn) -> dict:
    """索引状态：条数、磁盘占用、词表规模、最近一次 bm25 台账。"""
    chunk_count = int(
        _exec(
            conn,
            "SELECT COUNT(*) FROM mm_knowledge_chunk "
            "WHERE status='published' AND quality_status='approved'",
        ).fetchone()[0]
    )
    search_count = int(_exec(conn, f"SELECT COUNT(*) FROM {SEARCH_TABLE}").fetchone()[0])
    fts_count = fts_row_count(conn)
    try:
        vocab_terms = int(_exec(conn, f"SELECT COUNT(*) FROM {VOCAB_TABLE}").fetchone()[0])
    except Exception:  # noqa: BLE001
        vocab_terms = 0
    last = None
    try:
        row = _exec(
            conn,
            "SELECT id, status, total_count, built_count, failed_count, activated_at "
            "FROM mm_knowledge_index WHERE index_type='bm25' ORDER BY id DESC LIMIT 1",
        ).fetchone()
        if row:
            last = {
                "id": row[0],
                "status": row[1],
                "total_count": row[2],
                "built_count": row[3],
                "failed_count": row[4],
                "activated_at": row[5],
            }
    except Exception:  # noqa: BLE001 - 数据库可能还没有台账表
        last = None
    return {
        "chunk_count": chunk_count,
        "search_count": search_count,
        "fts_count": fts_count,
        # search 行和真实倒排都可能缺：取两者较小值，避免 FTS 为空时 missing=0。
        "missing": max(0, chunk_count - min(search_count, fts_count)),
        "vocab_terms": vocab_terms,
        "fts_bytes": _dbstat_bytes(conn, FTS_TABLE),
        "search_bytes": _dbstat_bytes(conn, SEARCH_TABLE),
        "last_build": last,
    }


# ---------------------------------------------------------------------------
# 统计与候选
# ---------------------------------------------------------------------------

_version = 0
_visible_cache: dict[tuple[int, str], np.ndarray] = {}
_df_cache: dict[tuple[int, str, str], int] = {}
_doc_len_cache: Optional[dict[int, int]] = None
_doc_len_version = -1
_invisible_cache: Optional[tuple[int, Counter, list[str]]] = None
_instr_cache: dict[str, int] = {}
_vocab_cache: dict[str, Optional[int]] = {}
_underscore_cache: dict[str, bool] = {}


def _split_key(key: str) -> tuple[str, str]:
    kind, _, rest = key.partition(":")
    return kind, rest.split(":", 1)[0]


def invalidate_cache(
    course_uuids: Iterable[str] | None = None,
    *,
    affects_global: bool = True,
) -> None:
    """清统计缓存；与检索缓存的失效口径一致。

    - ``None``：全清；
    - 给出课程集合：只清这些课程与全部知识点范围的可见集合缓存，全库范围
      仅在 ``affects_global=True`` 时清。df/doc_len 缓存一律清（内容已变）。
    """
    global _version, _doc_len_cache, _doc_len_version, _invisible_cache
    global _instr_cache, _vocab_cache, _underscore_cache
    _df_cache.clear()
    _doc_len_cache = None
    _doc_len_version = -1
    _invisible_cache = None
    _instr_cache = {}
    _vocab_cache = {}
    _underscore_cache = {}
    if course_uuids is None:
        # 全清：版本号自增，所有 scope 的可见集合缓存一起过期。
        _version += 1
        _visible_cache.clear()
        return
    # 选择性失效不 bump 版本：未受影响的课程/全库可见集合仍然有效；
    # 只丢弃受影响的 scope 键。df/doc_len 等统计缓存已在上面统一清空。
    uuids = {str(uuid) for uuid in course_uuids}
    for key in list(_visible_cache):
        kind, uuid = _split_key(key[1])
        if kind == scope_mod.SCOPE_GLOBAL:
            if affects_global:
                _visible_cache.pop(key, None)
        elif kind == scope_mod.SCOPE_POINT:
            _visible_cache.pop(key, None)
        elif uuid in uuids:
            _visible_cache.pop(key, None)


def visible_chunk_ids(conn, scope: scope_mod.RetrievalScope) -> np.ndarray:
    """范围内可见 chunk id（升序 numpy 数组，带缓存）。"""
    key = (_version, scope.cache_key)
    cached = _visible_cache.get(key)
    if cached is not None:
        return cached
    ids = scope_mod.visible_chunk_ids(conn, scope) or set()
    array = np.fromiter(sorted(int(cid) for cid in ids), dtype=np.int64)
    if len(_visible_cache) >= _VISIBLE_CACHE_MAX:
        _visible_cache.pop(next(iter(_visible_cache)))
    _visible_cache[key] = array
    return array


def _doc_len_map(conn) -> dict[int, int]:
    global _doc_len_cache, _doc_len_version
    if _doc_len_cache is not None and _doc_len_version == _version:
        return _doc_len_cache
    rows = _exec(conn, f"SELECT chunk_id, doc_len FROM {SEARCH_TABLE}").fetchall()
    _doc_len_cache = {int(cid): int(dl) for cid, dl in rows}
    _doc_len_version = _version
    return _doc_len_cache


def _vocab_doc(conn, term: str) -> Optional[int]:
    if term in _vocab_cache:
        return _vocab_cache[term]
    row = _exec(conn, f"SELECT doc FROM {VOCAB_TABLE} WHERE term=?", (term,)).fetchone()
    value = int(row[0]) if row else None
    _bounded_put(_vocab_cache, term, value)
    return value


def _instr_count(conn, term: str) -> int:
    """精确统计包含 token 的文档数（用于 FTS 会拆分的 token，如 ``a_b``）。"""
    if term in _instr_cache:
        return _instr_cache[term]
    row = _exec(
        conn,
        f"SELECT COUNT(*) FROM {SEARCH_TABLE} "
        "WHERE instr(' ' || search_text || ' ', ?) > 0",
        (f" {term} ",),
    ).fetchone()
    value = int(row[0]) if row else 0
    _bounded_put(_instr_cache, term, value)
    return value


def _has_underscore_variant(conn, term: str) -> bool:
    """FTS 是否会把含下划线 token 的某一段拆成额外的 ``term`` token。

    ``tokenize`` 允许 ASCII 词含下划线（如 ``v_1``、``pid_controller``），
    unicode61 却把下划线当分隔符。于是 FTS 的 ``term='v'`` 会命中 ``v_1``，
    ``term='controller'`` 会命中 ``pid_controller``；直接拿 ``fts5vocab.doc``
    会把 df 算大（生产库实测 ``v``：3474 vs 3868）。这类词必须回退到
    ``instr`` 精确统计；普通词继续用词表（快两个数量级）。

    判定用 ``term_`` 或 ``_term`` 子串，宁可多判（多判只会慢，不会算错）。
    """
    if not term.isascii() or "_" in term:
        return False
    cached = _underscore_cache.get(term)
    if cached is not None:
        return cached
    row = _exec(
        conn,
        f"SELECT COUNT(*) FROM {SEARCH_TABLE} "
        "WHERE instr(' ' || search_text || ' ', ?) > 0 "
        "OR instr(' ' || search_text || ' ', ?) > 0",
        (f"{term}_", f"_{term}"),
    ).fetchone()
    value = bool(row and int(row[0]) > 0)
    _bounded_put(_underscore_cache, term, value)
    return value


def _invisible_stats(conn) -> tuple[int, Counter, list[str]]:
    """全局不可见块（草稿/未审核/未发布课程）的词频修正。"""
    global _invisible_cache
    if _invisible_cache is not None and _invisible_cache[0] == _version:
        return _invisible_cache
    all_ids = set(_doc_len_map(conn))
    visible = set(int(cid) for cid in visible_chunk_ids(conn, scope_mod.GLOBAL_VISIBLE))
    invisible = sorted(all_ids - visible)
    counter: Counter[str] = Counter()
    texts: list[str] = []
    for start in range(0, len(invisible), 500):
        part = invisible[start : start + 500]
        placeholders = ",".join("?" * len(part))
        rows = _exec(
            conn,
            f"SELECT search_text FROM {SEARCH_TABLE} WHERE chunk_id IN ({placeholders})",
            tuple(part),
        ).fetchall()
        for (text,) in rows:
            value = text or ""
            texts.append(value)
            counter.update(set(value.split()))
    _invisible_cache = (_version, counter, texts)
    return _invisible_cache


def _global_df(conn, term: str) -> int:
    """全局可见范围的 df。"""
    vocab = _vocab_doc(conn, term)
    if vocab is not None and not _has_underscore_variant(conn, term):
        _, counter, _ = _invisible_stats(conn)
        return max(0, vocab - counter.get(term, 0))
    total = _instr_count(conn, term)
    if total == 0:
        return 0
    _, _, texts = _invisible_stats(conn)
    needle = f" {term} "
    hidden = sum(1 for text in texts if needle in f" {text} ")
    return max(0, total - hidden)


def _global_df_all(conn, term: str) -> int:
    vocab = _vocab_doc(conn, term)
    if vocab is not None and not _has_underscore_variant(conn, term):
        return vocab
    return _instr_count(conn, term)


def _scope_df(conn, scope: scope_mod.RetrievalScope, term: str) -> int:
    key = (_version, scope.cache_key, term)
    cached = _df_cache.get(key)
    if cached is not None:
        return cached
    if scope.is_global:
        value = _global_df(conn, term)
    elif _global_df_all(conn, term) == 0:
        value = 0
    else:
        exists_sql, params = scope_mod.scope_exists_sql(
            conn, scope, "mm_chunk_fts.rowid"
        )
        if _vocab_doc(conn, term) is not None and not _has_underscore_variant(conn, term):
            row = _exec(
                conn,
                f"SELECT COUNT(*) FROM {FTS_TABLE} "
                f"WHERE {FTS_TABLE} MATCH ? AND {exists_sql}",
                (_quote(term), *params),
            ).fetchone()
        else:
            exists_sql, params = scope_mod.scope_exists_sql(
                conn, scope, "s.chunk_id"
            )
            row = _exec(
                conn,
                f"SELECT COUNT(*) FROM {SEARCH_TABLE} s "
                f"WHERE instr(' ' || s.search_text || ' ', ?) > 0 AND {exists_sql}",
                (f" {term} ", *params),
            ).fetchone()
        value = int(row[0]) if row else 0
    _bounded_put(_df_cache, key, value)
    return value


@dataclass(slots=True)
class ScopeStats:
    """一个 scope 的 BM25Plus 统计量。"""

    n_docs: int
    total_len: int
    df: dict[str, int]

    @property
    def avgdl(self) -> float:
        return self.total_len / self.n_docs if self.n_docs else 0.0


def scope_stats(conn, scope: scope_mod.RetrievalScope, terms: Iterable[str]) -> ScopeStats:
    """按 scope 统计 N / sum(doc_len) / df(term)。"""
    visible = visible_chunk_ids(conn, scope)
    lengths = _doc_len_map(conn)
    total_len = sum(lengths.get(int(cid), 0) for cid in visible)
    unique = list(dict.fromkeys(term for term in terms if term))
    df = {term: _scope_df(conn, scope, term) for term in unique}
    return ScopeStats(n_docs=int(visible.size), total_len=int(total_len), df=df)


def candidate_ids(
    conn,
    scope: scope_mod.RetrievalScope,
    terms: Iterable[str],
    *,
    limit: int = CANDIDATE_K,
) -> list[int]:
    """FTS5 召回：按 ``bm25()`` 取候选 chunk id（不做 scope 外的 JOIN 聚合）。"""
    query = match_query(terms)
    if not query or limit <= 0:
        return []
    exists_sql, params = scope_mod.scope_exists_sql(conn, scope, "mm_chunk_fts.rowid")
    rows = _exec(
        conn,
        f"SELECT {FTS_TABLE}.rowid FROM {FTS_TABLE} "
        f"WHERE {FTS_TABLE} MATCH ? AND {exists_sql} "
        f"ORDER BY bm25({FTS_TABLE}) LIMIT ?",
        (query, *params, int(limit)),
    ).fetchall()
    return [int(row[0]) for row in rows]


def fill_to(
    conn,
    scope: scope_mod.RetrievalScope,
    chunk_ids: list[int],
    need: int,
    terms: Iterable[str],
    stats: ScopeStats,
) -> list[int]:
    """补齐"一个查询词都不含"的文档，保持 BM25Plus 的 delta 常数项行为。

    BM25Plus 对每个 df>0 的查询词都给所有文档加 ``idf*delta``，所以 top-K
    在匹配文档不足 K 条时，会用"零匹配但基础分相同"的文档按 chunk_id 补齐。
    FTS5 只返回匹配文档；这里按同一规则补齐。若所有查询词的 df=0
    （整库没有这些词），基础分为 0，不补。
    """
    if len(chunk_ids) >= need:
        return chunk_ids
    if not any(stats.df.get(term, 0) > 0 for term in terms):
        return chunk_ids
    existing = set(chunk_ids)
    visible = visible_chunk_ids(conn, scope)
    filled = list(chunk_ids)
    for chunk_id in visible:
        cid = int(chunk_id)
        if cid in existing:
            continue
        filled.append(cid)
        if len(filled) >= need:
            break
    return filled


def scoring_rows(conn, chunk_ids: Iterable[int]) -> dict[int, tuple[int, tuple[str, ...]]]:
    """取候选的 doc_len 与已分词 token（不读正文，精确重排用）。"""
    ids = [int(cid) for cid in chunk_ids]
    result: dict[int, tuple[int, tuple[str, ...]]] = {}
    for start in range(0, len(ids), 5000):
        part = ids[start : start + 5000]
        placeholders = ",".join("?" * len(part))
        rows = _exec(
            conn,
            f"SELECT chunk_id, doc_len, search_text FROM {SEARCH_TABLE} "
            f"WHERE chunk_id IN ({placeholders})",
            tuple(part),
        ).fetchall()
        for chunk_id, doc_len, search_text in rows:
            result[int(chunk_id)] = (
                int(doc_len),
                tuple((search_text or "").split()),
            )
    return result


def score_documents(
    terms: Iterable[str],
    stats: ScopeStats,
    documents: dict[int, tuple[int, tuple[str, ...]]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
    delta: float = 1.0,
) -> dict[int, float]:
    """按 BM25Plus 公式计算逐文档分数。

    公式（源码核对）::

        idf(t) = ln((N + 1) / df(t))
        score += idf(t) * (delta + qf*(k1+1) /
                           (k1*(1 - b + b*dl/avgdl) + qf))

    - ``N`` 是当前 scope 的文档数，``df`` 是 scope 内含该 token 的文档数；
    - query 中重复 token 重复累加；缺失 token（df=0）贡献 0；
    - ``qf=0`` 时仍会加 ``idf*delta``，与 BM25Plus 一致。
    """
    if stats.n_docs <= 0 or not documents:
        return {}
    query_terms = list(terms)
    avgdl = stats.avgdl
    if avgdl <= 0:
        # 索引尚未回填（mm_chunk_search 为空）时没有长度统计；词法分给 0，
        # 让向量路仍可工作，启动日志已明确告警。
        return {int(chunk_id): 0.0 for chunk_id in documents}
    idf: dict[str, float] = {}
    for term in set(query_terms):
        df = stats.df.get(term, 0)
        idf[term] = math.log((stats.n_docs + 1) / df) if df > 0 else 0.0
    scores: dict[int, float] = {}
    for chunk_id, (doc_len, tokens) in documents.items():
        freq = Counter(tokens)
        score = 0.0
        for term in query_terms:
            weight = idf.get(term, 0.0)
            if weight == 0.0:
                continue
            qf = freq.get(term, 0)
            score += weight * (
                delta
                + (qf * (k1 + 1))
                / (k1 * (1 - b + b * doc_len / avgdl) + qf)
            )
        scores[int(chunk_id)] = score
    return scores


# ---------------------------------------------------------------------------
# 候选快照
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ChunkSnapshot:
    """候选的正文与元数据（脱离 ORM 会话的纯数据）。"""

    id: int
    title: str
    text: str
    terms: tuple[str, ...]
    doc_len: int
    kp_ids: tuple[int, ...]
    core_kp_id: Optional[int]
    course_uuids: tuple[str, ...]
    course_titles: tuple[str, ...]
    content_type: str


def load_snapshots(
    conn,
    scope: scope_mod.RetrievalScope,
    chunk_ids: Iterable[int],
) -> dict[int, ChunkSnapshot]:
    """按 id 读取候选正文与可见元数据（只读候选，不建全量快照）。"""
    ids = sorted({int(cid) for cid in chunk_ids})
    if not ids:
        return {}
    rows = []
    for start in range(0, len(ids), 5000):
        part = ids[start : start + 5000]
        placeholders = ",".join("?" * len(part))
        rows.extend(
            _exec(
                conn,
                "SELECT id, title, content, content_type FROM mm_knowledge_chunk "
                f"WHERE id IN ({placeholders}) ORDER BY id",
                tuple(part),
            ).fetchall()
        )
    links = scope_mod.chunk_links(conn, scope, ids)
    by_chunk: dict[int, list[tuple]] = {}
    for chunk_id, kp_id, relation_type, course_id, course_uuid, course_name in links:
        by_chunk.setdefault(int(chunk_id), []).append(
            (
                int(kp_id),
                str(relation_type),
                int(course_id),
                str(course_uuid),
                str(course_name),
            )
        )
    order = {"core": 0, "supplementary": 1, "reference": 2}
    snapshots: dict[int, ChunkSnapshot] = {}
    for chunk_id, title, content, content_type in rows:
        cid = int(chunk_id)
        meta = by_chunk.get(cid) or []
        meta.sort(key=lambda item: (order.get(item[1], 9), item[0]))
        kp_ids = tuple(dict.fromkeys(item[0] for item in meta))
        core = next((item[0] for item in meta if item[1] == "core"), None)
        courses: list[tuple[str, str]] = []
        for item in meta:
            pair = (item[3], item[4])
            if pair not in courses:
                courses.append(pair)
        terms = tuple(_tokenize(content or ""))
        snapshots[cid] = ChunkSnapshot(
            id=cid,
            title=title or f"知识内容 #{cid}",
            text=content or "",
            terms=terms,
            doc_len=len(terms),
            kp_ids=kp_ids,
            core_kp_id=core if core is not None else (kp_ids[0] if kp_ids else None),
            course_uuids=tuple(pair[0] for pair in courses),
            course_titles=tuple(pair[1] for pair in courses),
            content_type=content_type or "text",
        )
    return snapshots


__all__ = [
    "CANDIDATE_K",
    "ChunkSnapshot",
    "FTS_TABLE",
    "SEARCH_TABLE",
    "ScopeStats",
    "VOCAB_TABLE",
    "candidate_ids",
    "delete_chunk_session",
    "drop_schema",
    "ensure_chunk_conn",
    "ensure_chunk_session",
    "ensure_schema",
    "fill_to",
    "fts_row_count",
    "integrity_check",
    "invalidate_cache",
    "load_snapshots",
    "match_query",
    "optimize",
    "rebuild",
    "reconcile",
    "scope_stats",
    "score_documents",
    "scoring_rows",
    "search_text_and_len",
    "status",
    "upsert_chunk_conn",
    "upsert_chunk_session",
    "visible_chunk_ids",
]
