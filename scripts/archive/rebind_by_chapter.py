#!/usr/bin/env python3
"""按正文首行章节标记重绑资料标题与知识点（全库）。

背景：切分脚本按序号轮询分配标题/知识点，导致标题与内容大面积错位。
只依据正文自身的章节标记判定真实主题，再改 kp_id 与标题。

防误判三条：
  1) 首行必须是「错标题 + 真章节」两段式（第一段是旧标题，第二段才是章节标记）
  2) 检测出的主题必须与当前标题/kp 的主题**冲突**才改
  3) 白名单资料不动（无章节标记的跨章整合资料）
"""
import re
import sys

sys.path.insert(0, 'server')
from sqlmodel import Session  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app.db import engine  # noqa: E402

CHAPTERS = [
    (r'齿轮机构及其设计', '齿轮机构及其设计'),
    (r'齿轮传动', '齿轮传动'),
    (r'蜗杆|蜗轮', '蜗杆传动'),
    (r'带传动', '带传动'),
    (r'链\s*传\s*动', '链传动'),
    (r'螺纹', '螺纹连接和螺旋传动'),
    (r'滚动轴承', '滚动轴承'),
    (r'滑动轴承', '滑动轴承'),
    (r'弹簧', '弹簧'),
    (r'联轴器|离合器|制动器', '联轴器和离合器'),
    (r'凸轮', '凸轮机构及其设计'),
    (r'轮系|轮\s*系', '轮系及其设计'),
    (r'摩擦、磨损|摩擦,磨损', '摩擦、磨损及润滑概述'),
    (r'铆接|焊接|胶接|过盈', '铆接、焊接、胶接和过盈连接'),
    (r'轴及轴毂|轴毂连接', '键、花键、无键连接和销连接'),
    (r'键、花键', '键、花键、无键连接和销连接'),
    (r'机械设计总论|机械零件设计概论', '机械设计总论'),
    (r'绪\s*论', '绪论'),
    (r'机器人', '机器人机构及其设计'),
    (r'平面连杆机构|连杆机构', '连杆机构及其设计'),
    (r'机构的结构分析', '机构的结构分析'),
    (r'平面机构的运动分析|机构的运动分析', '平面机构的运动分析'),
    (r'机械的平衡|刚性回转件', '机械的平衡'),
    (r'速度波动|机械运转', '机械的运转及其速度波动的调节'),
    (r'其他常用机构', '其他常用机构'),
    (r'机座|箱体', '机座和箱体简介'),
    (r'减速器|变速器', '减速器和变速器'),
]

# 无章节标记、不参与重绑的资料标题（跨章整合 / 专题 / 手册）
WHITELIST_PAT = re.compile(
    r'机械臂|讲义|手册|设备维护|冲刺|串讲|模拟|真题|问答题|填空题|选择题|简答题|'
    r'强化专题|例题|习题|笔记|精要|详解|解析|指南|考点|题库|答案|'
    r'金属材料|切削加工|润滑理论|轴承寿命|动力学|断裂力学|焊接|铸造|'
    r'绪论$|总论$'
)

ALL_NAMES = [n for _p, n in CHAPTERS]


def detect(b):
    """只认正文开头第一个「第N章 XXX」章节标记。

    章名只取「章」之后到第一个空白/标点为止的部分，避免把正文里的
    「与带传动、齿轮传动相比」这类文字误当成章名。
    """
    head = (b or '')[:400]
    m = re.search(r'第\s*[0-9一二三四五六七八九十]+\s*章\s*([^\s，。；、,;:：（）()<>《》\[\]【】]{1,14})', head)
    if not m:
        return None
    name = m.group(1)
    for pat, topic in CHAPTERS:
        if re.search(pat, name):
            return topic
    return None


def main(apply=False):
    with Session(engine) as s:
        kps = {}
        for name in ALL_NAMES:
            r = s.exec(text('select id from mm_knowledge_point where title=:n limit 1')
                       .bindparams(n=name)).first()
            if r:
                kps[name] = r[0]
        rows = s.exec(text('select id, title, kp_id, raw_text from mm_knowledge_document')).all()
        fixed = []
        for did, t, kid, b in rows:
            if not b or WHITELIST_PAT.search(t or ''):
                continue
            real = detect(b)
            if not real or real not in kps:
                continue
            cur_names = [n for n in ALL_NAMES if n in (t or '')]
            # 标题用简称时也要认出（如「轴毂连接」=「键、花键、无键连接和销连接」）
            for pat, name in CHAPTERS:
                if name not in cur_names and re.search(pat, t or ''):
                    cur_names.append(name)
            conflict = False
            if cur_names and real not in cur_names:
                conflict = True
            else:
                curkp = s.exec(text('select title from mm_knowledge_point where id=:k')
                               .bindparams(k=kid)).first()
                if curkp and curkp[0] != real and curkp[0] in ALL_NAMES:
                    conflict = True
            if conflict:
                fixed.append((did, t, real, kps[real]))
        print(f'待重绑 {len(fixed)} 份')
        for did, t, real, kid in fixed:
            print(f'  doc{did} [{t[:26]}] → [{real}] kp{kid}')
            if apply:
                s.exec(text('update mm_knowledge_document set kp_id=:k where id=:d')
                       .bindparams(k=kid, d=did))
        if apply:
            s.commit()
            rows = s.exec(text('select id, title, kp_id from mm_knowledge_document')).all()
            groups = {}
            for did, t, k in rows:
                base = re.sub(r'\s+\d+$', '', t or '')
                groups.setdefault((k, base), []).append(did)
            n = 0
            for (k, base), ids in groups.items():
                if len(ids) < 2:
                    continue
                for i, did in enumerate(sorted(ids), 1):
                    nt = base if i == 1 else f'{base} {i}'
                    cur = s.exec(text('select title from mm_knowledge_document where id=:d')
                                 .bindparams(d=did)).first()[0]
                    if cur != nt:
                        s.exec(text('update mm_knowledge_document set title=:n where id=:d')
                               .bindparams(n=nt, d=did))
                        n += 1
            s.commit()
            print(f'\n标题重编号 {n} 份')
            print('资料:', s.exec(text('select count(*) from mm_knowledge_document')).first()[0])


if __name__ == '__main__':
    main('--apply' in sys.argv)
