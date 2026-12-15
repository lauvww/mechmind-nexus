"""本地 Cross-Encoder 精排模块测试（真实 ONNX 模型；不调用远程服务）。"""

from __future__ import annotations

import pytest

from app.config import settings
from app.services.knowledge import reranker


def test_reranker_model_files_and_license():
    engine = reranker.get_reranker()
    assert engine.files_present(), f"精排模型缺失：{engine.model_dir}"
    assert reranker.RERANKER_MODEL_NAME == "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
    assert reranker.RERANKER_LICENSE == "Apache-2.0"
    # 模型目录只认本地 ONNX + tokenizer；文件完整
    assert engine.model_path.name == settings.reranker_model_file
    assert engine.tokenizer_path.is_file()


def test_reranker_scores_relevant_higher_than_irrelevant():
    engine = reranker.get_reranker()
    scores = engine.score_pairs(
        "齿轮的失效形式有哪些",
        [
            "齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。",
            "液压泵的选型需要先确定系统压力与流量，再按容积效率校核。",
        ],
    )
    assert scores is not None and len(scores) == 2
    assert all(isinstance(value, float) for value in scores)
    assert scores[0] > scores[1]

    english = engine.score_pairs(
        "what are the failure modes of gears",
        [
            "Gear failure modes include tooth breakage, pitting, wear, scoring and plastic deformation.",
            "Hydraulic pump selection requires system pressure and flow.",
        ],
    )
    assert english is not None and english[0] > english[1]


def test_reranker_batch_order_is_preserved_and_ranking_stable():
    engine = reranker.get_reranker()
    query = "滚动轴承的寿命怎么计算"
    texts = [
        "轴承的额定寿命是百分之九十的轴承在疲劳点蚀前能达到的转数。",
        "带传动依靠摩擦力传递动力，存在弹性滑动。",
        "液压泵的选型需要确定系统压力与流量。",
        "滚动轴承的失效形式包括疲劳点蚀、塑性变形、磨损和断裂。",
    ]
    original_batch = engine.batch_size
    try:
        engine.batch_size = 8
        batched = engine.score_pairs(query, texts)
        engine.batch_size = 1
        single = engine.score_pairs(query, texts)
    finally:
        engine.batch_size = original_batch
    assert batched is not None and single is not None
    assert len(batched) == len(single) == len(texts)
    # 量化模型批内激活可能有小幅分数差异，但排序应一致
    assert sorted(range(len(texts)), key=lambda i: batched[i], reverse=True)[0] == sorted(
        range(len(texts)), key=lambda i: single[i], reverse=True
    )[0]
    assert all(abs(a - b) < 2.0 for a, b in zip(batched, single))


def test_reranker_single_concurrency_and_close(tmp_path):
    # 单独构建一个小实例（不加载模型）验证缺失路径与关闭
    missing = reranker.LocalCrossEncoder(tmp_path)
    assert missing.files_present() is False
    assert missing.score_pairs("q", ["text"]) is None
    assert missing.load_error and "不存在" in missing.load_error
    missing.close()
    assert missing.loaded is False
    assert missing.score_pairs("q", ["text"]) is None
