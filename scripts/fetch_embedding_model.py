#!/usr/bin/env python3
"""下载本地向量模型 granite-embedding-97m-multilingual-r2（带 sha256 校验）。

用法
----
    # 下载到项目内 models/ 目录（默认）
    .venv/bin/python scripts/fetch_embedding_model.py

    # 只校验已有文件，不下载（CI/部署自检）
    .venv/bin/python scripts/fetch_embedding_model.py --check

    # 强制重新下载
    .venv/bin/python scripts/fetch_embedding_model.py --force

    # 走企业代理（HF 直连在本机不通）
    export https_proxy=http://$(ip route show default | awk '{print $3}'):7897

只下载运行时真正需要的三个文件
------------------------------
    model_quint8.onnx   93 MB   int8 量化 ONNX（ONNX Runtime CPU 推理）
    tokenizer.json      25 MB   180K 词表多语分词器
    config.json        1.2 KB   模型结构参数（ModernBERT，384 维）

**不下载** ``model.safetensors``（195MB，PyTorch 权重，运行时用不到）与
``onnx/model.onnx``（390MB，全精度版；本机 3.9GB 内存跑不动也装不下）。

sha256 值来自本机实测文件的校验和，用于发现"下载被代理截断/被中间人改动"。
模型更新（R3）后 sha 必然不同，脚本会明确报错并提示用 ``--update-lock``
重新生成，不会静默加载来路不明的文件。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
DEFAULT_DIR = PROJ / "models" / "granite-embedding-97m-multilingual-r2"

REPO = "ibm-granite/granite-embedding-97m-multilingual-r2"
REVISION = "main"
BASE_URL = f"https://huggingface.co/{REPO}/resolve/{REVISION}"

# 本机实测的 sha256（2026-11-17 下载并跑通）
FILES: dict[str, dict] = {
    "model_quint8.onnx": {
        "size": 98247878,
        "sha256": "a6022dd8220ea6f6595562a1328ee216f4a94faa55362f2f4747c80f1e78772e",
        "url": f"{BASE_URL}/onnx/model_quint8_avx2.onnx",
        "note": "int8 量化 ONNX（ONNX Runtime CPU；avx2 变体是官方发布的名字）",
    },
    "tokenizer.json": {
        "size": 25301672,
        "sha256": "4f2842d568e2724370aec203652a42ac783c7937f8347a1a2cc7506d71f1582f",
        "url": f"{BASE_URL}/tokenizer.json",
        "note": "180K 词表多语分词器",
    },
    "config.json": {
        "size": 1216,
        "sha256": "de948b0bdc6f356afad7a84b276d8dd7e7fe10fb9add1bb5e610621c28e41ebc",
        "url": f"{BASE_URL}/config.json",
        "note": "ModernBERT 结构参数（12 层 / 384 维）",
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
    """校验文件大小与 sha256，返回 (是否通过, 说明)。"""
    if not path.is_file():
        return False, "文件不存在"
    actual_size = path.stat().st_size
    if size and actual_size != size:
        return False, f"大小不符（{actual_size} ≠ {size}）"
    actual = sha256_of(path)
    if actual != expected:
        return False, f"sha256 不符（{actual[:16]}… ≠ {expected[:16]}…）"
    return True, "校验通过"


def download(url: str, target: Path, expected_size: int) -> None:
    """下载到临时文件，完成后原子替换（中断不会留下半个文件）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    started = time.time()
    print(f"  下载 {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "mechmind-fetch/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - 固定 HF 域名
        total = int(response.headers.get("Content-Length") or expected_size or 0)
        written = 0
        with tmp.open("wb") as handle:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                written += len(block)
                if total:
                    pct = written * 100 // total
                    speed = written / max(1e-6, time.time() - started) / 1048576
                    print(
                        f"\r  {written / 1048576:6.1f}/{total / 1048576:.1f} MB "
                        f"({pct:3d}%) {speed:5.1f} MB/s",
                        end="",
                        flush=True,
                    )
    print()
    tmp.replace(target)


def _probe_proxy() -> str:
    return os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="下载/校验本地向量模型")
    parser.add_argument("--dir", default=str(DEFAULT_DIR), help="目标目录")
    parser.add_argument("--check", action="store_true", help="只校验，不下载")
    parser.add_argument("--force", action="store_true", help="强制重新下载")
    parser.add_argument(
        "--update-lock",
        action="store_true",
        help="下载后把实测 sha256 打印出来（用于更新脚本里的校验表）",
    )
    args = parser.parse_args(argv)

    target_dir = Path(args.dir)
    print(f"模型：{REPO}")
    print(f"目录：{target_dir}")
    proxy = _probe_proxy()
    print(f"代理：{proxy or '（未设置 https_proxy；HF 直连本机不通，请按需设置）'}")

    failures = 0
    for name, meta in FILES.items():
        path = target_dir / name
        ok, message = verify(path, meta["sha256"], meta["size"])
        if ok and not args.force:
            print(f"[跳过] {name}：已存在，{message}（{meta['size'] / 1048576:.1f} MB）")
            continue
        if args.check:
            print(f"[缺失] {name}：{message}")
            failures += 1
            continue

        print(f"[下载] {name}：{meta['note']}")
        try:
            download(meta["url"], path, meta["size"])
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"  失败：{exc}", file=sys.stderr)
            print(
                "  提示：本机 HF 直连不通，先执行\n"
                "    export https_proxy=http://$(ip route show default | awk '{print $3}'):7897",
                file=sys.stderr,
            )
            failures += 1
            continue

        ok, message = verify(path, meta["sha256"], meta["size"])
        print(f"  {message}")
        if not ok:
            failures += 1
            if args.update_lock:
                print(f"  实测 sha256 = {sha256_of(path)}")
        elif args.update_lock:
            print(f"  实测 sha256 = {sha256_of(path)}")

    if failures:
        print(f"\n{failures} 个文件未就绪。", file=sys.stderr)
        return 1

    total = sum(meta["size"] for meta in FILES.values())
    print(f"\n全部就绪：{total / 1048576:.1f} MB → {target_dir}")
    print("接下来：scripts/build_vector_index.py --all 建立分块向量索引")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
