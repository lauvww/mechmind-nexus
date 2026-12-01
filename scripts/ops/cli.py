"""机理智枢运维命令行入口（生产环境用）。

用法（项目根）::

    docker compose run --rm api python scripts/ops/cli.py <命令> [参数]

命令：
    model-fetch     下载 / 校验本地向量模型（装机器、模型文件缺失时）
    index-build     重建向量索引（导入新资料后必做）
    index-status    查看索引状态（FTS5 / 向量 / 是否与当前内容一致）
    fts             FTS5 词法索引：status / rebuild / check / optimize
    evidence-scan   扫描证据判定阈值（语料规模大变后重新标定）

这些是**生产运维动作**。Server 不反向依赖本脚本；本脚本只调用 Server 服务。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
SERVER = PROJ / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))


def _cmd_model_fetch(argv: list[str]) -> int:
    embedding_scripts = Path(__file__).resolve().parent / "embedding"
    if str(embedding_scripts) not in sys.path:
        sys.path.insert(0, str(embedding_scripts))
    from embedding_fetch import fetch_model

    return fetch_model(argv)


def _cmd_index_build(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="index-build", description="重建向量索引")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="全库重建")
    group.add_argument("--course", metavar="UUID", help="只处理某门课")
    parser.add_argument("--rebuild", action="store_true", help="忽略已有向量全部重算")
    parser.add_argument("--batch", type=int, default=None, help="编码批大小（默认取配置）")
    parser.add_argument(
        "--threads",
        type=int,
        default=8,
        help="编码线程数（默认 8；服务进程默认 1，批量建索引时才用多线程）",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    from sqlmodel import Session

    from app.config import settings
    from app.db import engine, init_db
    from app.services.knowledge import embedding, fts_index, vector_index

    init_db(seed_admin=False)
    # 服务进程为了省 CPU 用 1 个线程；批量建索引是独立进程，这里显式调高。
    # 必须在第一次 encode 之前设置：LocalEmbedder 是进程内单例。
    settings.embedding_threads = max(1, int(args.threads))
    if not embedding.available():
        print(
            f"模型文件缺失：{settings.embedding_path}\n"
            "先运行：python scripts/ops/cli.py model-fetch",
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
        fts_index.invalidate_cache()

    elapsed = time.time() - started
    print("\n完成：", report.as_dict())
    print(f"总耗时 {elapsed / 60:.1f} 分钟")
    if report.failed:
        print(f"失败 {len(report.failed)} 块（重跑即可补齐）", file=sys.stderr)
        return 1
    return 0


def _cmd_index_status(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="index-status", description="索引状态")
    parser.parse_args(argv)

    from sqlalchemy import func
    from sqlmodel import Session, select

    from app.config import settings
    from app.db import engine
    from app.models import ChunkVector, Course, KnowledgeChunk
    from app.services.knowledge import fts_index, scope, vector_index

    with Session(engine) as session:
        state = vector_index.index_state(session)
        total = int(session.exec(select(func.count()).select_from(KnowledgeChunk)).one())
        fts_state = fts_index.status(session)
        print(f"数据库：{settings.db_file}")
        print(f"模型：{state['model_name']} / {state['model_version']}")
        print(f"知识内容：{total} 条")
        print(
            f"FTS5 词法索引：{fts_state['search_count']}/{fts_state['chunk_count']} 条"
            f"（缺失 {fts_state['missing']}，词表 {fts_state['vocab_terms']}）"
        )
        print(f"已有向量：{state['vector_count']}（缺失 {state['missing']}）")
        print(f"维度：{state['dims'] or '无'}")
        fresh = vector_index.is_fresh(session) and state["missing"] == 0
        print(f"索引与内容一致：{'是' if fresh else '否（需要 index-build）'}")

        print("\n按课程：")
        for uuid, name in session.exec(select(Course.course_uuid, Course.name)).all():
            chunk_ids = scope.visible_chunk_ids(session, scope.for_course(str(uuid))) or set()
            if not chunk_ids:
                print(f"  {name}：0 条内容")
                continue
            have = session.exec(
                select(func.count(ChunkVector.chunk_id)).where(
                    ChunkVector.chunk_id.in_(chunk_ids),  # type: ignore[attr-defined]
                    ChunkVector.model_name == state["model_name"],
                    ChunkVector.model_version == state["model_version"],
                )
            ).one()
            print(f"  {name}：{have}/{len(chunk_ids)}")
    return 0


def _cmd_fts(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fts", description="FTS5 词法索引运维（status/rebuild/check/optimize）"
    )
    parser.add_argument("action", choices=("status", "rebuild", "check", "optimize"))
    parser.add_argument("--db", default=None, help="覆盖 MECHMIND_DB_PATH")
    args = parser.parse_args(argv)
    if args.db:
        import os

        os.environ["MECHMIND_DB_PATH"] = args.db

    from sqlmodel import Session

    from app.config import settings
    from app.db import engine, init_db
    from app.services.knowledge import fts_index, ingestion

    init_db(seed_admin=False)
    with Session(engine) as session:
        print(f"数据库：{settings.db_file}")
        if args.action == "status":
            print(json.dumps(fts_index.status(session), ensure_ascii=False, indent=2))
            return 0
        if args.action == "rebuild":
            try:
                report = fts_index.rebuild(session, progress=print)
                session.commit()
            except Exception as exc:  # noqa: BLE001 - 运维命令必须显式失败
                session.rollback()
                print(f"[FAIL] FTS5 重建失败：{exc}", file=sys.stderr)
                return 1
            fts_index.invalidate_cache()
            state = fts_index.status(session)
            ingestion.record_index(
                session,
                index_type="bm25",
                status="ready",
                total_count=state["chunk_count"],
                built_count=state["search_count"],
                failed_count=state["missing"],
                model_name="fts5",
                model_version="unicode61",
                corpus_revision=f"chunks-{state['chunk_count']}",
            )
            print(json.dumps(report, ensure_ascii=False))
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0 if state["missing"] == 0 else 1
        if args.action == "check":
            report = fts_index.reconcile(session)
            ok, reason = fts_index.integrity_check(session)
            session.rollback()
            report["integrity_ok"] = ok
            report["integrity_reason"] = reason
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["consistent"] and ok else 1
        # optimize
        fts_index.optimize(session)
        session.commit()
        print("FTS5 optimize 完成")
        return 0


def _cmd_evidence_scan(argv: list[str]) -> int:
    """把证据阈值的扫描/冻结验证转发到标定脚本（标定逻辑留在原处）。"""
    script = PROJ / "scripts" / "ops" / "indexing" / "calibrate_evidence.py"
    if not script.is_file():
        print(f"找不到标定脚本：{script}", file=sys.stderr)
        return 2
    import runpy

    sys.argv = [str(script), *argv]
    runpy.run_path(str(script), run_name="__main__")
    return 0


COMMANDS = {
    "model-fetch": _cmd_model_fetch,
    "index-build": _cmd_index_build,
    "index-status": _cmd_index_status,
    "fts": _cmd_fts,
    "evidence-scan": _cmd_evidence_scan,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/ops/cli.py",
        description="机理智枢运维命令",
    )
    parser.add_argument("command", choices=sorted(COMMANDS), help="要执行的命令")
    parser.add_argument("args", nargs=argparse.REMAINDER, help="命令参数")
    parsed = parser.parse_args(argv)
    return COMMANDS[parsed.command](parsed.args)


if __name__ == "__main__":
    raise SystemExit(main())