#!/usr/bin/env python3
"""清除知识库里的第三方来源痕迹（书名 / 文件名 / 许可 / 引用快照）。

为什么必须清
------------
用户 2026-11-17 定的「知识库纯净度」要求知识库只做最纯粹的知识点、不出现来源。
实测当前库里仍有 4 处暴露来源：

1. ``mm_knowledge_document.filename``（740/742 份）——原始文件名，
   如 ``nasa_tm_2007_214362_oil_lubricated_components.pdf``；
2. ``mm_knowledge_document.license``（59 份）——带出版社/机构名，
   如 ``CC-BY-4.0 / TU Delft OPEN Publishing``；前端对非空 license 会渲染来源标签；
3. ``mm_knowledge_document.title``（82 份）——38 份是原始文件名（``Chapter_01.md``），
   41 份是英文原书名（``Fracture Mechanics: An Engineering Primer``）；
4. ``mm_learning_resource.citations``（75 条）——已生成资源里存的引用快照，
   同样带书名与 license。

标题怎么重命名
--------------
**不写死一张表**，按「绑定的知识点 + 资料内容特征」推导，新标题只含知识点名和
资料类型，不含任何书名/机构/文件名：

- ``Chapter_10.md`` → 绑定 kp「齿轮传动」→ ``齿轮传动 · 教材``
- ``handbook_v1_p11.md`` → 绑定 kp「工业手册」+ 正文含「问答知识卡片」
  → ``工业手册 · 问答卡片``
- ``Fracture Mechanics: An Engineering Primer`` → 绑定 kp「断裂力学」
  → ``断裂力学 · 参考资料``

同一课程下重名的加序号（``工业手册 · 问答卡片 1`` …）。

许可信息不丢：合并版登记表在 ``docx/语料许可登记.md``（695 条），
满足 A3 官方「第三方素材显著标注」，但不出现在产品界面。

用法：
    python scripts/strip_source_traces.py            # 预览映射表
    python scripts/strip_source_traces.py --apply    # 写入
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

# 标题「已经干净」的判据：不含文件名后缀、不含连续 4 个以上拉丁字母、
# 不含出版社/机构关键词
LATIN = re.compile(r"[A-Za-z]{4,}")
FILE_EXT = re.compile(r"\.(md|pdf|txt|docx?|pptx?|rtf|csv|json|jsonl|tsv|yaml)$", re.I)
BRAND_WORDS = re.compile(
    r"NASA|LibreTexts|Pressbooks|MIT|OpenCourseWare|TU Delft|Delft|Edmonds|Oregon|"
    r"Open Oregon|MatEdU|Open Washington|SBCTC|muzing|matedu|hudong|教育部|出版社|"
    r"Publishing|University|College|Handbook|Manual|Primer|Reference Publication|"
    r"Lecture|Module|Introduction|Processes|Mechanics|Dynamics|Gearing|Blueprint|"
    r"Behavior|Testing|Hardenability|Diffusion|Hydraulics|Welding|Machining|"
    r"Elements|Design of|Fastener|Standard"
)



# 只去掉标题尾巴上的小瑕疵，不整段替换
TAIL_BLEMISH = re.compile(
    r"[（(][^）)]{0,20}(?:Word|PPT|Excel|OCR|扫描|全章|完整版|打印版)[^）)]{0,20}[）)]\s*$"
)


def light_clean(title: str) -> str:
    """标题只是带了格式/来源尾巴时，只去尾巴。"""
    return TAIL_BLEMISH.sub("", title).strip(" ·-—,，、")


def needs_rename(title: str) -> bool:
    if not title:
        return True
    if FILE_EXT.search(title):
        return True
    if LATIN.search(title):
        return True
    return bool(BRAND_WORDS.search(title))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(
            text("select id, course_uuid, kp_id, title, filename, license, raw_text from mm_knowledge_document")
        ).all()

        # 知识点标题
        kp_titles: dict[int, str] = {}
        for kp_id, code, title in session.exec(
            text("select id, code, title from mm_knowledge_point")
        ).all():
            kp_titles[kp_id] = (title or "").strip() or (code or "").strip() or "知识点"

        plan: list[tuple[int, str, str, str]] = []  # (doc_id, 旧标题, 新标题, 依据)
        for doc_id, course_uuid, kp_id, title, filename, license_, raw in docs:
            old = str(title or "")
            if not needs_rename(old):
                continue
            # 先试「只去尾巴」：原标题是干净中文、只是带了格式/来源尾巴
            trimmed = light_clean(old)
            if trimmed and not needs_rename(trimmed):
                plan.append((doc_id, old, trimmed, "去尾巴"))
                continue
            # 用户 2026-11-18 定：标题只按知识点命名，不掺资料类型
            kp = kp_titles.get(kp_id, "综合知识")
            plan.append((doc_id, old, kp, f"kp={kp}"))

        # 同一课程内去重
        seen: dict[tuple[str, str], int] = {}
        final: list[tuple[int, str, str]] = []
        for doc_id, old, new, basis in plan:
            key = (str(session.exec(
                text("select course_uuid from mm_knowledge_document where id=:i").bindparams(i=doc_id)
            ).one()[0]), new)
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                new = f"{new} {seen[key]}"
            final.append((doc_id, old, new))

        print(f"资料 {len(docs)} 份 | 需改标题 {len(final)} 份")
        print(f"需清 filename {sum(1 for d in docs if (d[4] or '').strip())} 份")
        print(f"需清 license {sum(1 for d in docs if (d[5] or '').strip())} 份")
        print()
        print(f"{'doc':>6}  {'旧标题':<40}  →  {'新标题'}")
        print("-" * 96)
        for doc_id, old, new in final:
            print(f"{doc_id:>6}  {old[:40]:<40}  →  {new[:40]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for doc_id, _old, new in final:
            session.exec(
                text("update mm_knowledge_document set title=:t where id=:i").bindparams(t=new, i=doc_id)
            )
        session.exec(text("update mm_knowledge_document set filename='' where filename is not null"))
        session.exec(text("update mm_knowledge_document set license='' where license is not null"))
        session.commit()

        # 同步已生成资源里的引用快照
        rows = session.exec(
            text("select id, citations from mm_learning_resource where citations is not null and citations != ''")
        ).all()
        new_titles = {doc_id: new for doc_id, _old, new in final}
        fixed_res = 0
        fixed_cit = 0
        for res_id, blob in rows:
            try:
                citations = json.loads(blob)
            except Exception:
                continue
            if not isinstance(citations, list):
                continue
            changed = False
            for item in citations:
                if not isinstance(item, dict):
                    continue
                if item.get("license"):
                    item["license"] = ""
                    changed = True
                    fixed_cit += 1
                title = str(item.get("title") or "")
                if needs_rename(title):
                    doc_id = item.get("document_id")
                    if doc_id in new_titles:
                        item["title"] = new_titles[doc_id]
                    else:
                        item["title"] = "课程资料"
                    changed = True
                    fixed_cit += 1
            if changed:
                session.exec(
                    text("update mm_learning_resource set citations=:c where id=:i").bindparams(
                        c=json.dumps(citations, ensure_ascii=False), i=res_id
                    )
                )
                fixed_res += 1
        session.commit()
        print(f"\n写入完成：改标题 {len(final)} 份，清 filename/license 全部")
        print(f"同步引用快照：{fixed_res} 个资源、{fixed_cit} 条引用")

        # 复查
        left_title = sum(
            1
            for (title,) in session.exec(text("select title from mm_knowledge_document")).all()
            if needs_rename(str(title or ""))
        )
        left_file = session.exec(
            text("select count(*) from mm_knowledge_document where filename is not null and filename != ''")
        ).one()[0]
        left_lic = session.exec(
            text("select count(*) from mm_knowledge_document where license is not null and license != ''")
        ).one()[0]
        print(f"复查：仍暴露来源的标题 {left_title} | filename 非空 {left_file} | license 非空 {left_lic}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
