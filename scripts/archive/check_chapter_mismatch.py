#!/usr/bin/env python3
"""检测标题与正文的章号错位（split_by_chapter.py 引入的缺陷）。

问题
----
切分脚本按正文里的「第N章」把段落映射到课程的第 N 章知识点。但不同教材的
章号体系不同——濮良贵《机械设计》第 10 章是齿轮传动，杨可桢《机械设计基础》
第 10 章是联轴器。于是出现：

    doc2591 标题「键、花键、无键连接和销连接」 正文却是「第六章 齿轮传动」
    doc2687 标题「滑动轴承 12」               正文却是「第十二章 弹簧」
    doc2682 标题「机械零件的强度 15」          正文却是「第三章 摩擦、磨损及润滑概述」

判据：正文前 60 字里的章号/章名，与标题所属知识点的章号/章名是否一致。
只读，输出错位清单供修正。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
      "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15, "十六": 16, "十七": 17, "十八": 18}

HEAD = re.compile(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*章\s*[，,、\u201d\"]?\s*([\u4e00-\u9fa5]{1,14})")


def to_num(raw: str) -> int | None:
    return CN.get(raw) or (int(raw) if raw.isdigit() else None)


def main() -> int:
    with Session(engine) as session:
        # 知识点：章号 + 章名
        kps: dict[int, tuple[int, str]] = {}
        for kp_id, code, title in session.exec(
            text("select id, code, title from mm_knowledge_point where parent_code='ROOT'")).all():
            m = re.match(r"^[cy](\d+)$", code or "")
            if m:
                kps[kp_id] = (int(m.group(1)), str(title))

        rows = session.exec(
            text("select id, kp_id, title, raw_text from mm_knowledge_document")).all()

        mismatches = []
        for doc_id, kp_id, title, body in rows:
            if kp_id not in kps:
                continue
            kp_num, kp_name = kps[kp_id]
            head = (body or "")[:80]
            m = HEAD.search(head)
            if not m:
                continue
            body_num = to_num(m.group(1))
            body_name = m.group(2)
            if body_num is None:
                continue
            # 章号不同不一定是错位——教材自有编号体系（复习全书第1章 = 孙恒第2章），
            # 按章名绑是对的。真正的错位是**章名也对不上**。
            def norm(x: str) -> str:
                return re.sub(r"[\\s，,、的\\u201d\"]+", "", x)
            if norm(body_name) not in norm(kp_name) and norm(kp_name) not in norm(body_name):
                mismatches.append((doc_id, str(title), kp_num, kp_name,
                                   body_num, body_name, head[:60]))

        print(f"章号错位的资料：{len(mismatches)} 份")
        print(f"{'资料':>6} {'标题':<26} {'绑到':<14} {'正文实际':<16} 正文开头")
        print("-" * 118)
        for doc_id, title, kn, knm, bn, bnm, head in sorted(mismatches, key=lambda x: x[0]):
            print(f"{doc_id:>6} {title[:24]:<26} {kn}:{knm[:8]:<10} {bn}:{bnm[:10]:<12} {head[:34]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
