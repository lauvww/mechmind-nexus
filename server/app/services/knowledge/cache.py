"""检索缓存失效的统一入口。

FTS5 统计缓存与向量 scope 视图都依赖同一份 ``scope_links`` 可见集合。任何改变
"哪些内容可见"或"内容正文"的写操作都必须同时清掉两份缓存，否则会出现一条
路径已更新、另一条仍返回旧结果的情况。

这里集中成一个函数，避免各写入口各自记得调用两个 ``invalidate_cache``。
"""

from __future__ import annotations

from typing import Iterable


def invalidate_retrieval(
    course_uuids: Iterable[str] | None = None,
    *,
    affects_global: bool = True,
    vectors_changed: bool = False,
) -> None:
    """清空与这些课程相关的检索缓存。

    - ``course_uuids is None``：全清。用于索引重建、批量导入、库结构变化这类
      "说不清影响了谁"的场景；
    - 给出集合：只清这些课程的课程范围、全部知识点范围，以及（默认）全库范围。
      这样教师改一门课的资料，不会把其它课程的可见集合缓存一起打掉。
    - ``affects_global=False`` 只用于"这次改动不会进入全库可见集合"的场景，
      例如给草稿课程导入备课资料：``scope_links`` 的全库范围只含已发布课程。
    - ``vectors_changed=True``：这次写操作删除/重建了向量行。必须清全库向量矩阵
      缓存；只清 scope 视图会让被删向量继续留在 ``_global_cache`` 里，SQLite
      复用 chunk id 时会拿到旧向量。只改可见性时保持 False，矩阵不重建。
    """
    from app.services.knowledge import fts_index, vector_index

    fts_index.invalidate_cache(course_uuids, affects_global=affects_global)
    if vectors_changed:
        vector_index.invalidate_cache()
    else:
        vector_index.invalidate_cache(course_uuids, affects_global=affects_global)


__all__ = ["invalidate_retrieval"]
