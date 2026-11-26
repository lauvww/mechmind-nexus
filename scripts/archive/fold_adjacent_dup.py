#!/usr/bin/env python3
"""折叠「短语严格相邻重复」的 OCR/导入噪声。

形态：一个小节标题或短语被原样重复输出多次。
  1. 渐开线的形成及其特性渐开线的形成及其特性见表 5-1
    → 1. 渐开线的形成及其特性见表 5-1
  3. 直齿圆锥齿轮传动直齿圆锥齿轮传动主要知识点见表 5-9
    → 3. 直齿圆锥齿轮传动主要知识点见表 5-9
  滚子和套筒的冲击疲劳强度冲击疲劳强度×8
    → 滚子和套筒的冲击疲劳强度

判据：4-12 个汉字的短语完整相邻重复 ≥2 次，折叠成一次。
不处理 3 字以下的单元——「研究研究」「干干净净」这类叠词是合法汉语。
标点、数字、公式、下划线一律不碰。
"""
import re
import sys

sys.path.insert(0, 'server')
from sqlmodel import Session  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app.db import engine  # noqa: E402

DUP = re.compile(r'([\u4e00-\u9fff]{4,12}?)\1+')


def main(apply=False):
    with Session(engine) as s:
        rows = s.exec(text('select id, raw_text from mm_knowledge_document')).all()
        total = 0
        docs = set()
        samples = []
        for did, body in rows:
            if not body:
                continue
            new, n = DUP.subn(lambda m: m.group(1), body)
            if n:
                total += n
                docs.add(did)
                if len(samples) < 15:
                    i = body.index(DUP.search(body).group(0))
                    samples.append((did, body[i:i + 60], new[i:i + 40]))
                if apply:
                    s.exec(
                        text('update mm_knowledge_document set raw_text=:t where id=:i')
                        .bindparams(t=new, i=did)
                    )
        if apply:
            s.commit()
        print(f'相邻重复折叠：{total} 处，涉及 {len(docs)} 份' + ('（已写入）' if apply else '（预览）'))
        for d, a, b in samples:
            print(f'  doc{d}: {a}  →  {b}')


if __name__ == '__main__':
    main('--apply' in sys.argv)
