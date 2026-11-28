"""检索缓存失效的统一入口。

BM25 索引与向量矩阵是两份独立缓存，但它们的可见性都来自同一份
``scope_links`` 查询。任何改变"哪些内容可见"或"内容正文"的写操作都必须
同时清掉两份缓存，否则会出现一条路径已更新、另一条仍返回旧结果的情况。

这里集中成一个函数，避免各写入口各自记得调用两个 ``invalidate_cache``。
"""

from __future__ import annotations


def invalidate_retrieval() -> None:
    """清空 BM25 与向量矩阵缓存。"""
    from app.services.knowledge import retrieval, vector_index

    retrieval.invalidate_cache()
    vector_index.invalidate_cache()


__all__ = ["invalidate_retrieval"]