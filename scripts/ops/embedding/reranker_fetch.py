"""本地 Cross-Encoder 精排模型的下载与校验（Knowledge Engine 2.0）。

模型：``cross-encoder/mmarco-mMiniLMv2-L12-H384-v1``
许可：Apache-2.0（Hugging Face 模型卡核实，2026-12-15）
用途：独立于 Granite Embedding 的本地 ONNX Cross-Encoder，只做候选排序。

文件事实（下载后逐文件校验大小与 sha256，不靠模型名信任内容）：
- ``model_quint8_avx2.onnx`` 118,620,016 B  int8 量化 ONNX（CPU）
- ``tokenizer.json``         17,082,660 B  XLM-R 多语分词器
- ``config.json``                891 B  XLMRobertaForSequenceClassification 结构参数
- ``sentencepiece.bpe.model`` 5,069,051 B
- ``tokenizer_config.json``      435 B
- ``special_tokens_map.json``    239 B

网络：优先 Hugging Face；若配置了 ``https_proxy`` 或访问失败，回退 ModelScope
镜像（文件内容与 sha256 必须一致，校验不通过不接受）。脚本不打印任何密钥。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROJ = Path(__file__).resolve().parents[3]
DEFAULT_DIR = PROJ / "models" / "reranker-mmarco-mMiniLMv2-L12-H384"
HF_REPO = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
MS_REPO = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
MODEL_NAME = HF_REPO
MODEL_VERSION = "mMiniLMv2-L12-H384-v1-quint8"
LICENSE = "Apache-2.0"

FILES: dict[str, dict] = {
    "model_quint8_avx2.onnx": {
        "size": 118620016,
        "sha256": "6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b",
        "hf": f"https://huggingface.co/{HF_REPO}/resolve/main/onnx/model_quint8_avx2.onnx",
        "ms": f"https://www.modelscope.cn/api/v1/models/{MS_REPO}/repo?Revision=master&FilePath=onnx/model_quint8_avx2.onnx",
    },
    "tokenizer.json": {
        "size": 17082660,
        "sha256": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
        "hf": f"https://huggingface.co/{HF_REPO}/resolve/main/tokenizer.json",
        "ms": f"https://www.modelscope.cn/api/v1/models/{MS_REPO}/repo?Revision=master&FilePath=tokenizer.json",
    },
    "config.json": {
        "size": 891,
        "sha256": "cc2cfe51aa3fd759d21d21acf5dfd6994aa67a3c9210636d22e143699d336c77",
        "hf": f"https://huggingface.co/{HF_REPO}/resolve/main/config.json",
        "ms": f"https://www.modelscope.cn/api/v1/models/{MS_REPO}/repo?Revision=master&FilePath=config.json",
    },
    "sentencepiece.bpe.model": {
        "size": 5069051,
        "sha256": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
        "hf": f"https://huggingface.co/{HF_REPO}/resolve/main/sentencepiece.bpe.model",
        "ms": f"https://www.modelscope.cn/api/v1/models/{MS_REPO}/repo?Revision=master&FilePath=sentencepiece.bpe.model",
    },
    "tokenizer_config.json": {
        "size": 435,
        "sha256": "e7fbfbfa6347b4e414c1cee50d142e2c2f9a895dad68b068ae83a8b564c3837e",
        "hf": f"https://huggingface.co/{HF_REPO}/resolve/main/tokenizer_config.json",
        "ms": f"https://www.modelscope.cn/api/v1/models/{MS_REPO}/repo?Revision=master&FilePath=tokenizer_config.json",
    },
    "special_tokens_map.json": {
        "size": 239,
        "sha256": "378eb3bf733eb16e65792d7e3fda5b8a4631387ca04d2015199c4d4f22ae554d",
        "hf": f"https://huggingface.co/{HF_REPO}/resolve/main/special_tokens_map.json",
        "ms": f"https://www.modelscope.cn/api/v1/models/{MS_REPO}/repo?Revision=master&FilePath=special_tokens_map.json",
    },
}


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def verify(path: Path, expected: str, size: int) -> tuple[bool, str]:
    if not path.is_file():
        return False, "文件不存在"
    actual_size = path.stat().st_size
    if actual_size != size:
        return False, f"大小不符（{actual_size} ≠ {size}）"
    actual = sha256_of(path)
    if actual != expected:
        return False, f"sha256 不符（{actual[:16]}… ≠ {expected[:16]}…）"
    return True, "校验通过"


def _download(url: str, target: Path, expected_size: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "mechmind-reranker-fetch/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - 固定模型源
        with tmp.open("wb") as handle:
            copied = 0
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                copied += len(block)
                if expected_size and copied > expected_size * 2:
                    raise RuntimeError("下载内容超过预期大小")
    tmp.replace(target)


def fetch_reranker(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="下载/校验本地 Cross-Encoder 精排模型")
    parser.add_argument("--dir", default=str(DEFAULT_DIR))
    parser.add_argument("--check", action="store_true", help="只校验，不下载")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    target_dir = Path(args.dir)
    print(f"模型：{MODEL_NAME}")
    print(f"版本：{MODEL_VERSION}  许可：{LICENSE}")
    print(f"目录：{target_dir}")
    failures = 0
    for name, meta in FILES.items():
        path = target_dir / name
        ok, message = verify(path, meta["sha256"], meta["size"])
        if ok and not args.force:
            print(f"[跳过] {name}：已存在，{message}")
            continue
        if args.check:
            print(f"[缺失] {name}：{message}")
            failures += 1
            continue
        last_error: Exception | None = None
        for label, url in (("hf", meta["hf"]), ("modelscope", meta["ms"])):
            try:
                print(f"[下载] {name}（{label}，{meta['size'] / 1048576:.1f} MB）")
                _download(url, path, meta["size"])
                ok, message = verify(path, meta["sha256"], meta["size"])
                if not ok:
                    raise RuntimeError(message)
                print(f"  {message}")
                last_error = None
                break
            except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
                last_error = exc
                print(f"  {label} 失败：{exc}", file=sys.stderr)
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        if last_error is not None:
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(fetch_reranker())
