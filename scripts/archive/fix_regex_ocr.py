#!/usr/bin/env python3
"""正则类 OCR 纠正：处理长度不定的重复噪声串。"""
import re
import sys

sys.path.insert(0, 'server')
from sqlmodel import Session  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app.db import engine  # noqa: E402

# (编译后的正则, 替换内容, 说明)
RULES = [
    # 「非（不能）×N 正常工作」——OCR 把「非」重复识别了 N 次
    (re.compile(r'非(?:（不能）)+正常工作'), '非正常工作'),
    (re.compile(r'非(?:（不能）)+正常工作条件'), '非正常工作条件'),
    (re.compile(r'(?:（不能）)+正常工作'), '正常工作'),
    (re.compile(r'(?:（见图）){2,}'), '（见图）'),
    (re.compile(r'(?:见表){2,}'), '见表'),
    (re.compile(r'(?:此处为扫描噪声){2,}'), '（此处为扫描噪声）'),
    # 「见图」被 OCR 成「图如」
    (re.compile(r'图如(\d)所示'), r'如图\1所示'),
    # 连续的顿号/逗号混用规范化
    (re.compile(r'，{2,}'), '，'),
    (re.compile(r'。{2,}'), '。'),
]


def main(apply=False):
    with Session(engine) as s:
        rows = s.exec(text('select id, raw_text from mm_knowledge_document')).all()
        total = 0
        docs = set()
        for did, body in rows:
            if not body:
                continue
            new = body
            for pat, rep, *_ in RULES:
                new, n = pat.subn(rep, new)
                if n:
                    total += n
                    docs.add(did)
            if new != body:
                if apply:
                    s.exec(
                        text('update mm_knowledge_document set raw_text=:t where id=:i')
                        .bindparams(t=new, i=did)
                    )
        if apply:
            s.commit()
        print(f'正则纠正：{total} 处，涉及 {len(docs)} 份' + ('（已写入）' if apply else '（预览）'))


if __name__ == '__main__':
    main('--apply' in sys.argv)
