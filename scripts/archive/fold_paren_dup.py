#!/usr/bin/env python3
"""折叠连续重复的中文括号（OCR 把带括号的短语重复输出）。

形态：
  钉孔接触面被压坏、（（（…（板沿钉孔被拉断）））…）、板边被撕裂
    → 钉孔接触面被压坏、板沿钉孔被拉断、板边被撕裂
  称为真实接触面积）触面积）触面积）触面积）…
    → 称为真实接触面积
  （J_e = -3）（（（…（各速比求得后）））…
    → （J_e = -3）各速比求得后

判据：连续 ≥4 个全角左括号或右括号，与相邻的错位重复一起折叠。
先折叠「右括号 + 短语尾部」的错位重复，再折叠连续括号。
"""
import re
import sys

sys.path.insert(0, 'server')
from sqlmodel import Session  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app.db import engine  # noqa: E402

CJK = r'[\u4e00-\u9fff]'
# 连续 >=4 个全角括号
PAREN_RUN = re.compile(r'（{3,}|）{3,}')
# 右括号错位重复：'面积）触面积）触面积）触面积）'（单元是 '触面积）'）
#   从第一个完整单元开始匹配，只折叠后续重复，不动后续正文
TAIL_DUP = re.compile(r'((?:' + CJK + r'{1,4}）){2})(?:(?:' + CJK + r'{1,4}）))+')
# 左括号错位重复：'（（（（CBED））））'
PAREN_PAIR = re.compile(r'（{2,}([^（）]{1,12})）{2,}')
# 左括号重复且后面内容没有配对右括号：'（（（（（（牛头刨床…'
PAREN_HEAD = re.compile(r'（{2,}([^（）]{1,20})')
# 短词相邻重复（2-3 字，>=4 次）：'现象现象现象现象'、'触面积）触面积）触面积）'
SHORT_DUP = re.compile(r'(' + CJK + r'{2,3}?)(?:\1){3,}')


def fix(body):
    # 1) 括号配对折叠（必须先做）：'（（（CBED）））' → '（CBED）'
    #    连续 N 个左括号 + 内容 + 连续 N 个右括号 → 单括号
    body, n1 = PAREN_PAIR.subn(lambda m: '（' + m.group(1) + '）', body)
    # 2) 右括号错位重复：'面积）触面积）触面积）…' → '面积'
    def tail_sub(m):
        return m.group(1)
    body, n2 = TAIL_DUP.subn(tail_sub, body)
    # 3) 连续括号折叠成一个
    body, n3 = PAREN_RUN.subn(lambda m: m.group(0)[0], body)
    # 4) 左括号重复但内容无配对右括号：'（（（（（（称为真实接触面积' → '（称为真实接触面积'
    body, n4 = PAREN_HEAD.subn(lambda m: '（' + m.group(1), body)
    # 5) 短词相邻重复 >=4 次：'现象现象现象现象' → '现象'
    body, n5 = SHORT_DUP.subn(lambda m: m.group(1), body)
    return body, n1 + n2 + n3 + n4 + n5


def main(apply=False):
    with Session(engine) as s:
        rows = s.exec(text('select id, raw_text from mm_knowledge_document')).all()
        total = 0
        docs = set()
        samples = []
        for did, body in rows:
            if not body:
                continue
            new, n = fix(body)
            if n:
                total += n
                docs.add(did)
                if len(samples) < 10:
                    i = next((k for k in range(min(len(body), len(new))) if body[k] != new[k]), 0)
                    samples.append((did, body[max(0, i - 25):i + 55], new[max(0, i - 25):i + 40]))
                if apply:
                    s.exec(
                        text('update mm_knowledge_document set raw_text=:t where id=:i')
                        .bindparams(t=new, i=did)
                    )
        if apply:
            s.commit()
        print(f'括号重复折叠：{total} 处，涉及 {len(docs)} 份' + ('（已写入）' if apply else '（预览）'))
        for d, a, b in samples:
            print(f'  doc{d}: {a}  →  {b}')


if __name__ == '__main__':
    main('--apply' in sys.argv)
