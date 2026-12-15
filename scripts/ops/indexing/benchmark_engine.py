"""Knowledge Engine 2.0 运行时性能与内存基准（真实本地模型 + 真实数据库副本）。

测量并输出：
- 首次加载 Granite / Cross-Encoder / 三粒度向量矩阵耗时；
- 查询编码、Scope 计划、三路并行召回（含各通道与并行墙钟）、融合、精排、
  Evidence 确定性整理、端到端总耗时的均值 / P50 / P95；
- 进程 VmHWM（峰值 RSS）与 VmRSS（当前 RSS）。

用法::

    python scripts/ops/indexing/benchmark_engine.py --db data/mechmind_copy.db --queries 20
    python scripts/ops/indexing/benchmark_engine.py --db data/mechmind_copy.db --no-rerank
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parents[3]
SERVER = PROJ / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

DEFAULT_QUERIES = [
    "齿轮传动的失效形式有哪些",
    "滚动轴承的寿命怎么计算",
    "带传动为什么存在弹性滑动",
    "机械臂由哪些部分组成",
    "液压泵的选型需要确定什么参数",
    "螺纹连接防松的方法有哪些",
    "轴的强度校核步骤",
    "凸轮机构的运动规律",
    "材料的热处理工艺有哪些",
    "汽车悬架的作用是什么",
]


def _mem_mb() -> dict:
    status = Path("/proc/self/status").read_text(encoding="utf-8")
    values = {}
    for line in status.splitlines():
        if line.startswith(("VmRSS:", "VmHWM:", "VmPeak:")):
            key, _, rest = line.partition(":")
            values[key] = round(int(rest.strip().split()[0]) / 1024.0, 1)
    return values


def _stats(values: list[float]) -> dict:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        "avg": round(statistics.mean(ordered), 2),
        "p50": round(ordered[len(ordered) // 2], 2),
        "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2),
        "max": round(ordered[-1], 2),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Knowledge Engine 2.0 性能/内存基准")
    parser.add_argument("--db", default=None, help="覆盖 MECHMIND_DB_PATH（建议副本）")
    parser.add_argument("--queries", type=int, default=20, help="循环查询条数")
    parser.add_argument("--no-rerank", action="store_true", help="关闭精排")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    if args.db:
        os.environ["MECHMIND_DB_PATH"] = args.db

    from sqlmodel import Session

    from app.config import settings
    from app.db import engine
    from app.services.knowledge import embedding, evidence, reranker, retrieval, scope, vector_index

    if args.no_rerank:
        os.environ["MECHMIND_RERANKER_ENABLED"] = "false"
        settings.reranker_enabled = False

    mem_start = _mem_mb()
    t0 = time.perf_counter()
    with Session(engine) as session:
        stores = {
            "point": vector_index.load_point_store(session),
            "unit": vector_index.load_unit_store(session),
            "segment": vector_index.load_segment_store(session),
        }
        matrix_ms = (time.perf_counter() - t0) * 1000.0
        t1 = time.perf_counter()
        embedding.get_embedder()._ensure_loaded()  # noqa: SLF001
        granite_load_ms = (time.perf_counter() - t1) * 1000.0
        t2 = time.perf_counter()
        reranker_loaded = reranker.get_reranker().warmup()
        rerank_load_ms = (time.perf_counter() - t2) * 1000.0
        load_mem = _mem_mb()

        config = retrieval.RetrievalConfig.from_settings()
        settings.evidence_llm_enabled = False  # 基准测确定性证据整理（LLM 可选）
        # 预热一次（编码/矩阵/精排）
        warm = retrieval.retrieve(
            session, scope.GLOBAL_VISIBLE, DEFAULT_QUERIES[0], top_k=5, config=config
        )
        evidence.evaluate_evidence(
            session, DEFAULT_QUERIES[0], warm, use_llm=False
        )
        queries = [
            DEFAULT_QUERIES[i % len(DEFAULT_QUERIES)] for i in range(max(1, args.queries))
        ]
        rows: list[dict] = []
        evidence_ms: list[float] = []
        for query in queries:
            response = retrieval.retrieve(
                session, scope.GLOBAL_VISIBLE, query, top_k=5, config=config
            )
            t_ev = time.perf_counter()
            report = evidence.evaluate_evidence(
                session, query, response, use_llm=False
            )
            ev_ms = (time.perf_counter() - t_ev) * 1000.0
            evidence_ms.append(ev_ms)
            rows.append(
                {
                    "query": query,
                    "encode_ms": response.timings_ms.get("query_encode_ms", 0.0),
                    "scope_plan_ms": response.timings_ms.get("scope_plan_ms", 0.0),
                    "kp_channel_ms": response.timings_ms.get("knowledge_point_ms", 0.0),
                    "unit_channel_ms": response.timings_ms.get("knowledge_unit_ms", 0.0),
                    "segment_channel_ms": response.timings_ms.get("semantic_segment_ms", 0.0),
                    "parallel_recall_wall_ms": response.timings_ms.get(
                        "parallel_recall_wall_ms", 0.0
                    ),
                    "recall_total_ms": response.timings_ms.get("recall_total_ms", 0.0),
                    "fusion_ms": response.timings_ms.get("fusion_ms", 0.0),
                    "rerank_ms": response.timings_ms.get("rerank_ms", 0.0),
                    "rerank_infer_ms": response.timings_ms.get("rerank_infer_ms", 0.0),
                    "evidence_ms": ev_ms,
                    "total_ms": response.total_ms,
                    "candidates": len(response.candidates),
                    "evidence_status": report.status,
                    "rerank_used": response.rerank_used,
                }
            )
        summary = {
            "store_rows": {
                "knowledge_point": stores["point"].size,
                "knowledge_unit": stores["unit"].size,
                "semantic_segment": stores["segment"].size,
            },
            "load_ms": {
                "matrix": round(matrix_ms, 2),
                "granite": round(granite_load_ms, 2),
                "reranker": round(rerank_load_ms, 2),
            },
            "memory_mb": {"start": mem_start, "after_load": load_mem, "end": _mem_mb()},
            "reranker_warmup": reranker_loaded,
            "reranker_used": sum(1 for row in rows if row["rerank_used"]),
            "queries": len(rows),
            "timings_ms": {
                key: _stats([float(row[key]) for row in rows])
                for key in (
                    "encode_ms",
                    "scope_plan_ms",
                    "kp_channel_ms",
                    "unit_channel_ms",
                    "segment_channel_ms",
                    "parallel_recall_wall_ms",
                    "recall_total_ms",
                    "fusion_ms",
                    "rerank_ms",
                    "rerank_infer_ms",
                    "evidence_ms",
                    "total_ms",
                )
            },
            "evidence_status_counts": {
                status: sum(1 for row in rows if row["evidence_status"] == status)
                for status in sorted({row["evidence_status"] for row in rows})
            },
            "sample": rows[:3],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if args.out:
            Path(args.out).write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
