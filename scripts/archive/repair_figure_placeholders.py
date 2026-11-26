#!/usr/bin/env python3
"""一次性数据修复：把历史上被 OCR 替换表打碎的「（见图）」占位符还原。

背景
----
2026-11-18 的 apply_ocr_fixes.py 里有单字 key（`机`、`4` 等）和短 key（`CE`），
把全库的正常文本替换成了「（见图）」：`45 钢` → `（见图）5 钢`、`1974` → `197（见图）`、
`SURFACES` → `SURFA（见图）S`。2026-11-26 统计：36,529 处 / 832 份资料。

修复方法
--------
按上下文逐处推断原字符：
- 英文单词内部 → 用 hunspell 词典在 C / CE 里选；
- 中文语境 → 先判量词（4 级/4 种）、再判“机”（电机/原动机/破碎机/机理…）；
- 数字与公式语境 → 4；
- 其余默认 4（全库 4 的缺失量远超其它字符）。
本脚本已在 2026-11-26 执行（`--apply`），之后重建了分块与向量索引；
库内已无「（见图）」，重跑是空操作。保留在 archive 是为了留下判据与可追溯性。

用法：
    python scripts/archive/repair_figure_placeholders.py          # 预览
    python scripts/archive/repair_figure_placeholders.py --apply  # 写库（谨慎）
"""
import sqlite3, re, collections, random, sys, json

PH = '（见图）'
DB = 'server/data/mechmind.db'

# 常见含“机”的技术词：用于在中文语境里判断占位符原本是不是“机”
# 含“机”的技术词（整词命中时替换成“机”）
JI_WORDS = set("""
电机 电动机 发电机 伺服电机 步进电机 直流电机 交流电机 异步电机 同步电机 防爆电机
飞机 飞行 随机 停机 原动机 主 机 整机 单机 联机 开机 关机 机构 机械 机架 机床 机器
机制 机理 机体 机电 机动 机加工 机器人 机械臂 机件 机座 机壳 机盖 机身 机箱 机车
内燃机 柴油机 汽油机 压缩机 破碎机 挖掘机 起重机 装载机 推土机 搅拌机 鼓风机 通风机
抽水机 发动机 工作机 执行机 传动机 减速机 增压机 制冷机 洗衣机 打印机 扫描机 摄像机
空压机 压缩机 输送机 给料机 分离机 离心机 抛光机 磨床 铣床 钻床 车床 刨床 锯床
轰炸机 滚齿机 插齿机 磨齿机 剃齿机 珩齿机 剪板机 折弯机 注塑机 挤出机 焊机 切割机
""".split())

# 常见“XX机”前缀：占位符在词尾且前两字命中时判为“机”
JI_PREFIXES = set("""
电动 发电 伺服 步进 直流 交流 异步 同步 防爆 内燃 柴油 汽油 压缩 破碎 挖掘 起重 装载
推土 搅拌 鼓风 通风 抽水 发动 工作 执行 传动 减速 增压 制冷 洗衣 打印 扫描 摄像 空压
输送 给料 分离 离心 抛光 磨 铣 钻 车 刨 锯 包 装 封 焊 切 剪 折 弯 冲 压 挤 注 塑
轰炸 滚齿 插齿 磨齿 剃齿 珩齿 剪板 折弯 注塑 挤出
""".split())

CJK = re.compile(r'[\u4e00-\u9fff]')
LATIN = re.compile(r'[A-Za-z]')

DICT = set()
try:
    for line in open('/usr/share/hunspell/en_US.dic', encoding='utf-8', errors='ignore'):
        w = line.split('/')[0].strip().lower()
        if w.isalpha():
            DICT.add(w)
except OSError:
    pass


def english_fill(word_letters_before, after_letters):
    """英文单词内：尝试 C / CE，返回命中的那个。"""
    for fill in ('CE', 'C'):
        w = (word_letters_before + fill + after_letters).lower()
        if w in DICT:
            return fill, 'dict'
    return None, 'nodict'


def infer(text, i):
    before = text[max(0, i - 16):i]
    after = text[i + len(PH):i + len(PH) + 16]
    prev = before[-1:] or ''
    nxt = after[:1] or ''

    # 1) 英文单词内部
    if LATIN.match(prev) and LATIN.match(nxt):
        lb = ''
        j = i - 1
        while j >= 0 and LATIN.match(text[j]):
            lb = text[j] + lb
            j -= 1
        ra = ''
        j = i + len(PH)
        while j < len(text) and LATIN.match(text[j]):
            ra += text[j]
            j += 1
        fill, why = english_fill(lb, ra)
        if fill:
            return fill, 'en-' + why
        # 没有词典命中：SURFACE/PERCENTAGE 这类以 CE 收尾更常见
        if ra[:1].upper() in 'STDNP':
            return 'CE', 'en-guess'
        return 'C', 'en-guess'

    # 2) 中文语境
    if CJK.match(prev) or CJK.match(nxt):
        # 其它单字 key 的少量残留
        if nxt == '息':
            return '信', 'override'
        if nxt in '环' or (nxt == '境'):
            return '环', 'override'
        # 数字量词优先于“机”（避免“4 种”被误判成“机种”）
        if nxt and nxt in '级个次年月号倍种项条位分秒周天章版页套台件根张片段层级':
            return '4', 'num-unit'
        if prev in '第为达约共':
            return '4', 'num-prev'
        # 整词命中：前两字 + 机 / 机 + 后两字
        left2 = text[max(0, i - 2):i]
        right2 = text[i + len(PH):i + len(PH) + 2]
        if (left2 + '机') in JI_WORDS or ('机' + right2) in JI_WORDS:
            return '机', 'ji-word'
        if (left2 + '机' + nxt) in JI_WORDS or (prev + '机' + right2) in JI_WORDS:
            return '机', 'ji-word'
        # 词尾：前两字是常见“XX机”前缀
        if (CJK.match(prev) and left2 in JI_PREFIXES) or (CJK.match(prev) and prev in JI_PREFIXES):
            return '机', 'ji-suffix'
        if CJK.match(prev) and (prev + '机') in JI_WORDS:
            return '机', 'ji-prev'
        if nxt in '构械架床器制理体电容动加工工具臂身':
            return '机', 'ji-next'
        if prev in '电飞随停伺发起压挖装':
            return '机', 'ji-prev-char'
        return '4', 'zh-default'

    # 3) 数字 / 公式 / 标点语境
    if prev.isdigit() or prev in '.-=+×/()[]{}（）【】$^_\\' or nxt.isdigit() or nxt in '.-=+×/()[]{}（）【】$^_\\%°':
        return '4', 'num-symbol'

    # 4) 图注残留：如图（见图）-1 / 图（见图）4-1 → 4
    if re.search(r'(图|表|式|题)\s*$', before) or re.match(r'[\d.\-—]', after):
        return '4', 'fig-tail'

    # 5) 兜底：全库 4 的缺失量远大于其它字符
    return '4', 'default'


def repair_text(text, stats, samples, doc_id, title, dry=True):
    if PH not in text:
        return text
    out = []
    last = 0
    for m in re.finditer(PH, text):
        ch, why = infer(text, m.start())
        stats[(ch, why)] += 1
        if dry and len(samples[(ch, why)]) < 6:
            samples[(ch, why)].append(
                (doc_id, title, text[max(0, m.start() - 20):m.start() + len(PH) + 14].replace('\n', ' ')))
        out.append(text[last:m.start()])
        out.append(ch)
        last = m.end()
    out.append(text[last:])
    return ''.join(out)


def main(apply=False):
    con = sqlite3.connect(DB)
    rows = con.execute('select id, title, raw_text from mm_knowledge_document').fetchall()
    stats = collections.Counter()
    samples = collections.defaultdict(list)
    repaired = {}
    for doc_id, title, text in rows:
        text = text or ''
        new = repair_text(text, stats, samples, doc_id, title)
        if new != text:
            repaired[doc_id] = (new, text)
    print('分类统计：')
    for (ch, why), n in sorted(stats.items(), key=lambda kv: -kv[1]):
        print(f'  {ch}  {why:12} {n}')
    print('总计', sum(stats.values()), '涉及资料', len(repaired))

    # 修复后的数值模式抽查
    all_new = ''.join(v[0] for v in repaired.values())
    checks = ['45 钢', '45钢', '0.4', '第4章', 'Figure 1.4', '1984', '4000', 'SURFACES', 'EXCEPT']
    print('\n修复后模式计数：')
    for c in checks:
        print(f'  {c!r}: {all_new.count(c)}')

    print('\n样例：')
    random.seed(3)
    for key in list(stats):
        if key[0] == '4':
            continue
        print(f'--- {key} ---')
        for s in random.sample(samples[key], min(4, len(samples[key]))):
            print('  ', s)

    if not apply:
        print('\n（预览模式，未写库）')
        return 0

    print('\n写入数据库…')
    with con:
        for doc_id, (new, _old) in repaired.items():
            con.execute('update mm_knowledge_document set raw_text=? where id=?', (new, doc_id))
    print('已写入', len(repaired), '份资料')
    return 0


if __name__ == '__main__':
    sys.exit(main(apply='--apply' in sys.argv))
