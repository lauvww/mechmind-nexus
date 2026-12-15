"""机理智枢：本地 Cross-Encoder 精排（Knowledge Engine 2.0，可选、可降级）。

模型：``cross-encoder/mmarco-mMiniLMv2-L12-H384-v1``（Apache-2.0；mMiniLMv2
多语言交叉编码器，支持中文/英文等 14 种语言；ONNX Runtime CPU 量化版）。
它与 Granite Embedding 完全独立：只接收（问题, 候选知识文本）对并输出相关度
排序分，不产生向量，不替代 Embedding，也不把分数当 Evidence 充分性概率。

约束与降级：
- 进程内单例，首次使用载入一次（模型/Tokenizers 只加载一次），不逐请求加载；
- 批量推理（批大小可配置）、推理并发上限（内存有限，默认 1）、最大长度 512；
- 支持 ``reranker_enabled=False`` 关闭；模型缺失/加载失败/推理异常/超时
  时返回 ``None``，检索自动退回多粒度向量融合顺序，不阻塞基础检索；
- 量化模型同批可能与逐条分数有少量差异（已实测排序稳定），因此默认批大小 4
  且按长度排序减少 padding；对需要严格可复现的对比可设 ``reranker_batch_size=1``。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)

RERANKER_MODEL_NAME = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
RERANKER_MODEL_VERSION = "mMiniLMv2-L12-H384-v1-quint8"
RERANKER_LICENSE = "Apache-2.0"
# 模型输入上限（配置字段 config.max_position_embeddings=514；实用截断 512）
RERANKER_DEFAULT_MAX_LENGTH = 512


class LocalCrossEncoder:
    """ONNX Cross-Encoder 单例（懒加载，失败缓存错误，自动降级）。"""

    def __init__(
        self,
        model_dir: Path | str,
        *,
        model_file: str = "model_quint8_avx2.onnx",
        tokenizer_file: str = "tokenizer.json",
        max_length: int = RERANKER_DEFAULT_MAX_LENGTH,
        batch_size: int = 8,
        threads: int = 1,
        concurrency: int = 1,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.model_file = model_file
        self.tokenizer_file = tokenizer_file
        self.max_length = max(16, int(max_length))
        self.batch_size = max(1, int(batch_size))
        self.threads = max(1, int(threads))
        self.timeout_seconds = float(timeout_seconds)
        self._semaphore = threading.BoundedSemaphore(max(1, int(concurrency)))
        self._session = None
        self._tokenizer = None
        self._input_names: set[str] = set()
        self._pad_id = 1
        self._load_lock = threading.Lock()
        self._load_error: Optional[str] = None
        self._last_infer_ms: float = 0.0

    @property
    def model_path(self) -> Path:
        return self.model_dir / self.model_file

    @property
    def tokenizer_path(self) -> Path:
        return self.model_dir / self.tokenizer_file

    def files_present(self) -> bool:
        return self.model_path.is_file() and self.tokenizer_path.is_file()

    @property
    def loaded(self) -> bool:
        return self._session is not None

    @property
    def load_error(self) -> Optional[str]:
        return self._load_error

    def _ensure_loaded(self) -> None:
        if self._session is not None:
            return
        with self._load_lock:
            if self._session is not None:
                return
            if self._load_error is not None:
                raise RuntimeError(self._load_error)
            try:
                self._load()
            except Exception as exc:  # noqa: BLE001 - 加载失败必须可降级
                self._load_error = f"本地精排模型加载失败：{exc}"
                logger.warning("%s（精排自动关闭，退回多粒度向量排序）", self._load_error)
                raise RuntimeError(self._load_error) from exc

    def _load(self) -> None:
        if not self.files_present():
            raise FileNotFoundError(
                f"精排模型文件不存在：{self.model_path} 或 {self.tokenizer_path}"
                "（运行 python scripts/ops/cli.py reranker-fetch 获取）"
            )
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:  # pragma: no cover
            raise ImportError("本地精排需要 onnxruntime 与 tokenizers") from exc
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # 与 Granite 编码器一致：关闭 CPU 内存池，限制常驻内存
        options.enable_cpu_mem_arena = False
        session = ort.InferenceSession(
            str(self.model_path), options, providers=["CPUExecutionProvider"]
        )
        tokenizer = Tokenizer.from_file(str(self.tokenizer_path))
        tokenizer.enable_truncation(max_length=self.max_length)
        pad_id = tokenizer.token_to_id("<pad>")
        self._pad_id = int(pad_id) if pad_id is not None else 1
        # 必须开启 padding 才能批量推理（Cross-Encoder 的 attention_mask 在
        # 非量化/量化导出中都正常生效；按批内最长补齐）。单条时长度=自身。
        tokenizer.enable_padding(pad_id=self._pad_id, pad_token="<pad>")
        self._input_names = {item.name for item in session.get_inputs()}
        self._session = session
        self._tokenizer = tokenizer
        logger.info(
            "本地精排模型已载入：%s（threads=%s, batch=%s, max_len=%s）",
            RERANKER_MODEL_NAME,
            self.threads,
            self.batch_size,
            self.max_length,
        )

    def warmup(self) -> bool:
        """启动时预热（只加载一次；文件缺失或失败不抛出，返回 False）。"""
        if not self.files_present():
            return False
        try:
            self._ensure_loaded()
            self.score_pairs("预热查询", ["预热候选文本"])
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("精排模型预热失败：%s", exc)
            return False

    def _run_batch(self, query: str, texts: Sequence[str]) -> np.ndarray:
        assert self._session is not None and self._tokenizer is not None
        encodings = self._tokenizer.encode_batch([(query, text) for text in texts])
        input_ids = np.array([enc.ids for enc in encodings], dtype=np.int64)
        attention = np.array([enc.attention_mask for enc in encodings], dtype=np.int64)
        feeds: dict[str, np.ndarray] = {}
        if "input_ids" in self._input_names:
            feeds["input_ids"] = input_ids
        if "attention_mask" in self._input_names:
            feeds["attention_mask"] = attention
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.array(
                [enc.type_ids for enc in encodings], dtype=np.int64
            )
        logits = self._session.run(None, feeds)[0]
        logits = np.asarray(logits, dtype=np.float32)
        if logits.ndim == 2 and logits.shape[1] == 1:
            return logits[:, 0]
        if logits.ndim == 2 and logits.shape[1] >= 2:
            return logits[:, 1]
        return logits.reshape(-1)

    def score_pairs(
        self, query: str, texts: Sequence[str], *, timeout: Optional[float] = None
    ) -> Optional[list[float]]:
        """给 (query, text) 对打分；失败/超时返回 None（由调用方降级）。"""
        items = [str(text or "") for text in texts]
        if not items:
            return []
        try:
            self._ensure_loaded()
        except Exception:  # noqa: BLE001
            return None
        timeout_value = self.timeout_seconds if timeout is None else float(timeout)
        if not self._semaphore.acquire(timeout=max(0.01, timeout_value)):
            logger.warning("精排推理等待超时（并发已满），本轮退回融合排序")
            return None
        started = time.time()
        try:
            # 按长度排序后分批，减少批内 padding；输出按原索引还原
            order = sorted(range(len(items)), key=lambda i: len(items[i]))
            scores = np.zeros((len(items),), dtype=np.float32)
            for start in range(0, len(order), self.batch_size):
                part = order[start : start + self.batch_size]
                batch_scores = self._run_batch(query, [items[i] for i in part])
                if batch_scores.shape[0] != len(part):
                    raise RuntimeError("精排输出数量与输入不一致")
                for local_index, original_index in enumerate(part):
                    scores[original_index] = float(batch_scores[local_index])
            self._last_infer_ms = (time.time() - started) * 1000.0
            return [float(value) for value in scores]
        except Exception as exc:  # noqa: BLE001
            logger.warning("精排推理失败，自动退回多粒度向量排序：%s", exc)
            return None
        finally:
            self._semaphore.release()

    def close(self) -> None:
        with self._load_lock:
            self._session = None
            self._tokenizer = None
            self._input_names = set()
            self._load_error = None


_reranker: Optional[LocalCrossEncoder] = None
_reranker_lock = threading.Lock()


def get_reranker() -> LocalCrossEncoder:
    """进程内单例（按配置构建；首次调用不立即加载，首次推理/预热才加载）。"""
    global _reranker
    with _reranker_lock:
        if _reranker is None:
            from app.config import settings

            model_dir = Path(settings.reranker_model_dir)
            if not model_dir.is_absolute():
                model_dir = (Path(__file__).resolve().parents[3] / model_dir).resolve()
            _reranker = LocalCrossEncoder(
                model_dir,
                model_file=settings.reranker_model_file,
                tokenizer_file=settings.reranker_tokenizer_file,
                max_length=settings.reranker_max_length,
                batch_size=settings.reranker_batch_size,
                threads=settings.reranker_threads,
                concurrency=settings.reranker_concurrency,
                timeout_seconds=settings.reranker_timeout_seconds,
            )
        return _reranker


def reset_reranker() -> None:
    """测试/重载用：释放单例。"""
    global _reranker
    with _reranker_lock:
        if _reranker is not None:
            _reranker.close()
        _reranker = None


def available() -> bool:
    try:
        return get_reranker().files_present()
    except Exception:  # noqa: BLE001
        return False


__all__ = [
    "LocalCrossEncoder",
    "RERANKER_LICENSE",
    "RERANKER_MODEL_NAME",
    "RERANKER_MODEL_VERSION",
    "available",
    "get_reranker",
    "reset_reranker",
]
