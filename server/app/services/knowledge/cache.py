"""检索缓存失效的统一入口（Knowledge Engine 2.0）。

三路语义召回依赖两类进程内缓存：
1. ``scope`` 可见集合缓存（知识点 / 内容 id 集合）；
2. 三粒度向量矩阵缓存（知识点 / 知识单元 / 语义片段）。

任何改变内容、关联、课程/知识点状态或向量的写操作都必须调用
:func:`invalidate_retrieval`，避免旧可见集合或旧矩阵继续被检索使用。
"""

from __future__ import annotations

from typing import Iterable


def invalidate_retrieval(
    course_uuids: Iterable[str] | None = None,
    *,
    affects_global: bool = True,
    vectors_changed: bool = False,
) -> None:
    """清空检索缓存。

    参数保留课程范围语义（调用方按影响范围传入）；当前实现统一清理全部可见集合
    与全部向量矩阵缓存——缓存只保存 id 索引与全库唯一矩阵，清理成本低且不会
    出现"改了 A 课、B 课仍读到旧可见集合"的跨课程遗漏。
    """
    from app.services.knowledge import retrieval, scope as scope_mod, vector_index

    scope_mod.clear_scope_cache()
    vector_index.invalidate_cache()
    retrieval.clear_plan_cache()


__all__ = ["invalidate_retrieval"]
