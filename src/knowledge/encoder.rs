//! Local Granite ONNX embedding encoder (single worker thread + bounded queue).
//!
//! Model: `model_quint8.onnx` + `tokenizer.json` (384-dim, CLS pooling on the
//! first token, L2 normalization, max 512 tokens, no padding, exact token-length
//! bucketing, production batch size = 1).

use std::collections::{BTreeMap, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

use ort::environment::Environment;
use ort::session::builder::GraphOptimizationLevel;
use ort::session::Session;
use ort::value::Tensor;
use tokenizers::{EncodeOptions, Tokenizer, TruncationParams};

use crate::config::Config;
use crate::error::{ApiError, ApiResult};

use super::{EMBEDDING_DIM, MAX_TOKENS};

static ORT_ENV: OnceLock<Environment> = OnceLock::new();

/// Locate the ONNX Runtime dynamic library shipped alongside the binary.
/// Order: explicit MECHMIND_ORT_LIB / ORT_DYLIB_PATH, then `../lib`,
/// `./lib` and the executable directory. Falls back to the runtime default
/// search path (LD_LIBRARY_PATH) when no explicit file is found.
pub(crate) fn ort_library_path() -> Option<PathBuf> {
    for key in ["MECHMIND_ORT_LIB", "ORT_DYLIB_PATH"] {
        if let Ok(value) = std::env::var(key) {
            let trimmed = value.trim();
            if !trimmed.is_empty() {
                let path = PathBuf::from(trimmed);
                if path.is_file() {
                    return Some(path);
                }
            }
        }
    }
    let exe = std::env::current_exe().ok()?;
    let dir = exe.parent()?;
    let candidates = [
        dir.join("libonnxruntime.so"),
        dir.join("libonnxruntime.so.1"),
        dir.join("../lib/libonnxruntime.so"),
        dir.join("../lib/libonnxruntime.so.1"),
        dir.join("lib/libonnxruntime.so"),
        dir.join("lib/libonnxruntime.so.1"),
    ];
    candidates.into_iter().find(|candidate| candidate.is_file())
}

/// Shared ONNX Runtime environment (ort allows only one per process).
pub(crate) fn shared_ort_env() -> Result<Environment, String> {
    if let Some(env) = ORT_ENV.get() {
        return Ok(env.clone());
    }
    let builder = match ort_library_path() {
        Some(path) => ort::init_from(&path)
            .map_err(|e| format!("加载 ONNX Runtime 动态库失败（{}）：{e}", path.display()))?,
        None => ort::init(),
    };
    let built = builder
        .with_name("mechmind")
        .with_telemetry(false)
        .build()
        .map_err(|e| format!("初始化 ONNX Runtime 环境失败：{e}"))?;
    match ORT_ENV.set(built.clone()) {
        Ok(()) => Ok(built),
        Err(_) => ORT_ENV
            .get()
            .cloned()
            .ok_or_else(|| "初始化 ONNX Runtime 环境失败".to_string()),
    }
}

/// Resolve a configured model directory against the working directory and
/// common project-relative locations.
pub(crate) fn resolve_model_dir(dir: &Path) -> PathBuf {
    if dir.is_absolute() {
        return dir.to_path_buf();
    }
    let mut candidates: Vec<PathBuf> = vec![dir.to_path_buf()];
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join(dir));
        if let Some(parent) = cwd.parent() {
            candidates.push(parent.join(dir));
        }
    }
    if let Some(manifest_dir) = option_env!("CARGO_MANIFEST_DIR") {
        let manifest = Path::new(manifest_dir);
        candidates.push(manifest.join(dir));
        if let Some(parent) = manifest.parent() {
            candidates.push(parent.join(dir));
        }
    }
    for candidate in &candidates {
        if candidate.join("model_quint8.onnx").is_file() || candidate.is_dir() {
            return candidate.clone();
        }
    }
    dir.to_path_buf()
}

pub(crate) fn build_session(model_path: &Path, threads: usize) -> Result<Session, String> {
    let env = shared_ort_env()?;
    let mut builder = Session::builder(&env)
        .map_err(|e| format!("创建 ONNX Runtime 会话构建器失败：{e}"))?
        .with_intra_threads(threads.max(1))
        .map_err(|e| format!("设置 ONNX 线程数失败：{e}"))?
        .with_inter_threads(1)
        .map_err(|e| format!("设置 ONNX 线程数失败：{e}"))?
        .with_optimization_level(GraphOptimizationLevel::All)
        .map_err(|e| format!("设置 ONNX 优化级别失败：{e}"))?
        .with_memory_pattern(false)
        .map_err(|e| format!("设置 ONNX 内存模式失败：{e}"))?
        .with_execution_providers([ort::ep::CPU::default().with_arena_allocator(false).build()])
        .map_err(|e| format!("设置 ONNX CPU 执行提供程序失败：{e}"))?;
    builder
        .commit_from_file(model_path)
        .map_err(|e| format!("加载 ONNX 模型失败（{}）：{e}", model_path.display()))
}

struct EncoderState {
    session: Session,
    tokenizer: Tokenizer,
    input_names: Vec<String>,
}

fn load_encoder(config: &Config) -> Result<EncoderState, String> {
    let dir = resolve_model_dir(&config.embedding_model_dir);
    let model_path = dir.join("model_quint8.onnx");
    let tokenizer_path = dir.join("tokenizer.json");
    if !model_path.is_file() || !tokenizer_path.is_file() {
        return Err(format!(
            "本地向量模型文件不存在：{} 或 {}",
            model_path.display(),
            tokenizer_path.display()
        ));
    }
    let session = build_session(&model_path, config.embedding_threads)?;
    let input_names = session
        .inputs()
        .iter()
        .map(|i| i.name().to_string())
        .collect();
    let tokenizer = tokenizers::from_file(&tokenizer_path)
        .map_err(|e| format!("加载 tokenizer 失败（{}）：{e}", tokenizer_path.display()))?;
    Ok(EncoderState {
        session,
        tokenizer,
        input_names,
    })
}

fn run_single(
    session: &mut Session,
    feeds: Vec<(String, ort::session::SessionInputValue<'_>)>,
) -> Result<Vec<f32>, String> {
    let outputs = session
        .run(feeds)
        .map_err(|e| format!("ONNX 推理失败：{e}"))?;
    let (_shape, data) = outputs[0]
        .try_extract_tensor::<f32>()
        .map_err(|e| format!("读取模型输出失败：{e}"))?;
    if data.len() < EMBEDDING_DIM {
        return Err(format!("模型输出维度不足：{}", data.len()));
    }
    // CLS pooling: first token of the first batch item.
    Ok(data[..EMBEDDING_DIM].to_vec())
}

fn warmup_session(session: &mut Session, input_names: &[String]) -> Result<(), String> {
    let shape = vec![1i64, 2i64];
    let mut feeds: Vec<(String, ort::session::SessionInputValue<'_>)> = Vec::new();
    for name in input_names {
        match name.as_str() {
            "input_ids" => {
                let tensor = Tensor::from_array((shape.clone(), vec![1i64, 2i64]))
                    .map_err(|e| e.to_string())?;
                feeds.push((name.clone(), tensor.into()));
            }
            "attention_mask" => {
                let tensor = Tensor::from_array((shape.clone(), vec![1i64, 1i64]))
                    .map_err(|e| e.to_string())?;
                feeds.push((name.clone(), tensor.into()));
            }
            "token_type_ids" => {
                let tensor = Tensor::from_array((shape.clone(), vec![0i64, 0i64]))
                    .map_err(|e| e.to_string())?;
                feeds.push((name.clone(), tensor.into()));
            }
            _ => {}
        }
    }
    let _ = run_single(session, feeds)?;
    Ok(())
}

fn encode_in_state(state: &mut EncoderState, texts: &[String]) -> Result<Vec<Vec<f32>>, String> {
    let count = texts.len();
    let mut out = vec![vec![0.0f32; EMBEDDING_DIM]; count];
    encode_in_state_into(state, texts, &mut out)?;
    Ok(out)
}

/// Encode non-empty texts into the supplied output slots (shared by normal
/// encoding and length-bucketed index builds).
fn encode_in_state_into(
    state: &mut EncoderState,
    texts: &[String],
    out: &mut [Vec<f32>],
) -> Result<(), String> {
    if texts.len() != out.len() {
        return Err("编码输出槽数量不一致".to_string());
    }
    let dirty_indices: Vec<usize> = texts
        .iter()
        .enumerate()
        .filter(|(_, text)| !text.trim().is_empty())
        .map(|(i, _)| i)
        .collect();
    if dirty_indices.is_empty() {
        return Ok(());
    }

    let options = EncodeOptions::default()
        .with_truncation(TruncationParams::new(MAX_TOKENS))
        .without_padding();
    let mut encoded: Vec<(usize, Vec<u32>)> = Vec::with_capacity(dirty_indices.len());
    for &index in &dirty_indices {
        let result = state
            .tokenizer
            .encode(texts[index].as_str(), &options)
            .wait()
            .map_err(|e| format!("分词失败：{e}"))?;
        let encoding = result
            .into_iter()
            .next()
            .ok_or_else(|| "分词结果为空".to_string())?;
        encoded.push((index, encoding.ids().to_vec()));
    }

    // Exact token-length buckets; no padding; batch size = 1 per forward pass.
    let mut buckets: BTreeMap<usize, Vec<(usize, Vec<u32>)>> = BTreeMap::new();
    for (index, ids) in encoded {
        buckets.entry(ids.len()).or_default().push((index, ids));
    }

    for (length, members) in buckets {
        if length == 0 {
            continue;
        }
        for (index, ids) in members {
            let input_ids: Vec<i64> = ids.iter().map(|v| *v as i64).collect();
            let attention: Vec<i64> = vec![1i64; length];
            let shape = vec![1i64, length as i64];
            let mut feeds: Vec<(String, ort::session::SessionInputValue<'_>)> = Vec::new();
            for name in &state.input_names {
                match name.as_str() {
                    "input_ids" => {
                        let tensor = Tensor::from_array((shape.clone(), input_ids.clone()))
                            .map_err(|e| format!("构造 input_ids 张量失败：{e}"))?;
                        feeds.push((name.clone(), tensor.into()));
                    }
                    "attention_mask" => {
                        let tensor = Tensor::from_array((shape.clone(), attention.clone()))
                            .map_err(|e| format!("构造 attention_mask 张量失败：{e}"))?;
                        feeds.push((name.clone(), tensor.into()));
                    }
                    "token_type_ids" => {
                        let zeros: Vec<i64> = vec![0i64; length];
                        let tensor = Tensor::from_array((shape.clone(), zeros))
                            .map_err(|e| format!("构造 token_type_ids 张量失败：{e}"))?;
                        feeds.push((name.clone(), tensor.into()));
                    }
                    other => {
                        return Err(format!("模型包含不支持的输入：{other}"));
                    }
                }
            }
            if !state.input_names.iter().any(|n| n == "input_ids") {
                return Err("模型缺少 input_ids 输入".to_string());
            }
            let mut vector = run_single(&mut state.session, feeds)?;
            super::l2_normalize(&mut vector);
            out[index] = vector;
        }
    }
    Ok(())
}

struct EncoderRequest {
    texts: Vec<String>,
    reply: SyncSender<Result<Vec<Vec<f32>>, String>>,
}

struct QueueState {
    items: VecDeque<EncoderRequest>,
    closed: bool,
}

struct EncoderQueue {
    state: Mutex<QueueState>,
    not_empty: Condvar,
    not_full: Condvar,
    capacity: usize,
}

#[derive(Debug)]
enum QueueError {
    Timeout,
    Closed,
}

impl EncoderQueue {
    fn new(capacity: usize) -> Self {
        Self {
            state: Mutex::new(QueueState {
                items: VecDeque::new(),
                closed: false,
            }),
            not_empty: Condvar::new(),
            not_full: Condvar::new(),
            capacity: capacity.max(1),
        }
    }

    fn push(&self, request: EncoderRequest, deadline: Instant) -> Result<(), QueueError> {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if state.closed {
                return Err(QueueError::Closed);
            }
            if state.items.len() < self.capacity {
                state.items.push_back(request);
                self.not_empty.notify_one();
                return Ok(());
            }
            let now = Instant::now();
            if now >= deadline {
                return Err(QueueError::Timeout);
            }
            let wait = deadline.saturating_duration_since(now);
            let (guard, timeout) = self
                .not_full
                .wait_timeout(state, wait)
                .unwrap_or_else(|e| e.into_inner());
            state = guard;
            if timeout.timed_out() && state.items.len() >= self.capacity {
                return Err(QueueError::Timeout);
            }
        }
    }

    fn pop(&self) -> Option<EncoderRequest> {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if let Some(item) = state.items.pop_front() {
                self.not_full.notify_one();
                return Some(item);
            }
            if state.closed {
                return None;
            }
            state = self
                .not_empty
                .wait(state)
                .unwrap_or_else(|e| e.into_inner());
        }
    }

    fn close(&self) {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        state.closed = true;
        self.not_empty.notify_all();
        self.not_full.notify_all();
    }
}

fn worker_loop(config: Arc<Config>, queue: Arc<EncoderQueue>) {
    let mut state: Option<EncoderState> = None;
    let mut load_error: Option<String> = None;
    let mut dirty_queue: VecDeque<EncoderRequest> = VecDeque::new();
    loop {
        let first = match queue.pop() {
            Some(req) => req,
            None => {
                if dirty_queue.is_empty() {
                    break;
                }
                // Should not happen: remaining requests are always coalesced below.
                if let Some(req) = dirty_queue.pop_front() {
                    if let Some(loaded) = state.as_mut() {
                        let result = encode_in_state(loaded, &req.texts);
                        let _ = req.reply.send(result);
                    } else {
                        let _ = req.reply.send(Err("本地向量模型未加载".to_string()));
                    }
                }
                continue;
            }
        };
        if first.texts.is_empty() {
            let _ = first.reply.send(Ok(Vec::new()));
            continue;
        }
        let all_empty = first.texts.iter().all(|t| t.trim().is_empty());
        if all_empty {
            let _ = first
                .reply
                .send(Ok(vec![vec![0.0f32; EMBEDDING_DIM]; first.texts.len()]));
            continue;
        }
        dirty_queue.push_back(first);
        // Drain the queue and coalesce pending requests into one length-bucketed
        // batch (still batch size = 1 per forward pass, same-length buckets).
        loop {
            let mut guard = queue.state.lock().unwrap_or_else(|e| e.into_inner());
            if guard.items.is_empty() {
                break;
            }
            let item = guard.items.pop_front();
            queue.not_full.notify_one();
            drop(guard);
            if let Some(item) = item {
                if item.texts.is_empty() || item.texts.iter().all(|t| t.trim().is_empty()) {
                    let n = item.texts.len();
                    let _ = item.reply.send(Ok(vec![vec![0.0f32; EMBEDDING_DIM]; n]));
                } else {
                    dirty_queue.push_back(item);
                }
            }
        }
        if dirty_queue.len() > 1 {
            let total: usize = dirty_queue.iter().map(|r| r.texts.len()).sum();
            if total <= 64 {
                let mut combined: Vec<String> = Vec::with_capacity(total);
                let mut requests: Vec<(EncoderRequest, usize)> =
                    Vec::with_capacity(dirty_queue.len());
                while let Some(req) = dirty_queue.pop_front() {
                    let offset = combined.len();
                    combined.extend(req.texts.iter().cloned());
                    requests.push((req, offset));
                }
                if state.is_none() && load_error.is_none() {
                    match load_encoder(&config) {
                        Ok(mut loaded) => {
                            if let Err(err) =
                                warmup_session(&mut loaded.session, &loaded.input_names)
                            {
                                tracing::warn!("本地向量模型预热失败：{err}");
                            }
                            state = Some(loaded);
                        }
                        Err(err) => {
                            tracing::warn!("{err}（语义检索不可用）");
                            load_error = Some(err);
                        }
                    }
                }
                let encoded_result: Result<Vec<Vec<f32>>, String> = if let Some(err) = &load_error {
                    Err(err.clone())
                } else if let Some(loaded) = state.as_mut() {
                    encode_in_state(loaded, &combined)
                } else {
                    Err("本地向量模型未加载".to_string())
                };
                match encoded_result {
                    Ok(vectors) => {
                        for (req, offset) in requests {
                            let end = offset + req.texts.len();
                            let part = if end <= vectors.len() {
                                vectors[offset..end].to_vec()
                            } else {
                                vec![vec![0.0f32; EMBEDDING_DIM]; req.texts.len()]
                            };
                            let _ = req.reply.send(Ok(part));
                        }
                    }
                    Err(err) => {
                        for (req, _offset) in requests {
                            let _ = req.reply.send(Err(err.clone()));
                        }
                    }
                }
                continue;
            }
        }
        let request = match dirty_queue.pop_front() {
            Some(req) => req,
            None => continue,
        };
        if state.is_none() && load_error.is_none() {
            match load_encoder(&config) {
                Ok(mut loaded) => {
                    if let Err(err) = warmup_session(&mut loaded.session, &loaded.input_names) {
                        tracing::warn!("本地向量模型预热失败：{err}");
                    }
                    state = Some(loaded)
                }
                Err(err) => {
                    tracing::warn!("{err}（语义检索不可用）");
                    load_error = Some(err);
                }
            }
        }
        let result = if let Some(err) = &load_error {
            Err(err.clone())
        } else if let Some(loaded) = state.as_mut() {
            encode_in_state(loaded, &request.texts)
        } else {
            Err("本地向量模型未加载".to_string())
        };
        let _ = request.reply.send(result);
    }
}

struct EncoderInner {
    config: Arc<Config>,
    queue: Arc<EncoderQueue>,
    start_error: Option<String>,
    closed: AtomicBool,
}

impl Drop for EncoderInner {
    fn drop(&mut self) {
        if !self.closed.swap(true, Ordering::SeqCst) {
            self.queue.close();
        }
    }
}

#[derive(Clone)]
pub struct GraniteEncoder {
    pub config: Arc<Config>,
    inner: Arc<EncoderInner>,
}

impl GraniteEncoder {
    pub fn new(config: Arc<Config>) -> Self {
        let capacity = config.inference_queue_size.max(1);
        let queue = Arc::new(EncoderQueue::new(capacity));
        let worker_queue = queue.clone();
        let worker_config = config.clone();
        let start_error = match thread::Builder::new()
            .name("granite-encoder".to_string())
            .spawn(move || worker_loop(worker_config, worker_queue))
        {
            Ok(_) => None,
            Err(err) => {
                queue.close();
                Some(format!("启动本地向量模型工作线程失败：{err}"))
            }
        };
        let inner = Arc::new(EncoderInner {
            config: config.clone(),
            queue,
            start_error,
            closed: AtomicBool::new(false),
        });
        Self { config, inner }
    }

    pub fn files_present(&self) -> bool {
        let dir = resolve_model_dir(&self.config.embedding_model_dir);
        dir.join("model_quint8.onnx").is_file() && dir.join("tokenizer.json").is_file()
    }

    fn submit(&self, texts: Vec<String>, timeout_ms: u64) -> ApiResult<Vec<Vec<f32>>> {
        if let Some(err) = &self.inner.start_error {
            return Err(ApiError::service_unavailable(err.clone()));
        }
        if texts.is_empty() {
            return Ok(Vec::new());
        }
        if texts.iter().all(|t| t.trim().is_empty()) {
            return Ok(vec![vec![0.0f32; EMBEDDING_DIM]; texts.len()]);
        }
        let timeout = timeout_ms.max(1);
        let deadline = Instant::now() + Duration::from_millis(timeout);
        let (tx, rx) = sync_channel(1);
        let request = EncoderRequest { texts, reply: tx };
        match self.inner.queue.push(request, deadline) {
            Ok(()) => {}
            Err(QueueError::Timeout) => {
                return Err(ApiError::service_unavailable(format!(
                    "本地向量模型编码排队超时（{timeout}ms）"
                )));
            }
            Err(QueueError::Closed) => {
                return Err(ApiError::service_unavailable("本地向量模型工作线程不可用"));
            }
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        let received = if remaining.is_zero() {
            rx.try_recv()
        } else {
            match rx.recv_timeout(remaining) {
                Ok(value) => Ok(value),
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                    return Err(ApiError::service_unavailable(format!(
                        "本地向量模型编码超时（{timeout}ms）"
                    )));
                }
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(ApiError::service_unavailable("本地向量模型工作线程已退出"));
                }
            }
        };
        match received {
            Ok(Ok(vectors)) => Ok(vectors),
            Ok(Err(message)) => Err(ApiError::service_unavailable(message)),
            Err(std::sync::mpsc::TryRecvError::Empty) => Err(ApiError::service_unavailable(
                format!("本地向量模型编码超时（{timeout}ms）"),
            )),
            Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                Err(ApiError::service_unavailable("本地向量模型工作线程已退出"))
            }
        }
    }

    /// Synchronous encoding entry point used by the index CLI and worker wrappers.
    pub fn encode_texts(&self, texts: &[String], timeout_ms: u64) -> ApiResult<Vec<Vec<f32>>> {
        self.submit(texts.to_vec(), timeout_ms)
    }

    /// Synchronous single-query encoding entry point.
    pub fn encode_query(&self, text: &str, timeout_ms: u64) -> ApiResult<Vec<f32>> {
        if text.trim().is_empty() {
            return Ok(vec![0.0f32; EMBEDDING_DIM]);
        }
        let mut vectors = self.submit(vec![text.to_string()], timeout_ms)?;
        if let Some(vector) = vectors.pop() {
            if vector.len() != EMBEDDING_DIM {
                return Err(ApiError::service_unavailable(format!(
                    "本地向量模型输出维度异常：{}",
                    vector.len()
                )));
            }
            Ok(vector)
        } else {
            Err(ApiError::service_unavailable("本地向量模型未返回向量"))
        }
    }

    /// Async wrapper that waits on Tokio's blocking pool (never blocks a runtime worker).
    pub async fn encode_texts_async(
        &self,
        texts: Vec<String>,
        timeout_ms: u64,
    ) -> ApiResult<Vec<Vec<f32>>> {
        let encoder = self.clone();
        tokio::task::spawn_blocking(move || encoder.submit(texts, timeout_ms))
            .await
            .map_err(|e| ApiError::internal(format!("编码任务执行失败：{e}")))?
    }

    pub async fn encode_query_async(&self, text: &str, timeout_ms: u64) -> ApiResult<Vec<f32>> {
        if text.trim().is_empty() {
            return Ok(vec![0.0f32; EMBEDDING_DIM]);
        }
        let encoder = self.clone();
        let owned = text.to_string();
        tokio::task::spawn_blocking(move || encoder.encode_query(&owned, timeout_ms))
            .await
            .map_err(|e| ApiError::internal(format!("编码任务执行失败：{e}")))?
    }
}
