#!/usr/bin/env python3
"""修复 OCR 料的系统性乱码：安全字级 + 词级映射，两轮都带证据。

安全等级
--------
**A 级：安全字级替换**——这些字在干净语料（675 份 Office/Markdown）里出现
**0 次**，是 OCR 造字，替换不可能误伤任何正常文本。全部逐条核过上下文：
    凾→分  亍→于  丌→不  秱→移  徂→径  凿→法  乊→之  幵→并  枂→析
    叏→取  觃→规  収→发  迕→进  绛→相  枀→极  惲→意  顸→顺  釆→采
    噶→啮  叐→受  苟→荷  惱→想  冴→况  仧→们  弫→强  帖→粘  嵘→螺
    槡→√（根号，OCR 把 √ 认成汉字）

**B 级：词级替换**——「极」在 OCR 料里既是乱码（构件/机构/结构/构成）又是
合法词（极限 541 次、极位 46 次），只能按词替换：
    极件→构件  机极→机构  结极→结构  极成→构成

**C 级：多字乱码**（`fix_word_ocr.py` 的 WORD_FIXES）——摩氛→摩擦 等。

明确不做的
---------
**单字替换 σ/α 等希腊字母**：OCR 把 σ、点标签 K/A、"题"混成同一个汉字
（「渐开线上任一点 天 处」的天是点标签，「多以客观呈式出现」的呈是"题"），
单字映射会引入新错误。这条线不走，需要原始 PDF 或人工转录。

用法：
    python scripts/fix_ocr_systematic.py            # 预览
    python scripts/fix_ocr_systematic.py --apply    # 写入并重建索引
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

# A 级：OCR 造字（干净语料 0 次出现）→ 正确字
CHAR_FIXES: dict[str, str] = {
    "凾": "分", "亍": "于", "丌": "不", "秱": "移", "徂": "径", "凿": "法",
    "乊": "之", "幵": "并", "枂": "析", "叏": "取", "觃": "规", "収": "发",
    "迕": "进", "绛": "相", "枀": "极", "惲": "意", "顸": "顺", "釆": "采",
    "噶": "啮", "叐": "受", "苟": "荷", "惱": "想", "冴": "况", "仧": "们",
    "弫": "强", "帖": "粘", "嵘": "螺", "槡": "√",
}

# B 级：词级替换（「极」有合法用法，不能按字替换）
WORD_FIXES: dict[str, str] = {
    # 极 → 构
    "极件": "构件", "机极": "机构", "结极": "结构", "极成": "构成",
    "极座": "构座", "极形": "构形",
    # 摩擦系
    "摩氛": "摩擦", "摩掠": "摩擦", "摩扩": "摩擦", "麻擦": "摩擦",
    "诽擦": "摩擦", "大擦": "摩擦", "购乔氛": "构成摩擦",
    "摩探": "摩擦", "摩省": "摩擦",
    # 啮合
    "吵合": "啮合", "呐合": "啮合", "内噶合": "内啮合",
    # 机械 / 零件
    "机相堆件": "机械零件", "相堆件": "零件", "机本": "机械", "机相": "机构",
    "涵容": "涵盖",
    # 挠性
    "挑性": "挠性", "描性": "挠性",
    # 齿面 / 分度圆
    "齿而": "齿面", "分度圈": "分度圆",
    # 屈服 / 表面 / 匀缓 / A 点 / 铰链
    "正绾大服": "屈服极限", "表贞": "表面", "匀谴": "匀缓",
    "召 点": "A 点", "习链": "铰链",
    # 贺 → 圆（干净语料 203 次逐条核过也全是乱码：为贺=为何、贺心=圆心、
    # 基贺=基圆、贺辐=半径；OCR 料里 245 次同理：过渡贺角=过渡圆角、
    # 半贺键=半圆键、贺柱=圆柱、贺周力=圆周力、贺螺母=圆螺母）
    "过渡贺角": "过渡圆角", "半贺键": "半圆键", "贺螺母": "圆螺母",
    "贺柱": "圆柱", "贺周": "圆周", "分度贺": "分度圆", "贺局": "圆周",
    "贞根贺": "齿根圆", "斜此贺": "斜齿圆", "斜具贺柱": "斜齿圆柱",
    "比贺柱": "比圆柱", "贺角": "圆角", "卷于贺柱": "卷于圆柱",
    "基贺": "基圆", "贺心": "圆心", "贺辐": "半径", "为贺": "为何",
    "贺难齿": "圆弧齿", "贺往齿": "圆弧齿", "贺整": "调整",
    "下节贺": "下节圆", "齿项贺": "齿顶圆", "贺与轮": "圆与轮",
    "贺直税": "圆直径", "进行贺": "进行圆",
    # 第三轮：逐条核过全部上下文的补充映射（只留确凿的，假阳性已剔除）
    "强参": "强度", "免示": "所示", "包曲": "包络", "辊求": "要求",
    "摩擅": "摩擦", "娜些": "哪些", "越面": "齿面", "齿辑": "齿轮",
    "真径": "直径", "油啮": "油膜", "过甸": "过盈", "故须": "必须",
    "瓜题": "拟题", "熏量": "盈量", "回总": "回转", "盖了": "为了",
    "真时": "失真", "问面": "面", "改发": "改变", "发化": "变化",
    "卷参": "参考", "未区": "区分",
    # 第四轮：孤立乱码逐字过（scan_isolated_garble.py 找出 + 逐条核上下文）
    # 系统按二元组建议的有 4 处是错的，已按上下文改正：
    #   诵→基 ✗（"选择性记忆背诵"，诵 是正常字，不换）
    #   踢→对 ✗（"踢齿"=跳齿，"踢重比"=容重比，混合语义，不换）
    #   催→件 ✗（"催面接触应力"=齿面，"雌根弯"=齿根，是 齿→催/雌）
    #   涩→轴 ✗（"铜涩片"=铜垫片，"涩曲应力"=弯曲应力，混合语义，不换）
    "迓": "的", "穸": "之", "兊": "同", "町": "轴", "蔷": "盖",
    "戴": "载", "檬": "模", "怨": "触", "怡": "恰", "螨": "蜗",
    "迖": "远", "凼": "函", "巍": "微", "腻": "膜", "妓": "素",
    "叭": "阶", "仦": "仪",
    "催面": "齿面", "雌根": "齿根", "催孙": "零齿",
    "铜涩片": "铜垫片", "涩曲应力": "弯曲应力",
    "踢齿": "跳齿", "踢重比": "容重比",
    # 其他已核
    "化考": "参考", "半徂": "半径", "滑坑": "滑动", "凾别": "分别",
    "避源": "避免", "源示": "所示", "函具": "刀具", "哥解": "求解",
    "绛对": "相对", "乊间": "之间", "必项": "必须", "丌能": "不能",
    "口本": "基本", "了教": "了解", "觃律": "规律", "位亍": "位于",
    "等亍": "等于", "绚线": "曲线", "部凾": "部分", "拟是": "的是",
    "丌动": "不动", "动觃": "动的", "迕行": "进行", "用亍": "用于",
    "凾度": "强度", "容了": "为了", "返时": "动时", "顸时": "顺时",
    "丌同": "不同", "返种": "这种", "徂向": "方向", "幵联": "并联",
    "釆用": "采用", "酒滑": "润滑", "及稳": "平稳", "探轮": "齿轮",
    "坑机": "轮机", "桂机": "轮机", "包绚": "包括", "根凿": "根据",
    "同端": "同时", "丌发": "不发", "极图": "机构", "叐力": "受力",
    "愿动": "传动", "小旋": "螺旋", "叽": "", "些轮": "齿轮",
    "斜此贺": "斜齿圆", "贺": "圆",
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, str(title or ""), raw or "") for doc_id, title, raw in docs]
        print(f"全库 {len(bodies)} 份资料")

        # ---------- 统计影响 ----------
        char_hits: Counter = Counter()
        word_hits: Counter = Counter()
        affected: dict[int, int] = {}
        for doc_id, _title, body in bodies:
            for ch, right in CHAR_FIXES.items():
                n = body.count(ch)
                if n:
                    char_hits[ch] += n
                    affected[doc_id] = affected.get(doc_id, 0) + n
            for wrong, right in WORD_FIXES.items():
                n = body.count(wrong)
                if n:
                    word_hits[wrong] += n
                    affected[doc_id] = affected.get(doc_id, 0) + n

        print(f"\n{'=' * 74}")
        print(f"A 级：安全字级替换（{len(CHAR_FIXES)} 个字）")
        print(f"{'=' * 74}")
        print(f"{'乱码字':<6} {'应为':<6} {'次数':>7}")
        for ch, right in sorted(CHAR_FIXES.items(), key=lambda x: -char_hits[x[0]]):
            if char_hits[ch]:
                print(f"{ch:<6} {right:<6} {char_hits[ch]:>7}")
        print(f"小计 {sum(char_hits.values()):,} 处")

        print(f"\n{'=' * 74}")
        print(f"B 级：词级替换（{len(WORD_FIXES)} 个词）")
        print(f"{'=' * 74}")
        print(f"{'乱码':<10} {'应为':<10} {'次数':>7}")
        for wrong, right in sorted(WORD_FIXES.items(), key=lambda x: -word_hits[x[0]]):
            if word_hits[wrong]:
                print(f"{wrong:<10} {right:<10} {word_hits[wrong]:>7}")
        print(f"小计 {sum(word_hits.values()):,} 处")

        print(f"\n合计 {sum(char_hits.values()) + sum(word_hits.values()):,} 处，"
              f"涉及 {len(affected)} 份资料")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        total = 0
        for doc_id, _title, body in bodies:
            if not body:
                continue
            new = body
            # 先词级（长的优先），再字级
            for wrong, right in sorted(WORD_FIXES.items(), key=lambda x: -len(x[0])):
                if wrong and wrong in new:
                    total += new.count(wrong)
                    new = new.replace(wrong, right)
            for ch, right in CHAR_FIXES.items():
                if ch in new:
                    total += new.count(ch)
                    new = new.replace(ch, right)
            if new != body:
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r=new, i=doc_id))
        session.commit()
        print(f"\n已替换 {total:,} 处")

        courses = [r[0] for r in session.exec(
            text("select distinct course_uuid from mm_knowledge_document")).all()]
        for course in courses:
            print(f"重建索引 {str(course)[:20]}：{indexing.index_course(session, course)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
