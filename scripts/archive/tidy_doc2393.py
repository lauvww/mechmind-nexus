#!/usr/bin/env python3
"""逐份整理：doc2393「第7章 齿轮传动」84 块（用户 2026-11-18 要求逐份读改）。

读完 84 块后的判定
----------------
无纯噪声块（#0-#83 全是名校考研真题详解 + 重点难点解析 + 期末考试真题，均含知识点）。
但有三类要整理：

1. **图相关表述**（约 25 处，库裡无图）：
   `如图7-1所示` / `在图上标出齿轮2和齿轮3的旋向` / `如图7-2所示` /
   `图7-3所示为…要求在图上标出` / `转向如图所示` / `图7-15` / `图7-?7` /
   `转动方向如图` / `画出…方向` / `标注出…方向`
   → 库裡没有图，这些表述指向不存在的对象。处理：
     - 删掉纯图注残留（`图7-15`、`图7-?7`、`图7-16 图7-17 图7-18`）
     - 把「在图上标出 X」改成「确定 X」，「如图所示」改成「如前述分析」
     - 「画出 X 的方向」保留（作图题本身是知识，答案是文字描述的方向）

2. **书名残留**（#28/#29）：`包城设计知识精要与不详解` / `包城设计知识精要与真题详解`
   → 删掉

3. **OCR 错字**（已实证变体）：
   雌面/贞面/此面/睦面/劣面/上雾面 → 齿面
   唉合/路合/吕合/吗合/吐合/嘴合/员合/畴合/咕合/困合 → 啮合
   轮肯/肯面/潜面 → 轮齿/齿面/齿面
   灾曲/灾曙/过纶/索曲/纶接 → 弯曲/弯曲/齿轮/弯曲/焊接
   雌轮/贞轮/浮轮/办齿/区办/此轮 → 齿轮/齿轮/齿轮/轮齿/齿轮/齿轮

用法：
    python scripts/tidy_doc2393.py            # 预览
    python scripts/tidy_doc2393.py --apply    # 写入并重建索引
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

DOC_ID = 2393

# ① 图注残留（纯图号，删）
FIG_TAG = re.compile(r"图\s*7\s*[-－–—]?\s*\d{1,2}\s*(\s*图\s*7\s*[-－–—]?\s*\d{1,2})*")

# ② 「在图上标出 X」→「确定 X」；「如图所示」→「如前述分析」
ON_FIGURE = re.compile(r"在图上标出")
AS_SHOWN = re.compile(r"如图所示|如图\s*7\s*[-－–—]?\s*\d{1,2}\s*所示|转向如图|方向如图|转动方向如图")
# 「画出 X 的方向」保留（作图题是知识）

# ③ 书名残留
BOOK_TRACE = re.compile(r"包城设计知识精要与(?:不详解|真题详解)")

# ④ OCR 错字映射（已实证）
TYPO = {
    "雌面": "齿面", "贞面": "齿面", "此面": "齿面", "睦面": "齿面",
    "劣面": "齿面", "上雾面": "软齿面", "雌轮": "齿轮", "贞轮": "齿轮",
    "浮轮": "齿轮", "此轮": "齿轮", "区办": "齿轮", "办齿": "轮齿",
    "轮肯": "轮齿", "肯面": "齿面", "潜面": "齿面", "轮贞": "轮齿",
    "唉合": "啮合", "路合": "啮合", "吕合": "啮合", "吗合": "啮合",
    "吐合": "啮合", "嘴合": "啮合", "员合": "啮合", "畴合": "啮合",
    "咕合": "啮合", "困合": "啮合", "外路合": "外啮合", "内员合": "内啮合",
    "内嘴合": "内啮合", "唉合传动": "啮合传动",
    "灾曲": "弯曲", "灾曙": "弯曲", "过纶": "齿轮", "索曲": "弯曲",
    "纶接": "焊接", "弯臼": "弯曲",
}


def clean(body: str) -> tuple[str, int]:
    if not body:
        return body, 0
    original = body
    body = FIG_TAG.sub("", body)
    body = BOOK_TRACE.sub("", body)
    body = ON_FIGURE.sub("确定", body)
    body = AS_SHOWN.sub("如前述分析", body)
    for wrong, right in TYPO.items():
        body = body.replace(wrong, right)
    body = re.sub(r"[ \t]{3,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body, (len(original) - len(body) if body != original else 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        row = session.exec(
            text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                i=DOC_ID)).one_or_none()
        if not row:
            print(f"doc{DOC_ID} 不存在")
            return 1
        body = row[0]
        new, removed = clean(body)

        print(f"doc{DOC_ID}「第7章 齿轮传动」：{len(body):,} → {len(new):,} 字符"
              f"（清除 {removed:,}）")
        # 抽验
        for label, old, newv in [
            ("图注残留", "图7-15", FIG_TAG.search(body).group(0) if FIG_TAG.search(body) else ""),
            ("书名残留", "包城设计知识精要与真题详解", BOOK_TRACE.search(body).group(0) if BOOK_TRACE.search(body) else ""),
        ]:
            if newv:
                print(f"  {label}：{newv!r} → 已删")
        print(f"  错字替换：{sum(body.count(w) for w in TYPO)} 处")
        print(f"\n前 200 字（整理后）：\n{new[:200]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        session.exec(
            text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                r=new, i=DOC_ID))
        session.commit()
        course = session.exec(
            text("select course_uuid from mm_knowledge_document where id=:i").bindparams(
                i=DOC_ID)).one()[0]
        print(f"\n重建索引 {indexing.index_course(session, course)}")
        print(f"当前 {session.exec(text('select count(*) from mm_knowledge_chunk')).one()[0]:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
