#!/usr/bin/env python3
"""为知识库分块建立本地向量索引（granite-embedding-97m-multilingual-r2）。

用法
----
    # 全库增量建索引（默认，可中断后重跑续上）
    .venv/bin/python scripts/build_vector_index.py --all

    # 只建一门课
    .venv/bin/python scripts/build_vector_index.py --course course_xxxx

    # 全部重算（换模型、改编码文本整形后用）
    .venv/bin/python scripts/build_vector_index.py --all --rebuild

    # 看状态，不编码
    .venv/bin/python scripts/build_vector_index.py --status

    # 在开发库副本上验证（不碰主库）
    .venv/bin/python scripts/build_vector_index.py --all --db data/mechmind_dev.db

设计要点（均为本机实测约束）
----------------------------
- 线程固定 8、批大小固定 1：本机 3.9GB 内存，16 线程 + batch=32 会被 OOM kill；
  批大小为什么必须是 1（这份 quint8 导出的激活量化是逐张量的，同批不同文本
  会互相影响），见 ``app/services/embedding_local.py`` 的 ``encode()``；
- 每 500 块打一次进度，Ctrl-C 后重跑只补缺失部分（按 model+dim+text_sha 跳过）；
- 内存峰值 ≈ 模型 420MB + 单批 hidden state，实测 496MB；不要并发跑两份。

注意：默认读写 ``MECHMIND_DB_PATH`` 指定的库。**不要直接对主库跑**，
先由主代理确认时机（8000 端口有另一个代理在写语料）。
"""

from __future__ import annotations

import argparse
import logging
import os
import resource
import sys
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
SERVER = PROJ / "server"
# 让 `python scripts/build_vector_index.py` 能找到 app 包
sys.path.insert(0, str(SERVER))

logger = logging.getLogger("build_vector_index")


def _rss_mb() -> float:
    """当前进程 RSS（MB）。"""
    try:
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def _peak_rss_mb() -> float:
    """进程峰值 RSS（MB，来自 getrusage）。"""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _print_status() -> int:
    from sqlalchemy import func
    from sqlmodel import Session, select

    from app.config import settings
    from app.db import engine
    from app.models import ChunkVector, Course
    from app.services import scope, vector_index

    with Session(engine) as session:
        state = vector_index.index_state(session)
        print(f"数据库：{settings.db_file}")
        print(f"模型：{state['model_name']}")
        print(f"分块总数：{state['chunk_count']}")
        print(f"已有向量：{state['vector_count']}（缺失 {state['missing']}）")
        print(f"向量来源模型：{state['models'] or '无'}")
        print(f"维度：{state['dims'] or '无'}")
        for key in ("built_at", "model", "dim"):
            if key in state["meta"]:
                print(f"元数据 {key}：{state['meta'][key]}")
        fresh = vector_index.is_fresh(session)
        print(f"与当前分块集合是否一致：{'是' if fresh else '否（需要重建）'}")
        if state["vector_count"]:
            stats = vector_index.matrix_stats(session)
            print(
                f"内存矩阵：{stats['rows']} 行 × {stats['dim']} 维 "
                f"≈ {stats['bytes'] / 1048576:.1f} MB"
            )
        print("\n按课程：")
        for uuid, name in session.exec(select(Course.course_uuid, Course.name)).all():
            chunk_ids = scope.visible_chunk_ids(session, scope.for_course(str(uuid))) or set()
            total = len(chunk_ids)
            have = (
                session.exec(
                    select(func.count(ChunkVector.chunk_id)).where(
                        ChunkVector.chunk_id.in_(chunk_ids),  # type: ignore[attr-defined]
                        ChunkVector.model_name == state["model_name"],
                        ChunkVector.model_version == state["model_version"],
                    )
                ).one()
                if chunk_ids
                else 0
            )
            print(f"  {name}（{uuid}）：{have}/{total}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="建立本地向量索引")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="全库建索引")
    group.add_argument("--course", metavar="UUID", help="只处理某门课")
    group.add_argument("--status", action="store_true", help="只看状态，不编码")
    parser.add_argument("--rebuild", action="store_true", help="忽略已有向量全部重算")
    parser.add_argument("--batch", type=int, default=None, help="编码批大小（默认取配置 1）")
    parser.add_argument("--db", default=None, help="覆盖 MECHMIND_DB_PATH（在副本上验证）")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    # 必须在 import app 之前设置：app.db 在模块加载时就用 settings 建 engine
    if args.db:
        os.environ["MECHMIND_DB_PATH"] = args.db

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    if args.status:
        return _print_status()

    from sqlmodel import Session

    from app.config import settings
    from app.db import engine, init_db
    from app.services import embedding_local, vector_index

    print(f"数据库：{settings.db_file}")
    print(f"模型目录：{settings.embedding_path}")

    init_db(seed_admin=False)

    if not embedding_local.available():
        print(
            f"模型文件缺失：{settings.embedding_path}\n"
            "请先运行 scripts/fetch_embedding_model.py，或设置 MECHMIND_EMBEDDING_MODEL_DIR",
            file=sys.stderr,
        )
        return 2

    started = time.time()
    with Session(engine) as session:
        report = vector_index.build_index(
            session,
            None if args.all else args.course,
            force=args.rebuild,
            batch=args.batch,
            progress=print,
        )
    elapsed = time.time() - started
    print("\n完成：", report.as_dict())
    print(f"总耗时 {elapsed:.1f}s（{elapsed / 60:.1f} 分钟）")
    print(f"当前 RSS {_rss_mb():.0f} MB / 峰值 RSS {_peak_rss_mb():.0f} MB")
    print(
        f"库文件：{settings.db_file}"
        f"（{settings.db_file.stat().st_size / 1048576:.1f} MB）"
    )
    if report.failed:
        print(f"失败 {len(report.failed)} 块（重跑即可补齐）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
