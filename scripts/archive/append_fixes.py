#!/usr/bin/env python3
"""从 JSON 文件安全追加 OCR 纠正条目到 apply_ocr_fixes.py。
用法：python scripts/append_fixes.py /tmp/opencode/fixes_batch.json
JSON 格式：{"原文": "改正", ...}
"""
import ast
import json
import sys

TARGET = 'scripts/apply_ocr_fixes.py'
ANCHOR = '    # —— 页眉/水印 ——'


def main(path):
    with open(path, encoding='utf-8') as f:
        pairs = json.load(f)
    src = open(TARGET, encoding='utf-8').read()
    tree = ast.parse(src)

    # 找 FIXES 字典并取出现有 key
    existing = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == 'FIXES' for t in node.targets
        ):
            if isinstance(node.value, ast.Dict):
                for k in node.value.keys:
                    if isinstance(k, ast.Constant):
                        existing.add(k.value)

    new_items = []
    skipped = 0
    for k, v in pairs.items():
        if not isinstance(k, str) or not isinstance(v, str) or not k or not v:
            print(f'跳过非法条目：{k!r} -> {v!r}')
            continue
        if len(k) < 2:
            print(f'跳过单字 key：{k!r}')
            skipped += 1
            continue
        if k == v:
            print(f'跳过恒等条目：{k!r}')
            skipped += 1
            continue
        if k in v and len(v) - len(k) <= 2:
            print(f'跳过疑似自激条目：{k!r} -> {v!r}')
            skipped += 1
            continue
        if k in existing:
            continue
        new_items.append((k, v))

    if not new_items:
        print('没有新条目')
        return

    # 用 ast.literal_eval 安全生成字典字面量片段
    lines = []
    lines.append('    # —— 批量追加（append_fixes.py）——')
    for k, v in new_items:
        lines.append(f'    {k!r}: {v!r},')

    block = '\n'.join(lines)
    idx = src.index(ANCHOR)
    src = src[:idx] + block + '\n' + src[idx:]
    open(TARGET, 'w', encoding='utf-8').write(src)
    print(f'新增 {len(new_items)} 条，跳过 {skipped} 条')


if __name__ == '__main__':
    main(sys.argv[1])
