#!/usr/bin/env python3
"""收尾知识库：删空壳课程、清悬空引用、剥掉数据库里的全部来源痕迹。

三件事
------
1. **删空壳课程**
   - `机械设计基础与制造工艺`：资料已全部迁走（0 份 / 0 块），但还挂着
     10 个章、125 个知识点、78 条资源、2 条路径、150 条运行日志、2 条测评。
   - `机械原理与机器人技术`（机械臂）：只有 2 份空壳讲义（101 / 81 字）。
     先把这 2 份迁进机械原理的 `y13 机器人机构及其设计`（孙恒第八版第 13 章
     正是这一章），再删课程，内容不丢。
   - `course_617d2c61197546309998`：早已删除的孤儿课程，仍有 13 条资源、
     2 条路径、17 条运行日志挂在它名下，全是悬空引用，直接清。

2. **剥来源痕迹**（`AGENTS.md` 知识库纯净度 + 用户「数据库里面的资料来源
   什么的信息都删除了」）
   - `mm_knowledge_document.filename`：722 份非空，全是源文件路径 → 清空
   - `mm_knowledge_document.license`：41 份非空，含作者/出版社/协议 → 清空
   - `mm_knowledge_document.source_type`：690 份 `md` / 32 份 `pdf` / 2 份 `manual`，
     是资料类型不是知识，知识库表格的「来源」列就是它 → 清空
     （许可登记不移交产品界面，凭证在 `docx/语料许可登记.md`，那是 A3 官方
     「第三方素材显著标注」要的材料）
   - `mm_knowledge_document.title`：57 份是原始文件名（`Chapter_01.md`、
     `handbook_v1_p11.md`）或英文原书名（`Gearing`、`Fracture Mechanics…`）→
     改成知识点名；其余标题剥掉书名前缀，只留章/专题部分
   - `mm_learning_resource.citations[].title / license`：引用快照里同样带
     来源 → 剥掉，保留 index / chunk_id / excerpt / score（引用摘录必须留，
     那是防幻觉的凭据）

用法：
    python scripts/cleanup_knowledge_base.py            # 预览
    python scripts/cleanup_knowledge_base.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

THEORY = "course_11cfafe186254f9c9555"
MAIN = "course_6989bd63d55a476b83d4"
ROBOT = "course_2b1ae982e9204c80a5e8"
GHOST = "course_617d2c61197546309998"

# 机械臂课的知识点 → 机械原理 y13（机器人机构及其设计）
ROBOT_TARGET_KP = "y13"


def is_raw_filename(title: str) -> bool:
    """标题是原始文件名或英文原书名（需要改成知识点名）。"""
    if not title:
        return True
    if title.endswith((".md", ".pdf", ".txt", ".doc", ".docx")):
        return True
    if re.match(r"^[A-Za-z][A-Za-z0-9 :,\-']{6,}", title):
        return True
    return bool(re.match(r"^(Chapter|chapter|handbook|manual|standard|general)_", title))


def strip_book_prefix(title: str) -> str:
    """剥掉书名前缀，只留章/专题部分。

    `机械设计基础（第6版） · 第11章 齿轮传动` → `第11章 齿轮传动`
    `机械原理复习全书（机构·运动） · 第3章 平面连杆机构` → `第3章 平面连杆机构`
    """
    if " · " in title:
        tail = title.split(" · ")[-1].strip()
        if tail:
            return tail
    return title


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, course_uuid, kp_id, title, filename, license from mm_knowledge_document")).all()

        # ---------- 1. 机械臂资料迁入机械原理 y13 ----------
        robot_kp = session.exec(
            text("select id from mm_knowledge_point where course_uuid=:c and code=:k").bindparams(
                c=THEORY, k=ROBOT_TARGET_KP)).one_or_none()
        robot_docs = [d for d in docs if d[1] == ROBOT]
        print(f"=== ① 机械臂课 {len(robot_docs)} 份资料 → 机械原理 {ROBOT_TARGET_KP} ===")
        for doc_id, _cu, _kp, title, _f, _l in robot_docs:
            print(f"  doc{doc_id} {str(title)[:40]}")
        if robot_kp:
            print(f"  目标知识点 id={robot_kp[0]}")
        else:
            print("  !! 找不到 y13 知识点，跳过迁移")

        # ---------- 2. 待清引用 ----------
        print("\n=== ② 清悬空引用与空壳课程数据 ===")
        for name, course in [("主课程（已空）", MAIN), ("机械臂课", ROBOT), ("已删孤儿课程", GHOST)]:
            counts = {}
            for table in ("mm_learning_resource", "mm_learning_path", "mm_learning_path_step",
                          "mm_agent_run", "mm_quiz_attempt", "mm_mastery_record",
                          "mm_quiz_item", "mm_knowledge_point", "mm_chapter"):
                try:
                    if table == "mm_chapter":
                        row = session.exec(text("select id from mm_course where course_uuid=:c").bindparams(
                            c=course)).one_or_none()
                        n = session.exec(text("select count(*) from mm_chapter where course_id=:i").bindparams(
                            i=row[0])).one()[0] if row else 0
                    else:
                        n = session.exec(text(f"select count(*) from {table} where course_uuid=:c").bindparams(
                            c=course)).one()[0]
                    if n:
                        counts[table] = n
                except Exception:
                    pass
            print(f"  {name} {course[:14]}：{counts}")

        # ---------- 3. 来源痕迹 ----------
        print("\n=== ③ 来源痕迹 ===")
        print(f"  filename 非空 {sum(1 for d in docs if d[4])} 份 → 清空")
        print(f"  license  非空 {sum(1 for d in docs if d[5])} 份 → 清空")
        st = Counter(str(r[0]) for r in session.exec(text("select source_type from mm_knowledge_document")).all())
        print(f"  source_type 非空 {sum(st.values())} 份（{dict(st)}）→ 清空")

        # 每份资料的新标题：原始文件名/英文书名 → 知识点名；其余剥掉书名前缀
        new_titles: dict[int, str] = {}
        raw_count = 0
        for doc_id, course, kp_id, title, _f, _l in docs:
            title = str(title or "")
            if is_raw_filename(title):
                kp_title = None
                if kp_id:
                    row = session.exec(text("select title from mm_knowledge_point where id=:i").bindparams(
                        i=kp_id)).one_or_none()
                    if row:
                        kp_title = str(row[0])
                if not kp_title:
                    row = session.exec(text("select title from mm_course where course_uuid=:c").bindparams(
                        c=course)).one_or_none()
                    kp_title = str(row[0]) if row else "机械知识"
                new_titles[doc_id] = kp_title
                raw_count += 1
            else:
                new_titles[doc_id] = strip_book_prefix(title)

        # 撞名的加序号消歧：剥掉书名后十几份资料会都叫「第11章 齿轮传动」，
        # UI 上分不出来，序号只用于区分、不含来源信息
        collisions = Counter(new_titles.values())
        seen: dict[str, int] = defaultdict(int)
        for doc_id in sorted(new_titles, key=lambda i: (new_titles[i], i)):
            name = new_titles[doc_id]
            seen[name] += 1
            if collisions[name] > 1:
                new_titles[doc_id] = f"{name} {seen[name]}"

        print(f"  title 是原始文件名/英文书名 {raw_count} 份 → 改成知识点名")
        print(f"  title 剥书名前缀 {len(docs) - raw_count} 份 → 只留章/专题")
        print(f"  撞名需加序号的知识点名：{sum(1 for v in collisions.values() if v > 1)} 个，"
              f"涉及 {sum(v for v in collisions.values() if v > 1)} 份")
        print("  样例：")
        for doc_id in list(new_titles)[:16]:
            old = str(next(d[3] for d in docs if d[0] == doc_id) or "")
            print(f"    doc{doc_id:5d} {old[:32]:34s} → {new_titles[doc_id][:32]}")

        # 引用快照
        resources = session.exec(text("select id, citations from mm_learning_resource")).all()
        cite_dirty = 0
        for res_id, citations in resources:
            if not citations:
                continue
            try:
                data = json.loads(citations) if isinstance(citations, str) else citations
            except Exception:
                continue
            if not isinstance(data, list):
                continue
            if any("title" in item or "license" in item or "source_type" in item
                   for item in data if isinstance(item, dict)):
                cite_dirty += 1
        print(f"  citations 带来源字段 {cite_dirty} 条资源 → 剥掉 title/license/source_type")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        # ① 机械臂资料迁入机械原理
        if robot_kp:
            for doc_id, _cu, _kp, _t, _f, _l in robot_docs:
                session.exec(
                    text("update mm_knowledge_document set course_uuid=:c, kp_id=:k where id=:i").bindparams(
                        c=THEORY, k=robot_kp[0], i=doc_id))
                session.exec(
                    text("update mm_knowledge_chunk set course_uuid=:c, kp_id=:k where document_id=:i").bindparams(
                        c=THEORY, k=robot_kp[0], i=doc_id))
            session.commit()

        # ② 删三门课的全部数据（先子表后主表）
        for course in (MAIN, ROBOT, GHOST):
            course_row = session.exec(text("select id from mm_course where course_uuid=:c").bindparams(
                c=course)).one_or_none()
            course_id = course_row[0] if course_row else None
            for table in ("mm_quiz_attempt", "mm_mastery_record", "mm_learning_path_step",
                          "mm_learning_path", "mm_learning_resource", "mm_agent_run",
                          "mm_quiz_item", "mm_knowledge_chunk", "mm_knowledge_document",
                          "mm_knowledge_point", "mm_chunk_vector"):
                try:
                    session.exec(text(f"delete from {table} where course_uuid=:c").bindparams(c=course))
                except Exception:
                    pass
            session.commit()
            if course_id:
                session.exec(text("delete from mm_chapter where course_id=:i").bindparams(i=course_id))
                session.exec(text("delete from mm_course where id=:i").bindparams(i=course_id))
                session.commit()
            print(f"已删除课程 {course[:20]}")

        # ③ 剥来源痕迹
        session.exec(text("update mm_knowledge_document set filename='' where filename<>''"))
        session.exec(text("update mm_knowledge_document set license='' where license<>''"))
        session.exec(text("update mm_knowledge_document set source_type='' where source_type<>''"))
        for doc_id, new in new_titles.items():
            session.exec(text("update mm_knowledge_document set title=:t where id=:i").bindparams(t=new, i=doc_id))
        session.commit()
        print(f"已改写 {len(new_titles)} 份资料的标题")

        # 引用快照剥来源
        cleaned = 0
        for res_id, citations in resources:
            if not citations:
                continue
            try:
                data = json.loads(citations) if isinstance(citations, str) else citations
            except Exception:
                continue
            if not isinstance(data, list):
                continue
            changed = False
            for item in data:
                if not isinstance(item, dict):
                    continue
                for key in ("title", "license", "source_type", "filename"):
                    if key in item:
                        del item[key]
                        changed = True
            if changed:
                session.exec(
                    text("update mm_learning_resource set citations=:c where id=:i").bindparams(
                        c=json.dumps(data, ensure_ascii=False), i=res_id))
                cleaned += 1
        session.commit()
        print(f"已剥掉 {cleaned} 条资源的引用来源字段")

        # 重建索引（资料换过课程）
        print(f"重建索引：{indexing.index_course(session, THEORY)}")

        # ---------- 终态核验 ----------
        print("\n=== 终态 ===")
        for label, sql in [
            ("课程", "select count(*) from mm_course"),
            ("资料", "select count(*) from mm_knowledge_document"),
            ("分块", "select count(*) from mm_knowledge_chunk"),
            ("filename 非空", "select count(*) from mm_knowledge_document where filename<>''"),
            ("license 非空", "select count(*) from mm_knowledge_document where license<>''"),
            ("source_type 非空", "select count(*) from mm_knowledge_document where source_type<>''"),
            ("citations 残留来源", "select count(*) from mm_learning_resource where citations like '%\"license\"%' or citations like '%\"title\"%'"),
            ("title 是文件名", "select count(*) from mm_knowledge_document where title like '%.md' or title like '%.pdf'"),
            ("孤儿分块", "select count(*) from mm_knowledge_chunk k where not exists (select 1 from mm_knowledge_document d where d.id=k.document_id)"),
            ("孤儿资料 kp", "select count(*) from mm_knowledge_document d where d.kp_id is not null and not exists (select 1 from mm_knowledge_point p where p.id=d.kp_id)"),
            ("title 重复的组", "select count(*) from (select title from mm_knowledge_document group by title having count(*)>1)"),
            ("仍带书名前缀", "select count(*) from mm_knowledge_document where title like '% · %'"),
        ]:
            print(f"  {label:16s} {session.exec(text(sql)).one()[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
