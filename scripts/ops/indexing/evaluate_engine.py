"""Knowledge Engine 2.0 自动化消融评估（非人工标注、不代表真实用户准确率）。

从现有规范知识内容自动生成回归查询（确定性种子抽取知识片段中的完整句子），
以"父级规范知识内容 chunk_id"为相关目标，比较三种配置在同一批查询上的
检索排序质量：

1. ``unit_only``：仅知识单元级向量（原有单粒度完整内容向量思路）；
2. ``multi``：知识点 + 知识单元 + 语义片段三路加权 RRF 融合；
3. ``multi_rerank``：三路融合 + 本地 Cross-Encoder 精排。

同时输出平均总检索耗时。用法::

    python scripts/ops/indexing/evaluate_engine.py --sample 100 --top-k 5
    python scripts/ops/indexing/evaluate_engine.py --db /tmp/copy.db --out /tmp/eval.json

说明：没有人工检索标注集，也不引入线上反馈；查询与相关性均由现有正文自动派生，
只能作为工程回归/消融参考，不能当作线上真实用户准确率。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parents[3]
SERVER = PROJ / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

_SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")


def _auto_queries(chunks: list[tuple[int, str, str]], sample: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    candidates = []
    for chunk_id, title, content in chunks:
        sentences = [
            s.strip()
            for s in _SENTENCE_RE.findall(content or "")
            if len(s.strip()) >= 14
        ]
        if not sentences:
            continue
        candidates.append((chunk_id, title, sentences))
    rng.shuffle(candidates)
    selected = candidates[: max(1, sample)]
    queries = []
    for chunk_id, title, sentences in selected:
        # 从正文中部抽一句（避免永远取开头），自动生成本轮回归查询
        sentence = sentences[len(sentences) // 2]
        query = sentence[:100]
        queries.append({"query": query, "target_chunk_id": chunk_id, "title": title})
    return queries


def _metrics(ranked_ids: list[int], target: int, top_k: int) -> tuple[float, float, float]:
    ranked = ranked_ids[:top_k]
    hit = 1.0 if target in ranked else 0.0
    rank = ranked.index(target) + 1 if target in ranked else 0
    mrr = 1.0 / rank if rank else 0.0
    dcg = 1.0 / math.log2(rank + 1) if rank else 0.0
    idcg = 1.0
    ndcg = dcg / idcg if rank else 0.0
    return hit, mrr, ndcg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Knowledge Engine 2.0 自动消融评估")
    parser.add_argument("--db", default=None, help="覆盖 MECHMIND_DB_PATH（建议副本）")
    parser.add_argument("--sample", type=int, default=100, help="自动生成查询数量")
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--out", default=None, help="可选 JSON 结果输出路径")
    args = parser.parse_args(argv)
    if args.db:
        import os

        os.environ["MECHMIND_DB_PATH"] = args.db

    from sqlmodel import Session, select

    from app.config import settings
    from app.db import engine
    from app.models import KnowledgeChunk
    from app.services.knowledge import retrieval, scope

    with Session(engine) as session:
        rows = session.exec(
            select(KnowledgeChunk.id, KnowledgeChunk.title, KnowledgeChunk.content)
            .where(
                KnowledgeChunk.status == "published",
                KnowledgeChunk.quality_status == "approved",
            )
            .order_by(KnowledgeChunk.id.asc())  # type: ignore[attr-defined]
        ).all()
        chunks = [(int(r[0]), str(r[1] or ""), str(r[2] or "")) for r in rows]
        queries = _auto_queries(chunks, args.sample, args.seed)
        if not queries:
            print("没有可用查询", file=sys.stderr)
            return 2
        modes = {
            "unit_only": retrieval.RetrievalConfig(
                kp_top_k=0,
                unit_top_k=20,
                segment_top_k=0,
                fused_pool=20,
                reranker_enabled=False,
            ),
            "multi": retrieval.RetrievalConfig(
                kp_top_k=5,
                unit_top_k=20,
                segment_top_k=30,
                fused_pool=30,
                reranker_enabled=False,
            ),
            "multi_rerank": retrieval.RetrievalConfig(
                kp_top_k=5,
                unit_top_k=20,
                segment_top_k=30,
                fused_pool=30,
                reranker_enabled=True,
                reranker_top_n=20,
            ),
        }
        results: dict[str, dict] = {}
        # 预热一次模型/矩阵，避免把首次加载时间算进单查询延迟
        warm = retrieval.retrieve(
            session, scope.GLOBAL_VISIBLE, queries[0]["query"], top_k=args.top_k, config=modes["multi_rerank"]
        )
        print(f"数据库：{settings.db_file}；自动查询 {len(queries)} 条；模型/矩阵预热：{warm.total_ms:.1f} ms")

        for mode_name, config in modes.items():
            hits = mrr = ndcg = 0.0
            latencies: list[float] = []
            rerank_used = 0
            for item in queries:
                started = time.perf_counter()
                response = retrieval.retrieve(
                    session,
                    scope.GLOBAL_VISIBLE,
                    item["query"],
                    top_k=args.top_k,
                    config=config,
                )
                latencies.append((time.perf_counter() - started) * 1000.0)
                if response.rerank_used:
                    rerank_used += 1
                ranked = [row.chunk_id for row in response.candidates]
                h, m, n = _metrics(ranked, item["target_chunk_id"], args.top_k)
                hits += h
                mrr += m
                ndcg += n
            total = len(queries)
            results[mode_name] = {
                "queries": total,
                f"recall@{args.top_k}": round(hits / total, 4),
                f"mrr@{args.top_k}": round(mrr / total, 4),
                f"ndcg@{args.top_k}": round(ndcg / total, 4),
                "avg_ms": round(sum(latencies) / total, 2),
                "p50_ms": round(sorted(latencies)[total // 2], 2),
                "p95_ms": round(sorted(latencies)[min(total - 1, int(total * 0.95))], 2),
                "rerank_used": rerank_used,
            }
            print(f"{mode_name}: {json.dumps(results[mode_name], ensure_ascii=False)}")

    output = {
        "note": "自动生成回归消融，不是人工标注检索集，不代表真实用户准确率",
        "sample": len(queries),
        "seed": args.seed,
        "top_k": args.top_k,
        "results": results,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
