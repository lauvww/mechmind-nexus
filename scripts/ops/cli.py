"""机理智枢运维命令行入口（生产环境用）。

用法（项目根）::

    docker compose run --rm api python scripts/ops/cli.py <命令> [参数]

命令：
    model-fetch      下载 / 校验本地 Granite 向量模型
    reranker-fetch   下载 / 校验本地 Cross-Encoder 精排模型
    index-build      增量/重建三粒度向量索引（知识点 / 知识单元 / 语义片段）
    index-status     查看三粒度索引状态、内容版本与矩阵缓存

运维命令只调用 Server 包实现，不反向被 Server 导入。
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

GRANULARITIES = ("knowledge_unit", "semantic_segment", "knowledge_point")


def _cmd_model_fetch(argv: list[str]) -> int:
    embedding_scripts = Path(__file__).resolve().parent / "embedding"
    if str(embedding_scripts) not in sys.path:
        sys.path.insert(0, str(embedding_scripts))
    from embedding_fetch import fetch_model

    return fetch_model(argv)


def _cmd_reranker_fetch(argv: list[str]) -> int:
    embedding_scripts = Path(__file__).resolve().parent / "embedding"
    if str(embedding_scripts) not in sys.path:
        sys.path.insert(0, str(embedding_scripts))
    from reranker_fetch import fetch_reranker

    return fetch_reranker(argv)


def _cmd_index_build(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="index-build", description="构建/重建 Knowledge Engine 多粒度向量索引"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="全库构建")
    group.add_argument("--course", metavar="UUID", help="只处理某门课")
    parser.add_argument(
        "--granularity",
        default="all",
        help="all 或逗号分隔：knowledge_unit,semantic_segment,knowledge_point",
    )
    parser.add_argument("--rebuild", action="store_true", help="忽略已有向量全部重算")
    parser.add_argument("--batch", type=int, default=None, help="写库/编码批大小")
    parser.add_argument(
        "--threads",
        type=int,
        default=8,
        help="Granite 编码线程数（默认 8；服务进程默认 1）",
    )
    parser.add_argument(
        "--shard",
        default=None,
        metavar="MOD:INDEX",
        help="可选：分片并行构建知识单元/语义片段（如 2:0 与 2:1 并行；不写全局签名）",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    if args.granularity == "all":
        granularities = GRANULARITIES
    else:
        granularities = tuple(
            item.strip() for item in args.granularity.split(",") if item.strip()
        )
        invalid = [item for item in granularities if item not in GRANULARITIES]
        if invalid or not granularities:
            print(f"未知粒度：{invalid or args.granularity}", file=sys.stderr)
            return 2

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    from sqlmodel import Session

    from app.config import settings
    from app.db import engine, init_db
    from app.services.knowledge import embedding, vector_index

    init_db(seed_admin=False)
    settings.embedding_threads = max(1, int(args.threads))
    if not embedding.available():
        print(
            f"模型文件缺失：{settings.embedding_path}\n"
            "先运行：python scripts/ops/cli.py model-fetch",
            file=sys.stderr,
        )
        return 2

    chunk_filter = None
    if args.shard:
        try:
            mod_text, index_text = args.shard.split(":", 1)
            mod, shard_index = int(mod_text), int(index_text)
        except ValueError:
            print("--shard 格式应为 MOD:INDEX（例如 2:0）", file=sys.stderr)
            return 2
        if mod < 2 or not 0 <= shard_index < mod:
            print("--shard 参数越界：MOD>=2 且 0<=INDEX<MOD", file=sys.stderr)
            return 2
        if "knowledge_point" in granularities:
            print("--shard 只用于 knowledge_unit/semantic_segment，请用 --granularity 指定", file=sys.stderr)
            return 2
        chunk_filter = lambda chunk_id: chunk_id % mod == shard_index  # noqa: E731

    started = time.time()
    with Session(engine) as session:
        reports = vector_index.build_all_indexes(
            session,
            None if args.all else args.course,
            force=args.rebuild,
            batch=args.batch,
            granularities=granularities,
            progress=print,
            chunk_filter=chunk_filter,
        )
    elapsed = time.time() - started
    print("\n完成：")
    failed = False
    for name, report in reports.items():
        print(f"  {name}: {json.dumps(report.as_dict(), ensure_ascii=False)}")
        failed = failed or bool(report.failed)
    print(f"总耗时 {elapsed / 60:.1f} 分钟（{elapsed:.1f}s）")
    return 1 if failed else 0


def _cmd_index_status(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="index-status", description="多粒度索引状态")
    parser.parse_args(argv)
    from sqlmodel import Session, select

    from app.config import settings
    from app.db import engine
    from app.models import (
        ChunkVector,
        Course,
        KnowledgeChunk,
        KnowledgePointVector,
        SemanticSegment,
    )
    from app.services.knowledge import embedding, scope, vector_index
    from sqlalchemy import func

    with Session(engine) as session:
        state = vector_index.index_state(session)
        total = len(session.exec(select(KnowledgeChunk.id)).all())
        print(f"数据库：{settings.db_file}")
        print(f"模型：{state['model_name']} / {state['model_version']}")
        print(
            f"编码配置：{state['encoding_config_version']}  索引版本：{state['index_version']}"
        )
        print(f"知识内容：{total} 条（有效 {state['chunk_count']} 条）")
        print(
            "知识单元向量：ready {ready} / stale {stale} / missing {missing}".format(
                **state["unit"]
            )
        )
        print(
            "语义片段：ready {ready} / stale {stale}".format(
                **state["semantic_segment"]
            )
        )
        print(
            "知识点向量：ready {ready} / stale {stale}".format(
                **state["knowledge_point"]
            )
        )
        fresh = state["fresh"]
        print(
            "与当前内容一致："
            f"unit={fresh['knowledge_unit']} "
            f"segment={fresh['semantic_segment']} "
            f"point={fresh['knowledge_point']}"
        )
        print("矩阵缓存：", json.dumps(state["matrix_cache"], ensure_ascii=False))
        print("按课程：")
        for uuid, name in session.exec(select(Course.course_uuid, Course.name)).all():
            chunk_ids = scope.visible_chunk_ids(session, scope.for_course(str(uuid))) or set()
            if not chunk_ids:
                print(f"  {name}：0 条内容")
                continue
            part = sorted(chunk_ids)[:5000]
            have = session.exec(
                select(func.count()).select_from(ChunkVector).where(
                    ChunkVector.chunk_id.in_(part),
                    ChunkVector.model_name == vector_index.MODEL_NAME,
                    ChunkVector.model_version == vector_index.MODEL_VERSION,
                    ChunkVector.status == "ready",
                )
            ).one()
            seg_have = session.exec(
                select(func.count()).select_from(SemanticSegment).where(
                    SemanticSegment.chunk_id.in_(part),
                    SemanticSegment.model_name == vector_index.MODEL_NAME,
                    SemanticSegment.model_version == vector_index.MODEL_VERSION,
                    SemanticSegment.status == "ready",
                )
            ).one()
            print(f"  {name}：知识单元 {have}/{len(chunk_ids)}，语义片段 {seg_have}（首批≤5000块）")
    return 0


COMMANDS = {
    "model-fetch": _cmd_model_fetch,
    "reranker-fetch": _cmd_reranker_fetch,
    "index-build": _cmd_index_build,
    "index-status": _cmd_index_status,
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
