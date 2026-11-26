#!/usr/bin/env python3
"""按知识结构切分跨章资料：每段挂到它真正的章节知识点上，标题改成知识点名。

为什么必须切
-----------
此前跨章资料整份挂在某一个章节点下（甚至 ROOT），后果是：
- `c1 绪论` 挂进 982 块的《机械设计典型题解析与实战模拟》（那本书横跨 18 章）；
- `scope_kp_ids` 想按节级精准检索时无范围可用，只能整章 1,682 块地捞。

切分后每段是一个独立的"知识点资料"，标题就是知识点名，检索范围精准。

真边界的识别（关键）
----------------
语料是 OCR/转换后的**整段连排文本**（无 Markdown 标题、无换行），
章节边界只靠正文里的「第N章 + 章名」文字。必须区分两类：

    真边界：「第六章 齿轮传动 6.1 内容提要 齿轮传动是一种…」
    正文引用：「…的分析及设计计算,将在第十三章中研究」

判据三条同时满足：
1. `第N章` 后紧跟 2–14 个连续汉字；
2. 章名**以标准章名后缀结尾**（传动/机构/分析/设计/概论/强度/摩擦/轴承/
   连接/平衡/轮系/概述/弹簧/轴/箱体/减速器/效率/自锁/磨损/润滑/方案）；
3. 章名不以引用词开头（中/里/研究/将在/归入/详见…）。

第 3 条单独不够——「第 13 章中研究」的"中研究"不含标准后缀，已被第 2 条拦下。

用法：
    python scripts/split_by_chapter.py            # 预览
    python scripts/split_by_chapter.py --apply    # 执行切分
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

THEORY = "course_11cfafe186254f9c9555"
DESIGN = "course_547da46266ec4d0d94ea"

CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
      "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15, "十六": 16, "十七": 17, "十八": 18}

# 标准章名后缀（濮良贵/孙恒的章名都以这些结尾）
CHAPTER_SUFFIX = (
    "传动", "机构", "分析", "设计", "概论", "强度", "摩擦", "轴承", "连接", "联接",
    "平衡", "轮系", "概述", "弹簧", "效率", "自锁", "磨损", "润滑", "方案",
    "箱体", "减速器", "变速器", "轴", "离合器", "机器人",
)

BOUND = re.compile(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*章\s*[，,、\u201d\"]?\s*([\u4e00-\u9fa5]{1,14})")
# 二级边界：`6.1 内容提要` / `7.1 内容提要`（doc417 这类按考点组织、不用「第N章」的资料）
SUBBOUND = re.compile(r"(?<![0-9.])([0-9]{1,2})\s*[.、]\s*([0-9]{1,2})\s*(?:内容提要|内容简介|本章主要内容)")


def to_num(raw: str) -> int | None:
    if raw in CN:
        return CN[raw]
    return int(raw) if raw.isdigit() else None


def normalize_name(name: str) -> str:
    """章名归一化：去空格、修已知 OCR 变体。

    doc416 实测：「联轴器和高合器」（离合器→高合器）、「弹 葡」（弹簧→弹葡）。
    不修这些，第 14/16 章的边界会漏抓，导致整段错挂到相邻章。
    """
    name = re.sub(r"\s+", "", name)
    fixes = {"高合器": "离合器", "弹葡": "弹簧", "弹敬": "弹簧", "啮合": "啮合",
             "摩所": "摩擦", "轴载连接": "轴毂连接", "辅载连接": "轴毂连接",
             "沧输": "齿轮", "蝎杆": "蜗杆", "钾接": "铆接", "间歌": "间歇",
             "平衔": "平衡", "上轮系": "轮系", "机本": "机械"}
    for wrong, right in fixes.items():
        name = name.replace(wrong, right)
    return name


def is_real_boundary(name: str) -> bool:
    """章名是否是标准章名（而非正文引用）。"""
    name = normalize_name(name)
    if not name:
        return False
    # 单字章名（轴、弹簧）直接认
    if name in CHAPTER_SUFFIX:
        return True
    # 必须以标准后缀结尾；兼容「齿轮传动一一考试」这类目录项
    if any(name.endswith(s) for s in CHAPTER_SUFFIX):
        return True
    base = name.split("一一")[0]
    return any(base.endswith(s) for s in CHAPTER_SUFFIX)


def find_boundaries(body: str) -> list[tuple[int, int, str]]:
    """返回 [(起始位置, 章号, 章名)]，按位置升序，连续同章已合并。

    一级边界是「第N章 + 章名」；不足时补二级边界「N.M 内容提要」——
    doc417《机械设计典型题解析与实战模拟》就是按考点组织的，通篇只有
    一个「第一章」和一个「第六章」，真正的结构是 6.1/7.1/…/13.1 内容提要。
    """
    hits = []
    for m in BOUND.finditer(body):
        n = to_num(m.group(1))
        if n is None:
            continue
        name = m.group(2)
        if not is_real_boundary(name):
            continue
        hits.append((m.start(), n, name))
    # 二级边界：按 N.M 内容提要 的 N 当章号
    for m in SUBBOUND.finditer(body):
        n = int(m.group(1))
        hits.append((m.start(), n, ""))
    # 只合并"连续同章"（同一章内多次出现章名只留第一个），
    # 不全局去重——否则 doc528「第一章…第二章…第一章」的第二次第一章
    # 会被当成重复项丢掉，后面全部内容错挂到第二章。
    # 混合一二级边界后按位置排序；相邻同章合并（一级「第六章」与二级
    # 「6.1」位置几乎重合，必须合并，否则同一章被切成两段）。
    hits.sort(key=lambda x: x[0])
    dedup = []
    for pos, n, name in hits:
        if dedup and dedup[-1][1] == n:
            # 同章：保留先出现的那个（一级优先，章名更准）
            continue
        dedup.append((pos, n, name))
    return dedup


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        rows = session.exec(
            text("select id, course_uuid, title, raw_text from mm_knowledge_document")).all()

        # 目标课程的章号 → (kp_id, 章名)
        chapters: dict[str, dict[int, tuple[int, str]]] = {}
        for course in (THEORY, DESIGN):
            table = {}
            for kp_id, code, title in session.exec(
                text("select id, code, title from mm_knowledge_point "
                     "where course_uuid=:c and parent_code='ROOT'").bindparams(c=course)).all():
                m = re.match(r"^[cy](\d+)$", code or "")
                if m:
                    table[int(m.group(1))] = (kp_id, title)
            chapters[course] = table

        plan = []
        for doc_id, course, title, body in rows:
            body = body or ""
            if course not in chapters:
                continue
            bounds = find_boundaries(body)
            if len(bounds) < 2:
                continue
            # 只保留章号在该课程目录里的边界
            valid = [(pos, n, name) for pos, n, name in bounds if n in chapters[course]]
            if len(valid) < 2:
                continue
            # 切段
            segments = []
            for idx, (pos, n, name) in enumerate(valid):
                end = valid[idx + 1][0] if idx + 1 < len(valid) else len(body)
                text_piece = body[pos:end]
                if len(text_piece.strip()) < 200:
                    continue
                segments.append((n, normalize_name(name) if name else "", text_piece))
            if len(segments) < 2:
                continue
            longest = max(len(t) for _n, _m, t in segments)
            plan.append({"doc_id": doc_id, "course": course, "title": str(title),
                         "segments": segments, "longest": longest})

        print(f"可切分资料 {len(plan)} 份")
        total_seg = sum(len(p["segments"]) for p in plan)
        print(f"将切成 {total_seg} 个知识点资料")
        coarse = [p for p in plan if p["longest"] > 30000]
        print(f"其中 {len(coarse)} 份有超长段（>3万字，说明还有边界没抓到）："
              + ", ".join(f"doc{p['doc_id']}({p['longest']:,})" for p in coarse))
        print()
        print(f"{'doc':>6} {'段数':>4} {'字符':>9}  标题 → 切分结果")
        print("-" * 118)
        for p in plan[:30]:
            seg_desc = " | ".join(f"{n}章({len(t):,}字)" for n, _nm, t in p["segments"][:8])
            if len(p["segments"]) > 8:
                seg_desc += " …"
            print(f"{p['doc_id']:>6} {len(p['segments']):>4} {sum(len(t) for _n,_m,t in p['segments']):>9,}  "
                  f"{p['title'][:22]:24s} → {seg_desc}")
        if len(plan) > 30:
            print(f"… 另 {len(plan) - 30} 份")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        created = deleted = 0
        for p in plan:
            for n, name, piece in p["segments"]:
                kp_id, kp_title = chapters[p["course"]][n]
                # 标题 = 知识点名（用户要求：不出现书名）
                new_title = kp_title
                session.exec(
                    text(
                        "insert into mm_knowledge_document "
                        "(course_uuid, kp_id, title, filename, license, source_type, "
                        " raw_text, chunk_count, indexed_at, created_at) "
                        "values (:c, :k, :t, '', '', '', :r, 0, datetime('now'), "
                        "datetime('now'))"
                    ).bindparams(c=p["course"], k=kp_id, t=new_title, r=piece))
                session.commit()
                new_id = session.exec(text("select last_insert_rowid()")).one()[0]
                indexing.index_document(session, session.get(
                    __import__("app.models.knowledge", fromlist=["KnowledgeDocument"]).KnowledgeDocument,
                    new_id))
                created += 1
            # 删原资料（先删分块）
            session.exec(
                text("delete from mm_knowledge_chunk where document_id=:i").bindparams(i=p["doc_id"]))
            session.exec(
                text("delete from mm_knowledge_document where id=:i").bindparams(i=p["doc_id"]))
            session.commit()
            deleted += 1
            print(f"  doc{p['doc_id']:5d} 「{p['title'][:22]}」→ {len(p['segments'])} 段")

        # 重建索引
        for course in (THEORY, DESIGN):
            print(f"重建索引 {course[:14]}：{indexing.index_course(session, course)}")

        total = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"\n完成：新建 {created} 段、删除 {deleted} 份原资料")
        print(f"当前 {total} 份资料 / {chunks:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
