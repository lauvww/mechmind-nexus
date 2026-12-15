# 本地向量模型

语义检索用本地 ONNX 模型，不依赖远程 embedding API。

| 项 | 值 |
|---|---|
| 模型 | `ibm-granite/granite-embedding-97m-multilingual-r2` |
| 许可 | Apache-2.0（可商用、可再分发） |
| 架构 | ModernBERT，12 层，隐藏维 384，词表 180K |
| 参数 | 97M（int8 量化 ONNX 约 94 MB） |
| 输出 | 384 维 float32，CLS pooling + L2 归一化 |
| 上下文 | 32,768 token（项目截断到 512） |
| 语言 | 200+，其中 52 种为增强支持 |
| 运行时 | `onnxruntime` + `tokenizers`，纯 CPU |

## 为什么是它

1. **中文跨语言**：语料含英文资料，学生用中文提问。这个模型在 52 种语言上有显式跨语言检索训练，中文问能命中英文段落（纯词法检索下这批资料对中文提问等于不存在）。
2. **尺寸合适**：384 维 × 21,523 块 ≈ 33 MB 向量；运行时 RSS 约 400 MB。
3. **Apache-2.0**：提交与分发无授权障碍。

不选：ChromaDB / FAISS / sentence-transformers（违反技术红线，向量存 SQLite BLOB + numpy 矩阵乘）；远程 embedding API（每条查询都要编码，不能走"配了才有"的路径）；全精度 ONNX（390 MB，内存装不下）与 safetensors（运行时用不到）。

## 文件

```
models/granite-embedding-97m-multilingual-r2/
├── model_quint8.onnx   94 MB   int8 量化 ONNX（HF 上叫 model_quint8_avx2.onnx）
├── tokenizer.json      24 MB   分词器
└── config.json         1.2 KB  ModernBERT 结构参数
```

这三个文件不进 git（见根 `.gitignore`），用下面的脚本获取。

## 下载与建索引

在项目根执行：

```bash
# 下载 + sha256 校验（已存在则跳过）
docker compose run --rm api python scripts/ops/cli.py model-fetch

# 只校验
docker compose run --rm api python scripts/ops/cli.py model-fetch --check

# 全库建索引（可中断续跑）
docker compose run --rm api python scripts/ops/cli.py index-build --all

# 只看状态
docker compose run --rm api python scripts/ops/cli.py index-status
```

向量写在 `mm_chunk_vector` 表（`vector` 为 float32 BLOB，1,536 B/块）。换模型后按 `model_name + model_version` 区分，旧向量不参与余弦——**不同模型的向量不能混算**。

## 批大小必须是 1

这份 ONNX 用逐张量动态量化，激活值按整个张量算一个 scale，所以**同一文本只要和别的文本同批，CLS 向量就会变**，不是略有噪声而是排序被改写：batch=1 与 batch=8（等长、无 padding）同一块的余弦 0.942~0.998，30 条查询的 top-10 重合率最低 50%、均值 84%。

`tokenizer.json` 还自带 `padding.strategy=BatchLongest`，不显式 `no_padding()` 时短文本会被补到批内最长，而这份导出的 attention_mask 没能真正屏蔽 pad。两者叠加时 top-10 重合率只有 73%。

`services/knowledge/embedding.py` 的 `encode()`：`no_padding()` + 按 token 长度分桶 +
生产批大小 1。batch=1 反而更快（空载 20–30 块/秒，补齐 batch=16 约 5 块/秒），单条查询约 19 ms。

服务进程线程数默认 1（`config.py` 的 `embedding_threads`）；批量建索引用
`index-build --threads 8`。提高线程数或批大小会显著抬高峰值，容器内有 OOM 风险。

---

# 本地 Cross-Encoder 精排模型（Knowledge Engine 2.0）

独立于 Granite Embedding，只用于多粒度候选排序，不产生向量、不作为 Evidence 概率。

| 项 | 值 |
|---|---|
| 模型 | `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` |
| 许可 | Apache-2.0（Hugging Face 模型卡核实，2026-12-15） |
| 架构 | XLM-RoBERTa 交叉编码器（mMiniLMv2-L12-H384，12 层 / 隐藏维 384 / XLMR 词表），多语言含中文 |
| 文件 | `model_quint8_avx2.onnx` 118,620,016 B（int8 量化，CPU）、`tokenizer.json` 17,082,660 B、`config.json`、`tokenizer_config.json`、`special_tokens_map.json`、`sentencepiece.bpe.model` |
| 校验 | 下载后逐文件大小 + sha256 校验（见 `scripts/ops/embedding/reranker_fetch.py`） |
| 目录 | `models/reranker-mmarco-mMiniLMv2-L12-H384/`（约 136 MB，不进 git，挂卷） |
| 运行时 | ONNX Runtime CPU；服务进程单例加载一次、批量推理默认 8、并发 1、最大长度 512；可 `MECHMIND_RERANKER_ENABLED=false` 关闭；缺失/失败/超时自动退回多粒度融合排序 |

## 获取与校验

```bash
docker compose run --rm api python scripts/ops/cli.py reranker-fetch
docker compose run --rm api python scripts/ops/cli.py reranker-fetch --check
```

脚本优先 Hugging Face，访问失败回退 ModelScope 镜像，但最终以固定 sha256 为准，不接受校验失败文件。
模型量化后同批与逐条推理存在少量分值差异（实测排序稳定），默认批大小 8；需要严格可复现比较时可把
`MECHMIND_RERANKER_BATCH_SIZE` 设为 1。

## 为什么不是 bge-reranker-base

选型时下载并实测了 `Xenova/bge-reranker-base`（`BAAI/bge-reranker-base` ONNX 转换，MIT 基础模型，
quantized ONNX 279 MB）：加载后进程 maxrss 约 515 MB；mMARCO 同条件约 264 MB。容器内存上限 1.5 GB，
Granite 本身已占约 420 MB，加三粒度矩阵约 140 MB；mMARCO 中文相关/无关得分分离度满足需求且为
1.5 GB 容器留出余量，因此选择 mMARCO，并保留关闭精排配置。
