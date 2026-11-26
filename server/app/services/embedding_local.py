"""机理智枢：本地向量编码器（granite-embedding-97m-multilingual-r2）。

为什么是本地 ONNX 而不是远程 API：
- 远程 embedding 需要一个可用的 LLM 供应商（``mm_llm_provider`` 现在为空，
  等于从未真正启用），而检索的每条查询都要编码，不能用"配了才有"的路径；
- 本地模型可离线、零边际成本、不把学生的提问发到第三方。

模型事实（来自模型仓库，已在本机核对）：
- ModernBERT 12 层，隐藏维 384，1_Pooling 明确 ``pooling_mode_cls_token: true``
  → **必须取 ``out[:, 0, :]`` 做 CLS pooling**，不是 mean pooling；
- 1,536 B/块的 float32 向量，L2 归一化后余弦相似度等价于点积。

本机实测的性能与内存（AMD R7 6800H / 3.9GB）：
- 单条查询编码约 19 ms（p50）；模型载入后 RSS 约 420 MB，峰值 496 MB；
- 全库 29,432 块建索引约 16 分钟（30 块/秒左右）；
- ``intra_op_num_threads=16`` + batch=32 会被 OOM kill（exit 137），
  所以线程数与批大小都从配置读，默认固定 8 / 1（批大小为什么必须是 1，
  见 :meth:`LocalEmbedder.encode` 的说明）。

线程安全：ONNX Runtime 的 InferenceSession 本身允许并发 Run，但本项目
3.9GB 内存下并发会让峰值翻倍，因此编码调用用一把锁串行化；uvicorn 单进程，
检索是请求-响应式，串行化的代价（每查询约 19 ms）远小于 OOM 的代价。
"""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)

# 模型标识：换模型后旧向量必须重建，写入 mm_chunk_vector.model 供校验
MODEL_NAME = "ibm-granite/granite-embedding-97m-multilingual-r2"
EMBEDDING_DIM = 384
# 分块正文最长 1,127 字符（实测全库最大），512 token 已完全覆盖；
# 查询也可能很长（学生粘贴整段题目），同样截断到 512。
MAX_TOKENS = 512
# 模型自带的特殊 token（tokenizer.json 的 post_processor 自动加 BOS/EOS）
# 注意：**不要**用这个 pad_id 手工补齐 batch——这份 quint8 导出的 attention_mask
# 挡不住 pad 位置的激活，补齐会污染 CLS 向量（详见 encode() 的说明）。
_PAD_ID = 179935


class EmbeddingUnavailable(RuntimeError):
    """本地模型不可用（文件缺失、依赖缺失、加载失败）。

    调用方（检索）捕获后必须**明确降级到 BM25** 并打日志，
    不能悄悄返回空向量让语义检索形同虚设。
    """


class LocalEmbedder:
    """ONNX 编码器单例（懒加载）。

    ``encode`` 返回 ``(n, 384)`` 的 float32 数组，已 L2 归一化；
    空文本 / 纯空白文本返回全零行（不进模型，避免模型对空串给出
    与其他文本异常高的相似度——实测空串向量与任意中文的余弦约 0.6）。
    """

    def __init__(
        self,
        model_dir: Path | str,
        *,
        threads: int = 8,
        batch_size: int = 16,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.threads = threads
        self.batch_size = batch_size
        self._session = None  # ort.InferenceSession
        self._tokenizer = None  # tokenizers.Tokenizer
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()
        self._load_error: Optional[str] = None

    # ------------------------------------------------------------------
    # 路径与状态
    # ------------------------------------------------------------------

    @property
    def model_path(self) -> Path:
        return self.model_dir / "model_quint8.onnx"

    @property
    def tokenizer_path(self) -> Path:
        return self.model_dir / "tokenizer.json"

    def files_present(self) -> bool:
        return self.model_path.is_file() and self.tokenizer_path.is_file()

    @property
    def loaded(self) -> bool:
        return self._session is not None

    # ------------------------------------------------------------------
    # 懒加载
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        if self._session is not None:
            return
        with self._load_lock:
            if self._session is not None:
                return
            if self._load_error is not None:
                raise EmbeddingUnavailable(self._load_error)
            try:
                self._load()
            except Exception as exc:  # noqa: BLE001 - 任何加载失败都要变成可判定的降级
                # 缓存错误信息：避免每个请求都重试一次 93MB 的模型加载
                self._load_error = f"本地向量模型加载失败：{exc}"
                logger.warning("%s（检索将退回 BM25）", self._load_error)
                raise EmbeddingUnavailable(self._load_error) from exc

    def _load(self) -> None:
        if not self.files_present():
            raise FileNotFoundError(
                f"模型文件不存在：{self.model_path} 或 {self.tokenizer_path}"
                "（运行 scripts/fetch_embedding_model.py 下载）"
            )
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:  # pragma: no cover - 依赖缺失属部署问题
            raise ImportError(
                "本地向量检索需要 onnxruntime 与 tokenizers（见 requirements-embedding.txt）"
            ) from exc

        options = ort.SessionOptions()
        # 固定线程数：本机 3.9GB 内存，实测 16 线程 + batch=32 会被 OOM kill
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # 关闭 CPU 内存池：默认开启时 ORT 会常驻约 240MB 的复用池（实测 420MB → 660MB），
        # 而本机长期只有 1GB 左右可用内存，且检索是低频调用，复用池没有任何收益。
        # 实测关闭后吞吐不变（15.3 vs 18.4 块/秒），稳态内存从 660MB 降到 420MB。
        options.enable_cpu_mem_arena = False
        session = ort.InferenceSession(
            str(self.model_path), options, providers=["CPUExecutionProvider"]
        )

        tokenizer = Tokenizer.from_file(str(self.tokenizer_path))
        tokenizer.enable_truncation(max_length=MAX_TOKENS)
        # 必须显式关掉 padding：tokenizer.json 自带
        # ``"padding": {"strategy": "BatchLongest", "pad_id": 179935}``，
        # 不关的话 ``encode_batch`` 会把批内所有序列补到最长的那条——
        # 实测这让"按长度分桶"彻底失效（桶 key 变成补齐后的长度），
        # 且 pad 内容会渗进 CLS 向量（见 encode() 的说明）。
        tokenizer.no_padding()

        self._session = session
        self._tokenizer = tokenizer
        logger.info(
            "本地向量模型已载入：%s（threads=%s, batch=%s）",
            MODEL_NAME,
            self.threads,
            self.batch_size,
        )

    # ------------------------------------------------------------------
    # 编码
    # ------------------------------------------------------------------

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        """把文本编码成 L2 归一化的 384 维向量。

        - 空文本返回零向量（不送进模型）；
        - **按 token 长度精确分桶后批量前向**，桶内等长、不做 padding；
        - 返回 float32 ``(len(texts), 384)``；空输入返回 ``(0, 384)``。

        为什么不是"补齐到批内最长再前向"
        ----------------------------------
        实测量化后的 ONNX 在序列被补齐时，**同一个文本的 CLS 向量会变**：
        「滚动轴承的失效形式」单独编码与补齐到 8/16/32 token 后编码，
        CLS 余弦只有 0.982~0.986；把最后几个 token 的 attention_mask 置 0
        而不改变 input_ids，输出同样变化（余弦 0.960）。也就是说这份
        quint8 导出**没有真正屏蔽被 pad 的位置**，pad 内容会渗进 CLS。

        后果不是"略有噪声"而是排序被改写：拿 800 个真实分块对比
        「补齐到批内最长 batch=16」与「逐条无 padding」两种编码，同一块的
        向量余弦均值 0.966、最低 0.914，30 条查询的 top-10 重合率**只有 73%**
        （最差 40%）。同时补齐还会把短文本拖到长文本的长度上，
        吞吐从 25 块/秒掉到 5 块/秒。

        所以这里按 token 长度分桶（同一桶内长度完全一致，天然不需要 padding），
        桶内再按 ``batch_size`` 切批。实测 25~30 块/秒、峰值内存 496MB，
        且与逐条编码的向量**完全一致**（同桶内同一文本两次前向 bit 级相同）。
        """
        items = list(texts)
        if not items:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)

        self._ensure_loaded()
        out = np.zeros((len(items), EMBEDDING_DIM), dtype=np.float32)

        # 只对非空文本编码，其余保持零向量
        dirty = [i for i, text in enumerate(items) if text and text.strip()]
        if not dirty:
            return out

        assert self._session is not None and self._tokenizer is not None
        with self._lock:
            # 先分词（廉价），再按 token 长度分桶
            encoded = self._tokenizer.encode_batch([items[i] for i in dirty])
            buckets: dict[int, list[tuple[int, int]]] = {}
            for position, row in enumerate(encoded):
                buckets.setdefault(len(row.ids), []).append((position, dirty[position]))

            for length in sorted(buckets):
                members = buckets[length]
                for start in range(0, len(members), self.batch_size):
                    part = members[start : start + self.batch_size]
                    positions = [position for position, _ in part]
                    input_ids = np.array(
                        [encoded[position].ids for position in positions], dtype=np.int64
                    )
                    attention = np.array(
                        [encoded[position].attention_mask for position in positions],
                        dtype=np.int64,
                    )
                    hidden = self._session.run(
                        None, {"input_ids": input_ids, "attention_mask": attention}
                    )[0]
                    # CLS pooling：模型卡与 1_Pooling/config.json 都指定 cls_token
                    pooled = hidden[:, 0, :].astype(np.float32, copy=False)
                    norms = np.linalg.norm(pooled, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    out[[dirty_index for _, dirty_index in part]] = pooled / norms
        return out

    def encode_one(self, text: str) -> np.ndarray:
        """编码单条文本，返回 ``(384,)``。"""
        return self.encode([text])[0]

    def close(self) -> None:
        """释放会话（测试与 CLI 用；进程退出时由 OS 回收）。"""
        with self._load_lock:
            self._session = None
            self._tokenizer = None
            self._load_error = None


_embedder: Optional[LocalEmbedder] = None
_embedder_lock = threading.Lock()


def get_embedder() -> LocalEmbedder:
    """进程内单例（首次调用才载入模型，不拖慢服务启动）。"""
    global _embedder
    with _embedder_lock:
        if _embedder is None:
            from app.config import settings

            _embedder = LocalEmbedder(
                settings.embedding_path,
                threads=settings.embedding_threads,
                batch_size=settings.embedding_batch_size,
            )
        return _embedder




def encode(texts: Sequence[str]) -> np.ndarray:
    """便捷入口：``encode(texts) -> (n, 384) float32``。"""
    return get_embedder().encode(texts)


def encode_one(text: str) -> np.ndarray:
    """便捷入口：编码单条文本，返回 ``(384,)``。"""
    return get_embedder().encode_one(text)


def available() -> bool:
    """模型是否可用（只看文件是否存在，不触发 400MB 的载入）。"""
    return get_embedder().files_present()


def text_signature(text: str) -> str:
    """分块文本指纹（用于判断向量是否过期）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


__all__ = [
    "EMBEDDING_DIM",
    "LocalEmbedder",
    "MAX_TOKENS",
    "MODEL_NAME",
    "EmbeddingUnavailable",
    "available",
    "encode",
    "encode_one",
    "get_embedder",
    "text_signature",
]
