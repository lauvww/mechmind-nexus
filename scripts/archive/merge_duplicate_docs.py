#!/usr/bin/env python3
"""按知识点分组，用 5-gram 重合度区分「真重复」与「互补」，再合并真重复的。

为什么不能按知识点直接合并
--------------------------
同一个知识点下挂多份资料是**设计如此**：教材讲概念、习题册给例题、答案册给解法，
学生要能分别检索到「讲解」和「例题」。一刀切合并会把它们搅成一份，
检索「螺栓强度校核的例题」时就再也分不清哪段是讲解、哪段是题。

所以合并的判据是**内容重合度**，不是知识点相同：

- 5-gram Jaccard ≥ 0.90 → 同一份内容的两份拷贝（或母本与完整子集）→ 合并
- 0.60 ~ 0.90 → 部分重合，按章子集与母本常见 → 报告出来由人定
- < 0.60 → 互补（教材 vs 习题）→ 不动

合并策略：保留正文更长的那份（信息不丢），删掉另一份及其分块。

用法：
    python scripts/merge_duplicate_docs.py            # 只分析
    python scripts/merge_duplicate_docs.py --apply    # 分析 + 合并
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

N = 5
DUP_THRESHOLD = 0.90
PARTIAL_THRESHOLD = 0.60


def shingles(raw: str) -> set[int]:
    """字符 5-gram 的哈希集合（中文按字、英文按词都不敏感，直接按字符）。"""
    if not raw:
        return set()
    cleaned = "".join(raw.split())
    if len(cleaned) < N:
        return {hash(cleaned)}
    return {
        int(hashlib.blake2b(cleaned[i : i + N].encode("utf-8"), digest_size=8).hexdigest(), 16)
        for i in range(0, len(cleaned) - N + 1, N)
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(
            text("select id, course_uuid, kp_id, title, raw_text from mm_knowledge_document")
        ).all()
        kp_names = {
            kp_id: (title or "").strip() or (code or "")
            for kp_id, code, title in session.exec(
                text("select id, code, title from mm_knowledge_point")
            ).all()
        }
        course_names = {c: t for c, t in session.exec(text("select course_uuid, title from mm_course")).all()}
        chunk_counts = {
            doc_id: n
            for doc_id, n in session.exec(
                text("select document_id, count(*) from mm_knowledge_chunk group by document_id")
            ).all()
        }

        # 按 (课程, 知识点) 分组
        groups: dict[tuple[str, int | None], list[tuple]] = defaultdict(list)
        for row in docs:
            doc_id, course_uuid, kp_id, title, raw = row
            groups[(course_uuid, kp_id)].append(row)

        sig: dict[int, set[int]] = {}
        exact: dict[str, list[int]] = defaultdict(list)
        for row in docs:
            doc_id, _c, _k, _t, raw = row
            sig[doc_id] = shingles(raw or "")
            exact[hashlib.sha256((raw or "").encode()).hexdigest()].append(doc_id)

        duplicates: list[tuple[int, int, float]] = []   # (保留, 删除, 相似度)
        partial: list[tuple[int, int, float]] = []
        for (course_uuid, kp_id), rows in groups.items():
            if len(rows) < 2:
                continue
            for i in range(len(rows)):
                for j in range(i + 1, len(rows)):
                    a, b = rows[i][0], rows[j][0]
                    sa, sb = sig[a], sig[b]
                    if not sa or not sb:
                        continue
                    inter = len(sa & sb)
                    if inter == 0:
                        continue
                    jaccard = inter / len(sa | sb)
                    keep, drop = (a, b) if len(docs_len(rows, a)) >= len(docs_len(rows, b)) else (b, a)
                    if jaccard >= DUP_THRESHOLD:
                        duplicates.append((keep, drop, jaccard))
                    elif jaccard >= PARTIAL_THRESHOLD:
                        partial.append((keep, drop, jaccard))

        # 正文完全相同的优先（跨课重复也在这里显形）
        exact_pairs = [(v[0], v[1], 1.0) for v in exact.values() if len(v) > 1]

        print(f"资料 {len(docs)} 份，知识点 {len(kp_names)} 个")
        print(f"同知识点内 5-gram 重合 ≥{DUP_THRESHOLD:.2f} 的对：{len(duplicates)}")
        print(f"同知识点内 {PARTIAL_THRESHOLD:.2f}~{DUP_THRESHOLD:.2f} 的对：{len(partial)}")
        print(f"正文完全相同的对（含跨课）：{len(exact_pairs)}")
        print()

        print("=== A. 正文完全相同（跨课或同课重复，建议直接删一份）===")
        for keep, drop, _ in exact_pairs:
            kt = next((r[3] for r in docs if r[0] == keep), "?")
            dt = next((r[3] for r in docs if r[0] == drop), "?")
            kc = next((r[1] for r in docs if r[0] == keep), "?")
            dc = next((r[1] for r in docs if r[0] == drop), "?")
            print(f"  留 doc{keep:5d}（{course_names.get(kc, kc)[:14]:16s} {kt[:26]:28s} "
                  f"{chunk_counts.get(keep, 0):5d} 块）")
            print(f"  删 doc{drop:5d}（{course_names.get(dc, dc)[:14]:16s} {dt[:26]:28s} "
                  f"{chunk_counts.get(drop, 0):5d} 块）")
        print()
        print("=== B. 同知识点内高度重合（≥0.90，非完全相同）===")
        for keep, drop, sim in sorted(duplicates, key=lambda x: -x[2]):
            kt = next((r[3] for r in docs if r[0] == keep), "?")
            dt = next((r[3] for r in docs if r[0] == drop), "?")
            print(f"  {sim:.3f}  留 doc{keep:5d} {kt[:30]:32s} 删 doc{drop:5d} {dt[:30]}")
        print()
        print(f"=== C. 部分重合 {PARTIAL_THRESHOLD:.2f}~{DUP_THRESHOLD:.2f}（不动，仅报告）===")
        for keep, drop, sim in sorted(partial, key=lambda x: -x[2])[:20]:
            kt = next((r[3] for r in docs if r[0] == keep), "?")
            dt = next((r[3] for r in docs if r[0] == drop), "?")
            print(f"  {sim:.3f}  doc{keep:5d} {kt[:28]:30s} ↔ doc{drop:5d} {dt[:28]}")
        if len(partial) > 20:
            print(f"  … 另 {len(partial) - 20} 对")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行合并）")
            return 0

        to_delete = {drop for _keep, drop, _sim in exact_pairs}
        to_delete |= {drop for _keep, drop, _sim in duplicates}
        for doc_id in sorted(to_delete):
            session.exec(text("delete from mm_knowledge_chunk where document_id=:d").bindparams(d=doc_id))
            session.exec(text("delete from mm_knowledge_document where id=:d").bindparams(d=doc_id))
        session.commit()
        left = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        chars = session.exec(text("select coalesce(sum(length(raw_text)),0) from mm_knowledge_document")).one()[0]
        print(f"\n合并完成：删除 {len(to_delete)} 份资料")
        print(f"现存 {left} 份 / {chunks:,} 个分块 / {chars:,} 字符")
    return 0


def docs_len(rows: list[tuple], doc_id: int) -> str:
    for row in rows:
        if row[0] == doc_id:
            return row[4] or ""
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
