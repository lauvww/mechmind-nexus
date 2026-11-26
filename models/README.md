# 本地向量模型

## granite-embedding-97m-multilingual-r2

「机理智枢」的语义检索用一个**本地 ONNX 模型**，不依赖任何远程 embedding API。

| 项 | 值 |
|---|---|
| 模型 | `ibm-granite/granite-embedding-97m-multilingual-r2` |
| 来源 | https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2 |
| 许可证 | **Apache-2.0**（可商用、可再分发，无 AGPL 义务） |
| 架构 | ModernBERT，12 层，隐藏维 384，1.8 亿词表 180K |
| 参数 | 97M（int8 量化后的 ONNX 文件 93.7 MB） |
| 输出 | 384 维 float32，**CLS pooling + L2 归一化** |
| 上下文 | 32,768 token（本项目截断到 512，实测全库最长分块 407 token） |
| 语言 | 200+ 语言，其中中文/英文等 52 种为「增强支持」 |
| 运行时 | `onnxruntime` + `tokenizers`（纯 CPU，无需 GPU） |

### 为什么选它

1. **中文 + 跨语言**：语料约 40% 是英文（MatEdU / NASA / LibreTexts 等），
   学生用中文提问。纯 BM25 下这批资料对中文提问等于不存在（见
   `docx/知识库与RAG语料.md` §5.1 的实测）。这个模型在 52 种语言上有显式的
   跨语言检索训练，中文问 → 英文段落能直接命中。
2. **尺寸合适**：384 维 × 29,432 块 = 约 45 MB 向量；97M 参数在 3.9GB 内存的
   机器上能跑（载入后 RSS 约 400 MB）。
3. **同尺寸最强检索质量**：Multilingual MTEB Retrieval 60.3，同参数量级次优
   （multilingual-e5-small）只有 50.9。**这是模型卡数字，不是本机成绩**——
   本机实测效果见 `data/processed/embedding/_BENCHMARK.md`。
4. **Apache-2.0**：比赛提交与后续分发无授权障碍。

### 不选的东西

- **ChromaDB / FAISS / sentence-transformers**：违反项目技术红线
  （运行时依赖保持轻可移植）。向量存 SQLite BLOB，检索用 numpy 矩阵乘法。
- **远程 embedding API**：`mm_llm_provider` 表现在为空，等于从未启用；
  且每条查询都要编码，不能依赖"配了才有"的路径。
- **全精度 `onnx/model.onnx`（390 MB）**：本机内存装不下，且 int8 版实测
  检索效果无差异。
- **`model.safetensors`（195 MB）**：PyTorch 权重，运行时用不到，不下载。

## 文件清单

```
models/granite-embedding-97m-multilingual-r2/
├── model_quint8.onnx   93.7 MB  int8 量化 ONNX（HF 上的 onnx/model_quint8_avx2.onnx）
├── tokenizer.json      24.1 MB  180K 词表分词器
├── config.json          1.2 KB  ModernBERT 结构参数
└── README.md                   本文件
```

`model_quint8.onnx` 的文件名做了简化：HF 仓库里叫 `model_quint8_avx2.onnx`，
`avx2` 指量化时按 AVX2 指令集优化，与本机（AMD Ryzen 7 6800H）匹配。

**这三个文件不进 git**（见根 `.gitignore` 的 `models/**/*.onnx` 等规则），
用下面的脚本获取。

## 下载与校验

```bash
# HF 直连不通，先走代理
export https_proxy=http://$(ip route show default | awk '{print $3}'):7897

# 下载 + sha256 校验（已存在则跳过）
.venv/bin/python scripts/fetch_embedding_model.py

# 只校验
.venv/bin/python scripts/fetch_embedding_model.py --check
```

脚本内置 sha256（本机实测下载后计算），校验不过会明确报错而不是静默使用。
模型升级（例如 R3）后 sha 必然变化，用 `--update-lock` 打印新值并更新脚本。

## 建向量索引

```bash
# 全库（实测约 16 分钟，可中断续跑）
.venv/bin/python scripts/build_vector_index.py --all

# 只看状态
.venv/bin/python scripts/build_vector_index.py --status
```

向量写在 SQLite 的 `mm_chunk_vector` 表（`chunk_id` 主键，
`vector` 为 float32 BLOB，1,536 B/块）。换模型后 `model` 字段不匹配，
旧向量会被自动忽略并需要用 `--rebuild` 重算——**不同模型的向量不能混算余弦**。

## 内存与线程（本机硬约束）

这台机器只有 3.9 GB 内存，实测：

| 配置 | 结果 |
|---|---|
| `intra_op_num_threads=16` + batch=32 | **OOM 被 kill（exit 137）** |
| `intra_op_num_threads=8` + batch=16 + 补齐 | 可用，但**向量会被 pad 污染**（见下） |
| `intra_op_num_threads=8` + batch=1 + 长度分桶 | **采用**：30 块/秒，峰值 496 MB |
| 关闭 ONNX CPU 内存池（`enable_cpu_mem_arena=False`） | RSS 从 660 MB 降到 420 MB，吞吐不变 |

线程固定 8，在 `server/app/config.py` 的 `embedding_threads`。

### ⚠️ 批大小必须是 1（实测踩到的量化缺陷）

这份 `model_quint8.onnx` 用的是**逐张量动态量化**：激活值按整个张量算一个
scale，所以**同一个文本只要和别的文本同处一个批，CLS 向量就会变**——
不是"略有噪声"，是排序被改写：

| 对比 | 同一块的向量余弦 | 30 条查询 top-10 重合率 |
|---|---|---|
| batch=1 vs batch=8（等长、无 padding） | 0.942 ~ 0.998 | 最低 50%，均值 84% |

另外 `tokenizer.json` 自带 `"padding": {"strategy": "BatchLongest"}`，
不显式 `no_padding()` 时 `encode_batch` 会把短文本补到批内最长，
而这份导出的 attention_mask **没能真正屏蔽 pad**（把 mask 置 0 而 input_ids
不变，输出 CLS 余弦 0.96）。两者叠加时 top-10 重合率只有 73%。

现在的实现（`embedding_local.encode`）：
1. `tokenizer.no_padding()`；
2. 按 token 长度分桶，桶内不补齐；
3. 生产批大小 `embedding_batch_size=1`。

batch=1 反而**更快**：实测 30 块/秒（补齐 batch=16 只有 5 块/秒），
全库 29,432 块约 16 分钟；单条查询 19 ms。若以后换成全精度 ONNX，
这个限制应当重新实测确认。

