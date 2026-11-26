"""收尾清理：折叠器门槛以下的少量残留重复。

形态（重复次数 2-5 次，低于主折叠器的 {3,} 门槛）：
  剖分式滑动轴承动轴承动轴承动轴承动轴承动轴承  → 剖分式滑动轴承
  （（板沿钉孔被拉断））                          → （板沿钉孔被拉断）
  单齿单齿单齿单齿单齿单齿啮合区                  → 单齿啮合区
  阻（F）最小                                      → 阻力最小
"""
import re
import sys

sys.path.insert(0, 'server')
from sqlmodel import Session  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app.db import engine  # noqa: E402

CJK = r'[\u4e00-\u9fff]'
RULES = [
    # 双括号包裹（左右各 2 个）
    (re.compile(r'（{2}([^（）]{1,20})）{2}'), r'（\1）'),
    # 2-5 次短串重复（2-4 字）
    (re.compile(r'(' + CJK + r'{2,4}?)(?:\1){1,4}(?!' + CJK + r')'), r'\1'),
    # 已知错插碎片
    (re.compile(r'阻（F）'), '阻力'),
    (re.compile(r'一个空白X'), '一个空白区'),
]


def fix(body):
    n = 0
    for pat, rep in RULES:
        body, k = pat.subn(rep, body)
        n += k
    return body, n


def main(apply=False):
    with Session(engine) as s:
        rows = s.exec(text('select id, raw_text from mm_knowledge_document')).all()
        total = 0
        docs = set()
        samples = []
        for did, b in rows:
            if not isinstance(b, str) or not b:
                continue
            new, k = fix(b)
            if k:
                total += k
                docs.add(did)
                if len(samples) < 10:
                    i = next((j for j in range(min(len(b), len(new))) if b[j] != new[j]), 0)
                    samples.append((did, b[max(0, i - 30):i + 45], new[max(0, i - 30):i + 38]))
                if apply:
                    s.exec(text('update mm_knowledge_document set raw_text=:t where id=:d')
                           .bindparams(t=new, d=did))
        if apply:
            s.commit()
        print(f'收尾清理：{total} 处，涉及 {len(docs)} 份' + ('（已写入）' if apply else '（预览）'))
        for d, a, c in samples:
            print(f'  doc{d}: {a}  →  {c}')


if __name__ == '__main__':
    main('--apply' in sys.argv)
