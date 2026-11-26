#!/usr/bin/env python3
"""重建机械原理/机械设计两门课的知识点树，并按章节重新绑定全部资料。

四步
----
1. **建树**：从 ``data/kp_trees.json`` 读「章 + 可验节」（孙恒 14 章 / 濮良贵 18 章，
   每个节都回语料模糊校验过），写入 ``mm_knowledge_point``。
2. **解耦《机械设计基础（第6版）》**：这本书第 1–8 章是机构（连杆/凸轮/齿轮/轮系/
   间歇/速度波动/平衡），第 9–18 章是零件（概论/连接/齿轮传动/轴/轴承/联轴器/弹簧）。
   前 8 章迁去机械原理课，后 10 章留在机械设计课。按章号查固定表，不靠章名模糊匹配
   ——这本书的章名被 OCR 搞得认不出来（「四 轮机构」「齿轮机和构」）。
3. **按章节重绑**：资料标题里没有「第N章」时，从正文第一个 Markdown 标题取；
   再没有就按「书 · 专题」的专题名做关键词匹配。跨章整合的（背诵版/公式册/
   全章作业/选择题专题）挂课程根节点。
4. **重建索引**：分块跟着资料走，最后重算两门课的 BM25 索引。

为什么不按书名编号硬映射
--------------------
库里 20 多套书的章节编号互不一致（郑文纬 12 章、考研指南上/下册、知识精要……），
按编号映射要维护 20 张对照表且极易错。改用**章名/专题名关键词匹配**：每份资料
自己的章名就是对不上的最小证据，编号只在同课同目录时作为快路径。

用法：
    python scripts/rebuild_kp_tree.py            # 预览
    python scripts/rebuild_kp_tree.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

THEORY = "course_11cfafe186254f9c9555"   # 机械原理
DESIGN = "course_547da46266ec4d0d94ea"   # 机械设计

# 《机械设计基础（第6版）》（杨可桢）固定目录：1–8 章机构、9–18 章零件。
# 按章号查表，不靠章名模糊匹配——这本书的章名被 OCR 搞得认不出来
# （「四 轮机构」「齿轮机和构」「间歌和运动机构」）。
MIXED_BOOK_TOC: dict[int, tuple[str, int]] = {
    1: (THEORY, 2), 2: (THEORY, 8), 3: (THEORY, 9), 4: (THEORY, 10),
    5: (THEORY, 11), 6: (THEORY, 12), 7: (THEORY, 7), 8: (THEORY, 6),
    9: (DESIGN, 2), 10: (DESIGN, 5), 11: (DESIGN, 10), 12: (DESIGN, 11),
    13: (DESIGN, 8), 14: (DESIGN, 15), 15: (DESIGN, 12), 16: (DESIGN, 13),
    17: (DESIGN, 14), 18: (DESIGN, 16),
}

# 跨章整合 / 专题合集：整份跨章，挂课程根节点
CROSS_CHAPTER = re.compile(r"背诵版|速背|必备重要公式|作业习题（全章|课程讲义（全章|复习全书|冲刺|课程提要|考试大纲")
TOPIC_COLLECTION = re.compile(r"选择题专题|填空题专题|简答题专题|画图题专题|是非题专题|计算题专题")

MIXED_BOOK = re.compile(r"机械设计基础（第6版）|机械设计基础习题详解（第6版）")
CHAPTER_IN_TITLE = re.compile(r"第\s*([0-9一二三四五六七八九十]{1,3})\s*章")
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
          "九": 9, "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14,
          "十五": 15, "十六": 16, "十七": 17, "十八": 18}

# 章名关键词 → 章号。匹配时取「命中关键词最多且最长」的章。
CHAPTER_KEYWORDS: dict[str, dict[int, list[str]]] = {
    THEORY: {
        1: ["绪论", "课程的内容", "学习机械原理"],
        2: ["机构的结构分析", "自由度", "运动简图", "机构的组成", "机架", "构件"],
        3: ["运动分析", "速度瞬心", "瞬心"],
        4: ["力分析", "惯性力", "动态静力"],
        5: ["效率", "自锁"],
        6: ["平衡", "转子", "许用不平衡"],
        7: ["速度波动", "机械的运转", "飞轮", "周期性速度"],
        8: ["连杆", "四杆", "曲柄", "摇杆", "急回", "死点"],
        9: ["凸轮", "推杆", "从动件", "基圆", "压力角"],
        10: ["齿轮机构", "齿廓", "渐开线", "啮合", "根切", "变位", "锥齿轮", "蜗轮蜗杆"],
        11: ["轮系", "行星", "周转轮系", "定轴轮系", "传动比"],
        12: ["棘轮", "槽轮", "间歇", "不完全齿轮", "非圆齿轮", "广义机构", "其他常用机构"],
        13: ["机器人", "操作机"],
        14: ["方案设计", "执行构件", "原动机", "机构的选型"],
    },
    DESIGN: {
        1: ["绪论", "机械工业"],
        2: ["机械设计总论", "机器的组成", "设计准则", "失效形式", "标准化", "现代设计方法", "工作能力", "计算准则", "概论"],
        3: ["机械零件的强度", "疲劳强度", "接触强度", "可靠性设计"],
        4: ["摩擦", "磨损", "润滑"],
        5: ["螺纹", "螺栓", "螺旋传动", "螺钉", "螺母", "防松", "连接", "联接"],
        6: ["键连接", "花键", "无键连接", "销连接", "平键"],
        7: ["铆接", "焊接", "胶接", "过盈连接"],
        8: ["带传动", "V带", "传动带", "弹性滑动", "打滑", "张紧力"],
        9: ["链传动", "链轮", "滚子链", "链条"],
        10: ["齿轮传动", "轮齿", "齿面点蚀", "齿根弯曲", "胶合", "齿轮材料"],
        11: ["蜗杆传动", "蜗杆", "蜗轮", "热平衡"],
        12: ["滑动轴承", "轴瓦", "油膜", "非液体摩擦"],
        13: ["滚动轴承", "球轴承", "滚子轴承", "当量动载荷", "轴承装置"],
        14: ["联轴器", "离合器", "制动器"],
        15: ["轴的结构", "轴的强度", "轴的刚度", "临界转速", "轴系"],
        16: ["弹簧", "螺旋弹簧", "弹簧丝"],
        17: ["机座", "箱体"],
        18: ["减速器", "变速器", "摩擦轮"],
    },
}


# 单字/短主题的精确匹配：关键词表里全是多字词，「轴习题」「练习册 · 轴」
# 这种短主题会漏。这里按「主题等于键或以键开头」匹配，且分课程——
# 「齿轮」在机械原理是齿轮机构（第10章），在机械设计是齿轮传动（第10章）。
EXACT_TOPICS: dict[str, dict[str, int]] = {
    THEORY: {
        "凸轮": 9, "连杆": 8, "轮系": 11, "棘轮": 12, "槽轮": 12, "平衡": 6,
        "效率": 5, "自锁": 5, "机器人": 13, "齿轮": 10, "间歇": 12,
    },
    DESIGN: {
        "轴": 15, "轴习题": 15, "轴的设计例题": 15, "轴的设计改错题": 15, "轴系结构改错": 15,
        "弹簧": 16, "联轴器": 14, "离合器": 14, "螺栓": 5, "螺纹": 5, "键": 6, "花键": 6,
        "带传动": 8, "链传动": 9, "蜗杆": 11, "滑动轴承": 12, "滚动轴承": 13, "齿轮": 10,
        "螺栓组连接例题": 5, "链传动简答与计算题": 9, "连接设计简答与计算题": 5,
    },
}


def match_exact_topic(topic: str, course: str) -> int | None:
    """主题精确/前缀匹配，返回章号。"""
    table = EXACT_TOPICS.get(course, {})
    if topic in table:
        return table[topic]
    for key, number in sorted(table.items(), key=lambda x: -len(x[0])):
        if len(key) >= 2 and topic.startswith(key):
            return number
    return None


def parse_chapter(title: str) -> tuple[int | None, str]:
    """从标题解析 (章号, 章名)。"""
    match = CHAPTER_IN_TITLE.search(title)
    if not match:
        return None, ""
    raw = match.group(1)
    number = CN_NUM.get(raw)
    if number is None:
        try:
            number = int(raw)
        except ValueError:
            return None, ""
    name = title[match.end():].strip(" ·、，,。.")
    return number, name


def first_heading(raw: str) -> str:
    """正文第一个 Markdown 标题（`# 第一章 绪论`）。"""
    for line in (raw or "").split("\n"):
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
        if stripped:
            return stripped[:80]
    return ""


def match_chapter(name: str, keywords: dict[int, list[str]]) -> tuple[int | None, int]:
    """按章名关键词匹配章号，返回 (章号, 得分)。"""
    if not name:
        return None, 0
    best_num, best_score = None, 0
    for number, words in keywords.items():
        score = sum(len(word) for word in words if word in name)
        if score > best_score:
            best_num, best_score = number, score
    return best_num, best_score


def resolve(item: dict, trees: dict, trust_chapter_number: bool = True) -> dict:
    """决定一份资料的新 (课程, 章号, 依据)。

    trust_chapter_number=False 时不走「同课按章号」快路径——用于从主课程
    迁入的资料：主课程标题里的「第一章」未必是目标课的第一章，只能按
    章名/专题名重新匹配。
    """
    title, raw, course = item["title"], item["raw"], item["old_course"]
    number, name = parse_chapter(title)
    if number is None:
        number, name = parse_chapter(first_heading(raw))

    # 1. 跨章整合 / 专题合集 → 课程根节点。
    #    只在标题里解析不出章节时才算跨章：复习全书按章切分后每份都有「第N章」，
    #    先匹配 CROSS_CHAPTER 会把整本书都打进根节点。
    if number is None and (CROSS_CHAPTER.search(title) or TOPIC_COLLECTION.search(title)):
        return {**item, "new_course": course, "chapter": None, "how": "跨章整合 → 课程根节点"}

    # 2. 《机械设计基础（第6版）》按固定目录解耦
    if MIXED_BOOK.search(title) and number in MIXED_BOOK_TOC:
        target, chapter = MIXED_BOOK_TOC[number]
        side = "机械原理" if target == THEORY else "机械设计"
        return {**item, "new_course": target, "chapter": chapter,
                "how": f"混合书第{number}章 → {side}第{chapter}章"}

    # 3. 同课且章号在该课目录里 → 直接挂（快路径）
    tree = trees[THEORY if course == THEORY else DESIGN]
    if trust_chapter_number and number and str(number) in tree["chapters"]:
        return {**item, "new_course": course, "chapter": number, "how": "同课按章号"}

    # 4. 短主题精确匹配（「轴习题」「练习册 · 轴」这类单字主题）
    topic = title.split("·")[-1].strip() or name
    for candidate in (course, THEORY, DESIGN):
        exact = match_exact_topic(topic, candidate)
        if exact:
            return {**item, "new_course": candidate, "chapter": exact,
                    "how": f"主题精确匹配「{topic[:14]}」→ 第{exact}章"}

    # 5. 章名 / 专题名关键词匹配（跨课也试）
    for candidate in (course, THEORY, DESIGN):
        if candidate not in CHAPTER_KEYWORDS:
            continue
        matched, score = match_chapter(f"{name} {topic}", CHAPTER_KEYWORDS[candidate])
        if matched and score >= 2:
            return {**item, "new_course": candidate, "chapter": matched,
                    "how": f"章名/专题关键词匹配（{score} 分）"}

    return {**item, "new_course": course, "chapter": None, "how": "无章节信息，挂课程根节点"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    trees = json.loads((ROOT / "data" / "kp_trees.json").read_text(encoding="utf-8"))

    with Session(engine) as session:
        docs = session.exec(
            text("select id, course_uuid, title, raw_text from mm_knowledge_document")
        ).all()
        old_kps = session.exec(text("select id, course_uuid, code, title from mm_knowledge_point")).all()

        items = []
        skipped_other = 0
        for doc_id, course_uuid, title, raw in docs:
            # 只处理机械原理/机械设计两门课；其他课程（含主课程）本次不动，
            # 主课程 430 份的重新分配是独立的一步，需用户确认。
            if course_uuid not in (THEORY, DESIGN):
                skipped_other += 1
                continue
            items.append({"doc_id": doc_id, "old_course": course_uuid,
                          "title": str(title or ""), "raw": raw or ""})
        plan = [resolve(item, trees) for item in items]

        moved = [p for p in plan if p["new_course"] != p["old_course"]]
        rooted = [p for p in plan if p["chapter"] is None]
        print(f"本次处理 {len(plan)} 份（机械原理 + 机械设计）；其他课程 {skipped_other} 份不动")
        print(f"  需要换课程：{len(moved)} 份")
        print(f"  能挂到具体章：{sum(1 for p in plan if p['chapter'])} 份")
        print(f"  挂课程根节点（跨章/无章节信息）：{len(rooted)} 份")
        print()
        print("=== 换课程的资料 ===")
        for p in moved:
            print(f"  doc{p['doc_id']:5d} {p['title'][:32]:34s} → {p['how']}")
        print()
        print("=== 挂根节点的资料（前 25）===")
        for p in rooted[:25]:
            print(f"  doc{p['doc_id']:5d} {p['title'][:42]:44s} {p['how']}")
        if len(rooted) > 25:
            print(f"  … 另 {len(rooted) - 25} 份")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 建新知识点树 ----------
        # mm_knowledge_point.chapter_id 是 mm_chapter 的外键，chapter 存章名。
        # 旧结构用「模块N」当章，用户要求换成孙恒/濮良贵的教材章节目录，
        # 所以给这两门课重建 mm_chapter 与 mm_knowledge_point。
        new_kp: dict[tuple[str, int], int] = {}
        section_kp: dict[tuple[str, int, str], int] = {}
        root_kp: dict[str, int] = {}
        for course_uuid in (THEORY, DESIGN):
            tree = trees[course_uuid]
            prefix = "y" if course_uuid == THEORY else "c"
            course_row = session.exec(
                text("select id from mm_course where course_uuid=:c").bindparams(c=course_uuid)
            ).one()
            course_id = course_row[0]

            # 删旧知识点与旧章（mm_content_block 为 0 行，无其他引用）
            old_kp_ids = [r[0] for r in session.exec(
                text("select id from mm_knowledge_point where course_uuid=:c").bindparams(c=course_uuid)
            ).all()]
            for kp_id in old_kp_ids:
                session.exec(text("delete from mm_knowledge_point where id=:i").bindparams(i=kp_id))
            old_ch_ids = [r[0] for r in session.exec(
                text("select id from mm_chapter where course_id=:c").bindparams(c=course_id)
            ).all()]
            for ch_id in old_ch_ids:
                session.exec(text("delete from mm_chapter where id=:i").bindparams(i=ch_id))
            session.commit()
            print(f"  {tree['name']}：删除旧知识点 {len(old_kp_ids)} 个、旧章 {len(old_ch_ids)} 个")

            # 课程根节点（chapter_id 留空，挂跨章整合资料）
            session.exec(
                text(
                    "insert into mm_knowledge_point (course_uuid, chapter_id, chapter, code, parent_code, "
                    "title, objectives, difficulty, keywords, content, order_index, created_at, updated_at) "
                    "values (:c, NULL, '', 'ROOT', NULL, :t, '[]', '', '[]', '', 0, datetime('now'), datetime('now'))"
                ).bindparams(c=course_uuid, t=tree["name"])
            )
            session.commit()
            root_kp[course_uuid] = session.exec(text("select last_insert_rowid()")).one()[0]

            for number, title in sorted(tree["chapters"].items(), key=lambda x: int(x[0])):
                session.exec(
                    text(
                        "insert into mm_chapter (course_id, chapter_uuid, title, description, order_index, "
                        "created_at, updated_at) values (:ci, :cu, :t, '', :o, datetime('now'), datetime('now'))"
                    ).bindparams(ci=course_id, cu=f"chapter_{course_uuid[-8:]}_{number}",
                                 t=f"第{number}章 {title}", o=int(number))
                )
                session.commit()
                chapter_id = session.exec(text("select last_insert_rowid()")).one()[0]
                session.exec(
                    text(
                        "insert into mm_knowledge_point (course_uuid, chapter_id, chapter, code, parent_code, "
                        "title, objectives, difficulty, keywords, content, order_index, created_at, updated_at) "
                        "values (:c, :ch, :chName, :code, 'ROOT', :t, '[]', '', '[]', '', :o, "
                        "datetime('now'), datetime('now'))"
                    ).bindparams(c=course_uuid, ch=chapter_id, chName=f"第{number}章 {title}",
                                 code=f"{prefix}{number}", t=title, o=int(number))
                )
                session.commit()
                kp_id = session.exec(text("select last_insert_rowid()")).one()[0]
                new_kp[(course_uuid, int(number))] = kp_id
                for sub, sec_title in sorted(tree["sections"][number].items(), key=lambda x: int(x[0])):
                    session.exec(
                        text(
                            "insert into mm_knowledge_point (course_uuid, chapter_id, chapter, code, parent_code, "
                            "title, objectives, difficulty, keywords, content, order_index, created_at, updated_at) "
                            "values (:c, :ch, :chName, :code, :p, :t, '[]', '', '[]', '', :o, "
                            "datetime('now'), datetime('now'))"
                        ).bindparams(c=course_uuid, ch=chapter_id, chName=f"第{number}章 {title}",
                                     code=f"{prefix}{number}-{sub}", p=f"{prefix}{number}",
                                     t=sec_title, o=int(sub))
                    )
                    session.commit()
                    section_kp[(course_uuid, int(number), sub)] = session.exec(
                        text("select last_insert_rowid()")).one()[0]
        print(f"新建知识点：根 {len(root_kp)} + 章 {len(new_kp)} + 节 {len(section_kp)}")

        # ---------- 重新绑定资料与分块 ----------
        for item in plan:
            course, chapter = item["new_course"], item["chapter"]
            kp_id = root_kp.get(course)
            if chapter is not None:
                kp_id = new_kp.get((course, chapter), kp_id)
            session.exec(
                text("update mm_knowledge_document set course_uuid=:c, kp_id=:k where id=:i").bindparams(
                    c=course, k=kp_id, i=item["doc_id"])
            )
            session.exec(
                text("update mm_knowledge_chunk set course_uuid=:c, kp_id=:k where document_id=:i").bindparams(
                    c=course, k=kp_id, i=item["doc_id"])
            )
        session.commit()

        # ---------- 修正引用旧知识点的生成数据 ----------
        old_to_new: dict[tuple[str, str], int] = {}
        for _kp_id, course, code, _title in old_kps:
            match = re.match(r"^([cy])(\d+)$", code or "")
            if not match:
                continue
            chapter = int(match.group(2))
            target = THEORY if match.group(1) == "y" else DESIGN
            if (target, chapter) in new_kp:
                old_to_new[(course, code)] = new_kp[(target, chapter)]
        for table in ("mm_learning_resource", "mm_learning_path_step", "mm_quiz_item",
                      "mm_quiz_attempt", "mm_mastery_record"):
            try:
                rows = session.exec(text(f"select id, kp_id from {table} where kp_id is not null")).all()
            except Exception:
                continue
            fixed = 0
            for row_id, kp_id in rows:
                old = next((o for o in old_kps if o[0] == kp_id), None)
                if old and old_to_new.get((old[1], old[2])):
                    session.exec(text(f"update {table} set kp_id=:k where id=:i").bindparams(
                        k=old_to_new[(old[1], old[2])], i=row_id))
                    fixed += 1
            session.commit()
            if rows:
                print(f"  {table}：{len(rows)} 行引用旧知识点，重映射 {fixed} 行")

        # ---------- 重建索引 ----------
        for course in (THEORY, DESIGN):
            print(f"重建索引 {course[:14]}：{indexing.index_course(session, course)}")

        total = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"\n完成：{total} 份资料 / {chunks:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
