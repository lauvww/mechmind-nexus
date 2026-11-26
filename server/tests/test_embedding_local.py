"""本地编码器测试（真实模型，不是 mock）。

这些用例会真实加载 93MB 的 ONNX 模型（约 400MB 内存、1~2 秒）。
模型文件缺失时整体 skip，而不是让 CI 因缺资产变红。
"""

from __future__ import annotations

import numpy as np
import pytest

from app.config import settings
from app.services import embedding_local


@pytest.fixture(scope="module")
def embedder():
    """共享一个编码器实例（每次加载 400MB，不能逐用例加载）。

    批大小用生产配置（1）：这份 quint8 导出的前向结果依赖批大小，
    用别的批大小测出来的"批量顺序一致性"在生产上并不成立。
    """
    instance = embedding_local.LocalEmbedder(
        settings.embedding_path, threads=8, batch_size=settings.embedding_batch_size
    )
    if not instance.files_present():
        pytest.skip(f"本地向量模型缺失：{settings.embedding_path}")
    try:
        instance._ensure_loaded()
    except embedding_local.EmbeddingUnavailable as exc:  # pragma: no cover
        pytest.skip(str(exc))
    yield instance
    instance.close()


def test_embedding_dim_is_384(embedder):
    """输出维度必须是 384（模型 1_Pooling 配置的 word_embedding_dimension）。"""
    vectors = embedder.encode(["滚动轴承的失效形式"])
    assert vectors.shape == (1, 384)
    assert vectors.dtype == np.float32


def test_vectors_are_l2_normalised(embedder):
    """归一化后模长为 1（余弦相似度因此等价于点积）。"""
    vectors = embedder.encode(["齿轮传动", "Rockwell hardness test", "轴的强度计算"])
    norms = np.linalg.norm(vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


def test_same_text_gives_identical_vector(embedder):
    """同一文本重复编码结果一致（确定性推理）。"""
    first = embedder.encode(["带传动的弹性滑动"])[0]
    second = embedder.encode(["带传动的弹性滑动"])[0]
    assert np.allclose(first, second, atol=1e-6)


def test_chinese_and_english_both_encode(embedder):
    """中英文都能编码且互相之间不是零向量。"""
    zh, en = embedder.encode(["滚动轴承的寿命计算", "bearing life calculation"])
    assert np.linalg.norm(zh) > 0.9
    assert np.linalg.norm(en) > 0.9
    # 中英对应概念的相似度应显著高于无关文本
    unrelated = embedder.encode(["红烧肉的做法"])[0]
    assert float(np.dot(zh, en)) > float(np.dot(zh, unrelated))


def test_empty_text_returns_zero_vector(embedder):
    """空文本/纯空白返回零向量，且不参与模型前向。"""
    vectors = embedder.encode(["", "   ", "齿轮"])
    assert np.allclose(vectors[0], 0.0)
    assert np.allclose(vectors[1], 0.0)
    assert np.linalg.norm(vectors[2]) > 0.9


def test_batch_order_is_preserved(embedder):
    """批量编码时输出顺序必须与输入严格对应（否则向量会张冠李戴）。

    这条用例在 batch=16 + padding 的实现上曾真实失败过：补齐让每行的
    CLS 都被 pad 污染，同一文本单独编码与批量编码的余弦只有 0.98。
    现在编码器按 token 长度分桶、生产批大小为 1，输出应与逐条编码一致。
    """
    texts = ["齿轮", "轴", "轴承", "螺栓", "弹簧", "滚动轴承的寿命计算"]
    batch = embedder.encode(texts)
    for index, text in enumerate(texts):
        single = embedder.encode([text])[0]
        assert np.allclose(batch[index], single, atol=1e-5), text


def test_encode_empty_list(embedder):
    """空输入返回 (0, 384)，不能抛异常。"""
    assert embedder.encode([]).shape == (0, 384)


def test_truncation_handles_long_text(embedder):
    """超长文本被截断到 512 token，不会报错。"""
    long_text = "齿轮传动的失效形式包括轮齿折断、齿面点蚀和齿面磨损。" * 200
    vector = embedder.encode([long_text])
    assert vector.shape == (1, 384)
    assert np.linalg.norm(vector[0]) > 0.9


def test_missing_model_raises_clear_error(tmp_path):
    """模型文件缺失时抛 EmbeddingUnavailable（调用方据此降级），不静默返回空。"""
    missing = embedding_local.LocalEmbedder(tmp_path, threads=2, batch_size=2)
    assert missing.files_present() is False
    with pytest.raises(embedding_local.EmbeddingUnavailable):
        missing.encode(["任意文本"])


def test_signature_changes_with_text():
    """文本指纹随内容变化（向量过期检测依赖它）。"""
    assert embedding_local.text_signature("abc") == embedding_local.text_signature("abc")
    assert embedding_local.text_signature("abc") != embedding_local.text_signature("abd")
