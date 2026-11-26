#!/usr/bin/env python3
"""折叠 OCR 把短串重复识别多次产生的噪声。

乱码形态：原文末尾的几个字被当成滑动窗口重复输出。
  许用安全系数 + '全系数'×40        →  许用安全系数
  优质碳素结构钢 + '构钢'×11        →  优质碳素结构钢
  '平'×60 + 平衡质径积              →  平衡质径积
  增黏 + '剂'×12 + 等               →  增黏剂等
  离心拉力 + '力'×8 + 增大至        →  离心拉力增大至
  在传递 + '递'×5 + 功率            →  在传递功率
  需要切制 + '螺'×5 + 螺纹的轴段    →  需要切制螺纹的轴段

判据（三条，满足任一即把重复整段删掉）：
  1. 重复串之后紧跟的内容以该单元开头   → 删（后面的内容会补上这个单元）
  2. 重复串之前的正文尾部与该单元尾部有重叠（≥1 字） → 删（正文已含这些字）
  3. 都不满足                            → 保留一个单元

只处理纯汉字单元（长度 1-4、重复 ≥4 次）。标点、数字、下划线
（填空线、表格线、Markdown 分隔线）一律不碰。
"""
import re
import sys

sys.path.insert(0, 'server')
from sqlmodel import Session  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app.db import engine  # noqa: E402

CJK = r'[\u4e00-\u9fff]'
RUN = re.compile(r'(' + CJK + r'{1,4}?)\1{3,}')


def fold_repeats(body):
    out = []
    pos = 0
    n = 0
    for m in RUN.finditer(body):
        unit = m.group(1)
        x = body[pos:m.start()]          # 重复串之前的正文
        r = body[m.end():]               # 重复串之后的内容
        # 形态 A：重复串之后紧跟的内容以该单元（或其首字）开头 → 删
        #   '最最…最' + '最小应力' → '最小应力'；'平平…平' + '平衡质径积' → '平衡质径积'
        if r.startswith(unit) or (len(unit) >= 2 and r.startswith(unit[0])):
            keep = ''
        else:
            ov = 0
            for k in range(min(len(unit), len(x)), 0, -1):
                if x.endswith(unit[-k:]):
                    ov = k
                    break
            keep = '' if ov else unit    # 规则 2 / 规则 3
        out.append(x)
        out.append(keep)
        pos = m.end()
        n += 1
    out.append(body[pos:])
    return ''.join(out), n


def main(apply=False):
    with Session(engine) as s:
        rows = s.exec(text('select id, raw_text from mm_knowledge_document')).all()
        total = 0
        docs = set()
        for did, body in rows:
            if not body:
                continue
            new, n = fold_repeats(body)
            if n:
                total += n
                docs.add(did)
                if apply:
                    s.exec(
                        text('update mm_knowledge_document set raw_text=:t where id=:i')
                        .bindparams(t=new, i=did)
                    )
        if apply:
            s.commit()
        print(f'重复串折叠：{total} 处，涉及 {len(docs)} 份' + ('（已写入）' if apply else '（预览）'))


if __name__ == '__main__':
    main('--apply' in sys.argv)
