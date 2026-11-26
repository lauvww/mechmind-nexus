#!/usr/bin/env python3
"""逐份整理：doc2598「滚动轴承 9」247 块（用户 2026-11-18 要求逐份读改）。

读完的判定
--------
#0-#28 全是「机械设计综合题」考研真题计算题（手动提升机构、卷扬机、运输链、
蜗杆-锥齿轮传动、联轴器螺栓强度校核、轴承寿命计算、传动方案比较），
**无纯噪声块**，但有两类要整理：

1. **图相关表述极多**（库裡无图）：
   `在图上用箭头表示` / `在图中标出` / `在图上用细和斜线表示` /
   `蜗轮及小锥齿轮各作用力方向如图` / `题13.5图` / `如图(a)` / `见图` /
   `各分力方向如图` / `画出这三个分力的方向` / `表示在齿轮上` /
   `例13.1答图` / `例13.2图` / `13.7答图`
   → 库裡没有图，这些指向不存在的对象。
     处理：删掉纯图号残留（`例13.1答图`/`题13.5图`/`13.7答图`），
     把「在图上标出/在图中标出」改成「确定」，
     「方向如图」改成「方向如前述分析」。
     **保留**「画出 X 的方向」——作图题本身是知识，答案是文字描述的方向。

2. **OCR 错字**（已实证）：
   路合→啮合、喷合→啮合、唉合→啮合、吐合→啮合、合点→啮合点、
   此面→齿面、蜗样→蜗杆、卷简→卷筒、卷扬→卷扬、
   摩所→摩擦、可绯→可靠、联灿→联轴、轮民→轮毂、轮圾→轮毂、
   着时针→逆时针、邀时针→逆时针、忧动→振动、惠物→重物、
   睹轮→蜗轮、蜗村→蜗杆、如轮→蜗轮、蝇杆→蜗杆、蜗办→蜗轮、
   套简→套筒、节阁→节圆、效中→效率、输出转年→输出转矩、
   滚简→滚筒、起吊→起吊、能重吉失→能量损失、受扭段长→受扭段长

用法：
    python scripts/tidy_doc2598.py            # 预览
    python scripts/tidy_doc2598.py --apply    # 写入并重建索引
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

DOC_ID = 2598

# ① 纯图号残留（删）：例13.1答图 / 题13.5图 / 13.7答图 / 图13.10
FIG_TAG = re.compile(
    r"(?:例|题)\s*13[.]\d{1,2}\s*(?:答)?图|图\s*13\s*[-－–—]?\s*\d{1,2}")

# ② 「在图上/在图中 标出/画出/表示」→「确定」
ON_FIGURE = re.compile(r"在(?:图上|图中|图上|该图)(?:用箭头)?(?:标出|表示|画出|注明)")

# ③ 「方向如图」「如图」「见图」→「如前述分析」
AS_SHOWN = re.compile(r"方向如图|如图示|如图\b|见图\b|如右图")

# ④ OCR 错字映射（已实证）
TYPO = {
    "路合": "啮合", "喷合": "啮合", "唉合": "啮合", "吐合": "啮合",
    "合点": "啮合点", "路合效率": "啮合效率", "隘合": "啮合", "哇合": "啮合",
    "此面": "齿面", "蜗样": "蜗杆", "卷简": "卷筒", "滚简": "滚筒",
    "摩所": "摩擦", "可绯": "可靠", "联灿": "联轴", "轮民": "轮毂",
    "轮圾": "轮毂", "着时针": "逆时针", "邀时针": "逆时针",
    "忧动": "振动", "惠物": "重物", "睹轮": "蜗轮", "蜗村": "蜗杆",
    "如轮": "蜗轮", "蝇杆": "蜗杆", "蜗办": "蜗轮", "套简": "套筒",
    "节阁": "节圆", "效中": "效率", "输出转年": "输出转矩",
    "能重吉失": "能量损失", "吉失": "损失", "受扭段长": "受扭段长",
    "轴向尺": "轴向尺寸", "葫合": "啮合", "蜗杆副": "蜗杆副",
    "当忆": "当量", "巴盖": "超过", "载符": "载荷",
    "负承": "轴承", "液动轴": "滚动轴", "和承": "轴承",
    "查齿奖": "直齿", "曲柱": "圆柱", "较柱": "圆柱",
    "电视相": "电机相", "中间办": "中间轴", "派圭": "派生",
}


def clean(body: str) -> tuple[str, int]:
    if not body:
        return body, 0
    original = body
    body = FIG_TAG.sub("", body)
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
        print(f"doc{DOC_ID}：{len(body):,} → {len(new):,} 字符（清除 {removed:,}）")
        print(f"  图号残留：{len(FIG_TAG.findall(body))} 处")
        print(f"  「在图上标出」类：{len(ON_FIGURE.findall(body))} 处")
        print(f"  「方向如图」类：{len(AS_SHOWN.findall(body))} 处")
        print(f"  错字替换：{sum(body.count(w) for w in TYPO)} 处")
        print(f"\n整理后前 180 字：\n{new[:180]}")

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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
