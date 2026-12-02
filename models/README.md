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
