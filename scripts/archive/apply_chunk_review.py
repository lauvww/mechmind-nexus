#!/usr/bin/env python3
"""逐块人工审查的执行器。

用 `chunk_index`（文档内序号）而不是 chunk id 定位——`index_course()`
重建索引会删块重建，chunk id 全变，但 chunk_index 不变。

每条决策：doc_id → (要删的 chunk_index 列表, 理由)。
只删「无知识点」的块（书籍营销/考试策略/作者名/纯乱码），
有真实知识点的块一律保留（哪怕有 OCR 错字）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

# doc_id: (要删的 chunk_index, 理由)
DECISIONS: dict[int, tuple[list[int], str]] = {
    2488: (list(range(0, 17)),
           "#0-#16 全是书籍前置部分（逐块读确认，零个知识点）：#0-#2 封面信息+主编名"
           "（彭文生/杨家军/王均荣）+内容提要+策划编辑；#3-#6 第三版前言（考研人数统计"
           "「2013年研究生入学考试的人数达180万」、党的十八大报告摘录、致谢段"
           "「刘瞬寿教授…在此深表谢意」）；#7-#11 第二版前言；#12-#16 第一版前言+目录。"
           "#17 起为真知识（机械设计课程性质任务/失效形式与设计准则/载荷应力分类/"
           "强度准则/复合应力强度理论/接触疲劳强度/雷诺方程与油膜承载机理）"),
    2801: ([3],
           "整份仅 1 块，是杨可桢《机械设计基础》第六版前言尾部（编者对此深表感谢/"
           "批评指正/意见请寄设计工程系邮编211189/编者2013年1月）+ 目录碎片"
           "（绪座:=aecccce… $4-9 锥齿轮机构 pp 2）"),
    2500: (list(range(0, 19)),
           "#0-#18 全是书籍前置部分（逐块读确认）：封面+主编名+内容提要+ISBN+策划编辑+"
           "三版前言+考研统计+十八大摘录+致谢「刘皮尧教授…在此深表谢意」+目录；"
           "#18 是目录尾部 + 答案编号表开头（1-1 B 1-2 B 1-3 B）。"
           "#19 起为真知识（第1章机械设计总论 考试复习与练习题参考答案）"),
    2516: (list(range(0, 23)),
           "整份删除（用户 2026-11-18 指出）：#0-#6 是书籍营销/考试策略/纯乱码；"
           "#7-#22 是乱码但结构正确的知识点（机构/构件/运动副/自由度/复合铰链/"
           "局部自由度/虚约束/高副低代/杆组/瞬心/三心定理）。这 10 个知识点在库里"
           "有 15-78 份干净资料覆盖（实测：运动副 58 份、复合铰链 47 份、虚约束 54 份、"
           "高副低代 41 份、杆组 78 份、瞬心 47 份、三心定理 34 份、机构运动简图 67 份），"
           "故删除不丢知识"),
    2584: (list(range(0, 24)),
           "整份删除（用户 2026-11-18 指出）：重度 OCR 乱码 19.6 处错字/万字"
           "（高合器/硕和离合两/换辐/巴缘联轴规/转窍/半联攻/鲍制孔…）。"
           "同章节知识在 doc2355/2410/2362/2470 四份共 41 块 / 44,223 字里"
           "完全干净（0 处错字），故删除不丢知识"),
    2519: ([10],
           "#10 整块纯乱码（TD 四生生半生 we 全生 本大面面国硬面…），无任何知识点；"
           "其余 18 块均含真实知识点（滚子轮廓包络线方程、压力角许用值、共轭齿廓、模数）"),
    2524: ([18],
           "#18 仅 175 字且几乎全是书籍页眉（专业课辅导/专题十二/815 机醋原理）；"
           "其余 21 块均含真实知识点（动平衡试验、机构平衡、机械效率、自锁条件、速度波动调节）"),
    # ---- 英文教材前置部分（封面/ISBN/版权/目录/前言/关于本书/项目组）----
    791: (list(range(0, 39)),
          "#0 封面三连 + #1 ISBN/DOI/CC BY + #2-#19 目录（Contents）+ #20-#38 两版前言/致谢/"
          "参考文献推荐；#39 起为 Part I 正文"),
    808: (list(range(0, 31)),
          "#0-#14 项目介绍/团队成员/无障碍声明/使用条款/引用规范 + #15-#30 About the Book"
          "（This Book is About/For/Unique Because/How We Address Identity）；"
          "#31 起为 1.1 A Brief History of Welding 正文"),
    18: (list(range(0, 17)),
         "#0 封面 + #1 DOI + #2-#9 LibreTexts 平台介绍与 NSF 资助声明 + #10 目录 + "
         "#11-#16 About the Author/致谢；#17 起为 Section Overview 正文"),
    # ---- 第二批英文教材/NASA/MIT 资料的前置部分 ----
    66: ([0, 1], "NASA-RP-1152 封面与作者页；#2 起为齿轮技术史正文"),
    67: ([0, 1, 2], "NASA RP-1228 封面/作者页/STI 说明；#3 起为目录，正文更后"),
    20: (list(range(0, 8)),
         "NASA 作者页 + STI（Scientific and Technical Information）机构说明 8 块；"
         "#8 起为正文"),
    806: (list(range(0, 7)),
          "NASA CR-3423 封面 + 6 块目录（CONTENTS）；#7 起为前言/正文"),
    792: (list(range(0, 3)),
          "MIT OCW 页眉（© Martin Culpepper, All rights reserved）+ 课程信息 3 块；"
          "#3 起为 Flexure 讲义正文"),
    793: ([0], "CC BY 4.0 许可声明页；#1 起为目录/正文"),
    794: ([0], "封面 + 出版社页；#1 起为目录/正文"),
    795: ([0], "封面 + 出版社页；#1 起为目录/正文"),
    796: ([0], "仅 101 字的 CC BY-NC-SA 许可声明碎片；#1 为正文"),
    807: (list(range(0, 30)),
          "Washington Open ProfTech 项目介绍/团队成员/资助声明（与 doc808 同源）；"
          "#30 起为 Introduction to Machining 正文"),
    19: ([0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
         "#0-#1 资料说明元信息；#2-#6 LibreTexts 平台介绍与 NSF 资助声明；"
         "#7-#9 TABLE OF CONTENTS 目录；#10 起为 Topic 01 正文"),
    # ---- 目录碎片（书籍目录页被当成正文切进来，无知识内容）----
    2763: ([0], "整块是《机械设计》教材目录（第五章…62 / 8$6-2 花键连接 pp 109…）"),
    2767: ([0], "整块是目录（第四章凸轮机构 pp 108 / $4-3 按给定运动规律设计凸轮轮廓曲线）"),
    2768: ([0, 1], "两块都是目录（第七章其他常用机构 / $12-4 机器周期性速度波动的调节…440）"),
    2775: ([0], "块首是《第4章 挠性传动——考试复习与练习题参考答案》+ 纯答案编号表 4-1 B 4-2 D…"),
    2776: ([0], "同上，第5章滚动轴承答案编号表 5-1 D 5-2 D…"),
    2777: ([0], "同上，第6章滑动轴承答案编号表 6-1 入 6-2 B…"),
    2778: ([0], "同上，第7章轴载连接答案编号表 7-1 也 7-2 A…"),
    2779: ([0], "同上，第12章平面连杆机构答案编号表 12-1 站 12-2 瑟…"),
    2780: ([0], "同上，第13章机械中的摩擦和机械效率答案编号表 13-1 人A…"),
    2801: ([0, 1, 2],
           "三块全是杨可桢《机械设计基础》第六版的教材前言/内容简介/修订说明"
           "（普通高等教育本科国家级规划教材、本书曾获全国第一届高等学校…）"),
    2802: ([0], "整块是目录（第3章凸轮机构 pp 39 / $7-1 机械运转速度波动调节的目的…）"),
    2803: ([0], "整块是教材内容简介（第9章及其后各章阐述常用连接…）"),
    2821: ([1], "整块是教材致谢/勘误声明（引用了一些著者的插图和资料…歼请指正）"),
    2822: ([0], "整块是目录（第8章连杆机构及其设计 pp 123 / $4-5 不考虑摩擦时机构的动态静力…）"),
    # ---- 教辅书前言/丛书广告页（用户 2026-11-18 指出）----
    2430: ([0, 1, 2, 3, 4, 5, 6],
           "#0-#6 全是教辅书前言与广告：丛书书目清单（物理化学/化工原理/大学基础物理学/"
           "材料力学全是别的学科）、内容提要、编写说明、目录索引；#7 起才是真正文"
           "（机器的组成/课程任务）"),
    2387: ([4, 5],
           "#4 是编写说明（错误、遗漏不可避免，诚请读者指正）；#5 整块是「理工科考研辅导系列」"
           "丛书书目清单（细胞生物学/信号与系统/分子生物学/电磁场与电磁波/微生物学/无机化学…）；"
           "#6 是书目清单尾部 + 目录开头，含目录信息故保留"),
    2527: ([1, 5, 6],
           "#1 是内容提要（全书分为13章…）；#5 是丛书书目清单 + 编者声明；"
           "#6 整块是书目清单（有机化学/数学分析/分析化学/传热学/化工原理/工程热力学/"
           "物理化学/量子力学/生物化学/流体力学/材料力学）；#0 是章标题保留"),
    # ---- MatEdU 英文模块的元信息/教师指引/评估问卷（逐块读 doc799-805 发现）----
    799: (list(range(0, 16)) + list(range(34, 40)),
          "#0-#15 是模块元信息与教师指引（Module Objectives / Pre-requisite knowledge / "
          "Equipment and supplies needed / Instructor notes / PowerPoint Slide dialog）；"
          "#16-#33 是 slide 正文（弹性模量/密度/强度/加工硬化/固溶强化/细晶强化/热机械处理）保留；"
          "#34-#39 是 Acknowledgments + Student/Instructor/Course evaluation 评估问卷"),
    # ---- NASA 报告的机构说明页 ----
    20: (list(range(8, 13)),
         "#8-#12 是 NASA STI（Scientific and Technical Information Division）机构说明："
         "SPECIAL PUBLICATION 定义、E-mail、访问主页、Center for AeroSpace Information 地址；"
         "#13 起为 Summary 正文"),
    806: (list(range(7, 15)),
          "#7-#14 是手册前言（This handbook is intended to be a self-contained reference / "
          "step-by-step procedure / elastomer dynamic property data…）；#15 起为正文"),
    792: (list(range(0, 3)) + [30, 32],
          "#0-#2 是 MIT OCW 课程页眉（© Martin Culpepper, All rights reserved）与课程信息；"
          "#30 是参考文献 + 版权页眉；#32 是「图片因版权限制被移除」的说明；"
          "#3-#29、#31 是 flexure 讲义正文保留"),
    18: (list(range(17, 22)),
         "#17-#21 是教材前言（SECTION OVERVIEW / Guidelines for studying dynamics / "
         "Topics / Text structure / Acknowledgements）；#22 起为 1.1 Guidelines 正文"),
    # ---- 机械制造工艺课 9 份（逐块读 doc19/793/794/795/796/797/798/807/808 发现）----
    19: ([330, 331],
         "#330-#331 是尾部许可清单（Topic 02 - CC BY-NC-SA 4.0 / Topic 03 - CC BY-NC-SA 4.0…）"),
    793: ([1, 2],
          "#1-#2 是 Manufacturing Processes 4-5 的目录"
          "（Part II.Chapter 2: Lathe Machines…Part V.Chapter 5: Surface Grinders…）"),
    794: ([1],
          "#1 是 Basic Blueprint Reading 的目录"
          "（4.Technical Sketching 38 / 5.Scaling 59 / 6.Dimensioning 65…）"),
    795: ([1],
          "#1 是 Layout Procedures for Metals 的目录"
          "（ngles 17 / 4.2 piece 90° 24 / 5.3 Piece 90° 32…）"),
    796: ([1],
          "整块 3,890 字是 Hydraulics 的许可声明 + CONTENTS 目录"
          "（UNIT 1: INTRODUCTION Introduction to Fluid Power Systems 3 Hydraulic Cylinders 4…）"),
    797: ([23, 24],
          "#23-#24 是 MIT OCW 版权声明页"
          "（© O'Reilly Media, Inc.All rights reserved.This content is excluded from our "
          "Creative Commons license）"),
    798: ([16, 17],
          "#16-#17 是 Image Credits 版权页"
          "（Slide 1: © Shutterstock, Inc.All rights reserved…）"),
    807: ([30, 31, 32, 2658, 2659],
          "#30-#32 是书籍前言（This book was written by authors who have worked in the "
          "machining industry / Introduction to the Machining Industry / OVERVIEW）；"
          "#2658-#2659 是 Glossary 模板说明（Sample Word 1 Sample Definition 1 / Glossary Entries）"),
    808: ([4243, 4244],
          "#4243-#4244 是作者简介（Quill West, MAIS, MLS / I'm trained as a librarian, "
          "open educator, and instructional designer）"),
}


def clean_answer_tables(session) -> int:
    """删除「纯答案编号表」分块。

    形态：`2-44 齿面磨损;齿根弯曲疲劳折断 2-46 磨损;耐凡性;弯曲疲劳;模数`
    ——考研题参考答案的答案速查表，编号密度 ≥1.2 个/百字。

    这类块对检索有害：短、密、无上下文，BM25 会把它们排到真正的解释段前面，
    把答案挤下去。真正的解释段（如 2-44 的完整问答）已另有分块承载。

    判据收紧（避免误伤英文资料的公式编号）：
      1. 编号密度 ≥ 1.2 个/百字且编号数 ≥ 6；
      2. 汉字占比 ≥ 30%（排除 NASA 英文资料的公式编号 2-38/2-44）；
      3. 分号或中文逗号密度 ≥ 1.5 个/百字（答案表用分号串联短语）。
    """
    import re as _re
    num_pat = _re.compile(r"\d{1,2}\s*-\s*\d{1,3}")
    han_pat = _re.compile(r"[\u4e00-\u9fa5]")
    rows = session.exec(text("select id, text from mm_knowledge_chunk")).all()
    doomed = []
    for chunk_id, body in rows:
        body = body or ""
        if len(body) < 80:
            continue
        nums = len(num_pat.findall(body))
        if nums < 6 or nums / len(body) * 100 < 1.2:
            continue
        if len(han_pat.findall(body)) / len(body) < 0.30:
            continue
        seps = body.count(";") + body.count("；") + body.count("，") + body.count(",")
        if seps / len(body) * 100 < 1.5:
            continue
        doomed.append(chunk_id)
    for chunk_id in doomed:
        session.exec(text("delete from mm_knowledge_chunk where id=:i").bindparams(i=chunk_id))
    session.commit()
    # 同步 chunk_count
    for doc_id, in session.exec(
            text("select distinct document_id from mm_knowledge_chunk")).all() or []:
        pass
    session.exec(text(
        "update mm_knowledge_document set chunk_count = "
        "(select count(*) from mm_knowledge_chunk k where k.document_id = "
        " mm_knowledge_document.id)"))
    session.commit()
    # 删空资料
    for doc_id, in session.exec(
            text("select id from mm_knowledge_document d where not exists "
                 "(select 1 from mm_knowledge_chunk k where k.document_id=d.id)")).all() or []:
        session.exec(text("delete from mm_knowledge_document where id=:i").bindparams(i=doc_id))
    session.commit()
    return len(doomed)


def main() -> int:
    with Session(engine) as session:
        total = 0
        for doc_id, (indexes, reason) in DECISIONS.items():
            row = session.exec(
                text("select title from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one_or_none()
            if row is None:
                print(f"doc{doc_id} 已不存在（前几轮已删），跳过")
                continue
            title = row[0]
            before = session.exec(
                text("select count(*) from mm_knowledge_chunk where document_id=:d").bindparams(
                    d=doc_id)).one()[0]
            for idx in indexes:
                session.exec(
                    text("delete from mm_knowledge_chunk where document_id=:d and chunk_index=:i").bindparams(
                        d=doc_id, i=idx))
            session.commit()
            after = session.exec(
                text("select count(*) from mm_knowledge_chunk where document_id=:d").bindparams(
                    d=doc_id)).one()[0]
            session.exec(
                text("update mm_knowledge_document set chunk_count=:c where id=:i").bindparams(
                    c=after, i=doc_id))
            session.commit()
            total += before - after
            print(f"doc{doc_id} 「{str(title)[:26]}」{before} → {after} 块（删 {before - after}）")
            print(f"    理由：{reason}")

        # 删空了的资料整份删（先查是否存在，已被答案表清理删掉的不报错）
        for doc_id in DECISIONS:
            row = session.exec(
                text("select title from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one_or_none()
            if row is None:
                continue
            left = session.exec(
                text("select count(*) from mm_knowledge_chunk where document_id=:d").bindparams(
                    d=doc_id)).one()[0]
            if left == 0:
                session.exec(text("delete from mm_knowledge_document where id=:i").bindparams(i=doc_id))
                session.commit()
                print(f"doc{doc_id} 已无分块，整份删除")

        # 答案编号表清理
        n = clean_answer_tables(session)
        print(f"\n答案编号表清理：删除 {n} 个分块")

        # 一致性
        bad = session.exec(text(
            "select count(*) from (select d.id from mm_knowledge_document d "
            "left join mm_knowledge_chunk k on k.document_id=d.id "
            "group by d.id having count(k.id)<>d.chunk_count)")).one()[0]
        print(f"\n合计删除 {total} 个分块；chunk_count 不一致的资料 {bad} 个")
        print(f"当前 {session.exec(text('select count(*) from mm_knowledge_chunk')).one()[0]:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
