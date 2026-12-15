//! Local Cross-Encoder reranker (optional, degradable).
//!
//! Model: `model_quint8_avx2.onnx` + `tokenizer.json`, max length 512,
//! configurable batch size, single worker thread + bounded queue with a true
//! total deadline covering queue wait + inference.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use ort::session::{RunOptions, Session};
use ort::value::Tensor;
use tokenizers::{EncodeOptions, PaddingParams, Tokenizer, TruncationParams};

use crate::config::Config;

use super::encoder::{build_session, resolve_model_dir};
use super::RERANKER_MAX_LENGTH;

struct RerankerState {
    session: Session,
    tokenizer: Tokenizer,
    input_names: Vec<String>,
    pad_id: u32,
}

fn load_reranker(config: &Config) -> Result<RerankerState, String> {
    let dir = resolve_model_dir(&config.reranker_model_dir);
    let model_path = dir.join("model_quint8_avx2.onnx");
    let tokenizer_path = dir.join("tokenizer.json");
    if !model_path.is_file() || !tokenizer_path.is_file() {
        return Err(format!(
            "精排模型文件不存在：{} 或 {}",
            model_path.display(),
            tokenizer_path.display()
        ));
    }
    let session = build_session(&model_path, config.reranker_threads)?;
    let input_names = session
        .inputs()
        .iter()
        .map(|i| i.name().to_string())
        .collect();
    let tokenizer = tokenizers::from_file(&tokenizer_path).map_err(|e| {
        format!(
            "加载精排 tokenizer 失败（{}）：{e}",
            tokenizer_path.display()
        )
    })?;
    let pad_id = tokenizer.token_to_id("<pad>").unwrap_or(1);
    Ok(RerankerState {
        session,
        tokenizer,
        input_names,
        pad_id,
    })
}

fn warmup_reranker(state: &mut RerankerState, _batch_size: usize) -> Result<(), String> {
    let pad_id = state.pad_id;
    let options = EncodeOptions::default()
        .with_truncation(TruncationParams::new(RERANKER_MAX_LENGTH))
        .with_padding(
            PaddingParams::batch_longest()
                .with_pad_id(pad_id)
                .with_pad_token("<pad>"),
        );
    let encodings = state
        .tokenizer
        .encode(
            vec![("预热查询".to_string(), "预热候选文本".to_string())],
            &options,
        )
        .wait()
        .map_err(|e| format!("精排预热分词失败：{e}"))?;
    let max_len = encodings
        .iter()
        .map(|e| e.ids().len())
        .max()
        .unwrap_or(0)
        .max(1);
    let shape = vec![1i64, max_len as i64];
    let enc = &encodings[0];
    let mut input_ids = vec![pad_id as i64; max_len];
    let mut attention = vec![0i64; max_len];
    let mut type_ids = vec![0i64; max_len];
    for (pos, id) in enc.ids().iter().enumerate() {
        input_ids[pos] = *id as i64;
        attention[pos] = enc
            .attention_mask()
            .and_then(|m| m.get(pos))
            .map(|v| if *v == 0 { 0 } else { 1 })
            .unwrap_or(1);
        type_ids[pos] = enc
            .type_ids()
            .and_then(|t| t.get(pos))
            .map(|v| *v as i64)
            .unwrap_or(0);
    }
    let mut feeds: Vec<(String, ort::session::SessionInputValue<'_>)> = Vec::new();
    for name in &state.input_names {
        match name.as_str() {
            "input_ids" => {
                let t = Tensor::from_array((shape.clone(), input_ids.clone()))
                    .map_err(|e| e.to_string())?;
                feeds.push((name.clone(), t.into()));
            }
            "attention_mask" => {
                let t = Tensor::from_array((shape.clone(), attention.clone()))
                    .map_err(|e| e.to_string())?;
                feeds.push((name.clone(), t.into()));
            }
            "token_type_ids" => {
                let t = Tensor::from_array((shape.clone(), type_ids.clone()))
                    .map_err(|e| e.to_string())?;
                feeds.push((name.clone(), t.into()));
            }
            _ => {}
        }
    }
    let _ = state
        .session
        .run(feeds)
        .map_err(|e| format!("精排预热推理失败：{e}"))?;
    Ok(())
}

fn score_in_state(
    state: &mut RerankerState,
    query: &str,
    texts: &[String],
    batch_size: usize,
    deadline: Instant,
    cancel: Arc<AtomicBool>,
) -> Result<Vec<f32>, String> {
    if texts.is_empty() {
        return Ok(Vec::new());
    }
    let pad_id = state.pad_id;
    let options = EncodeOptions::default()
        .with_truncation(TruncationParams::new(RERANKER_MAX_LENGTH))
        .with_padding(
            PaddingParams::batch_longest()
                .with_pad_id(pad_id)
                .with_pad_token("<pad>"),
        );

    // Sort by length to reduce padding within a batch, then restore order.
    let mut order: Vec<usize> = (0..texts.len()).collect();
    order.sort_by_key(|&i| texts[i].chars().count());
    let mut scores = vec![0.0f32; texts.len()];
    let batch_size = batch_size.max(1);

    for start in (0..order.len()).step_by(batch_size) {
        if cancel.load(Ordering::SeqCst) || Instant::now() >= deadline {
            return Err("timeout".to_string());
        }
        let end = (start + batch_size).min(order.len());
        let part: Vec<usize> = order[start..end].to_vec();
        let pairs: Vec<(String, String)> = part
            .iter()
            .map(|&i| (query.to_string(), texts[i].clone()))
            .collect();
        let encodings = state
            .tokenizer
            .encode(pairs, &options)
            .wait()
            .map_err(|e| format!("精排分词失败：{e}"))?;
        if encodings.len() != part.len() {
            return Err("精排分词数量与输入不一致".to_string());
        }
        let max_len = encodings.iter().map(|e| e.ids().len()).max().unwrap_or(0);
        if max_len == 0 {
            continue;
        }
        let mut input_ids: Vec<i64> = Vec::with_capacity(part.len() * max_len);
        let mut attention: Vec<i64> = Vec::with_capacity(part.len() * max_len);
        let mut type_ids: Vec<i64> = Vec::with_capacity(part.len() * max_len);
        for enc in &encodings {
            let ids = enc.ids();
            let mask = enc.attention_mask();
            let types = enc.type_ids();
            for pos in 0..max_len {
                if pos < ids.len() {
                    input_ids.push(ids[pos] as i64);
                    let m = mask.and_then(|m| m.get(pos)).copied().unwrap_or(1);
                    attention.push(if m == 0 { 0 } else { 1 });
                    let t = types.and_then(|t| t.get(pos)).copied().unwrap_or(0);
                    type_ids.push(t as i64);
                } else {
                    input_ids.push(pad_id as i64);
                    attention.push(0);
                    type_ids.push(0);
                }
            }
        }
        let shape = vec![part.len() as i64, max_len as i64];
        let mut feeds: Vec<(String, ort::session::SessionInputValue<'_>)> = Vec::new();
        for name in &state.input_names {
            match name.as_str() {
                "input_ids" => {
                    let tensor = Tensor::from_array((shape.clone(), input_ids.clone()))
                        .map_err(|e| format!("构造精排 input_ids 失败：{e}"))?;
                    feeds.push((name.clone(), tensor.into()));
                }
                "attention_mask" => {
                    let tensor = Tensor::from_array((shape.clone(), attention.clone()))
                        .map_err(|e| format!("构造精排 attention_mask 失败：{e}"))?;
                    feeds.push((name.clone(), tensor.into()));
                }
                "token_type_ids" => {
                    let tensor = Tensor::from_array((shape.clone(), type_ids.clone()))
                        .map_err(|e| format!("构造精排 token_type_ids 失败：{e}"))?;
                    feeds.push((name.clone(), tensor.into()));
                }
                other => return Err(format!("精排模型包含不支持的输入：{other}")),
            }
        }
        // ONNX Runtime can terminate an in-flight run from another thread via RunOptions;
        // a watcher thread triggers it on deadline or caller cancellation so timed-out
        // requests stop occupying the model worker instead of running to completion.
        let run_options = Arc::new(
            RunOptions::new().map_err(|e| format!("创建精排运行选项失败：{e}"))?,
        );
        let done = Arc::new((Mutex::new(false), Condvar::new()));
        let (watcher_options, watcher_done, watcher_cancel) = (
            Arc::clone(&run_options),
            Arc::clone(&done),
            Arc::clone(&cancel),
        );
        let watcher = thread::Builder::new()
            .name("mmarco-watchdog".to_string())
            .spawn(move || {
                let (lock, cv) = &*watcher_done;
                let mut finished = lock.lock().unwrap_or_else(|e| e.into_inner());
                while !*finished {
                    let now = Instant::now();
                    if watcher_cancel.load(Ordering::SeqCst) || now >= deadline {
                        let _ = watcher_options.terminate();
                        return;
                    }
                    let wait = deadline
                        .saturating_duration_since(now)
                        .min(Duration::from_millis(20));
                    let (guard, _) = cv
                        .wait_timeout(finished, wait)
                        .unwrap_or_else(|e| e.into_inner());
                    finished = guard;
                }
            })
            .map_err(|e| format!("启动精排超时监控线程失败：{e}"))?;
        let run_result = state.session.run_with_options(feeds, &run_options);
        {
            let (lock, cv) = &*done;
            *lock.lock().unwrap_or_else(|e| e.into_inner()) = true;
            cv.notify_all();
        }
        let _ = watcher.join();
        if cancel.load(Ordering::SeqCst) || Instant::now() >= deadline {
            return Err("timeout".to_string());
        }
        let outputs = run_result.map_err(|e| {
            let message = e.to_string();
            if message.contains("terminate") || message.to_lowercase().contains("terminated") {
                "timeout".to_string()
            } else {
                format!("精排 ONNX 推理失败：{message}")
            }
        })?;
        let (out_shape, data) = outputs[0]
            .try_extract_tensor::<f32>()
            .map_err(|e| format!("读取精排输出失败：{e}"))?;
        let dims: Vec<i64> = out_shape.iter().copied().collect();
        let batch_scores: Vec<f32> = if dims.len() == 2 {
            let rows = dims[0] as usize;
            let cols = dims[1] as usize;
            if rows != part.len() {
                return Err("精排输出数量与输入不一致".to_string());
            }
            if cols == 0 {
                return Err("精排输出维度为空".to_string());
            }
            let col = if cols >= 2 { 1 } else { 0 };
            (0..rows).map(|row| data[row * cols + col]).collect()
        } else if dims.len() == 1 {
            if dims[0] as usize != part.len() {
                return Err("精排输出数量与输入不一致".to_string());
            }
            data.to_vec()
        } else {
            return Err("精排输出维度不受支持".to_string());
        };
        if batch_scores.len() != part.len() {
            return Err("精排输出数量与输入不一致".to_string());
        }
        for (local, original) in part.iter().enumerate() {
            scores[*original] = batch_scores[local];
        }
    }
    Ok(scores)
}

struct RerankRequest {
    query: String,
    texts: Vec<String>,
    reply: SyncSender<Result<Vec<f32>, String>>,
    deadline: Instant,
    cancel: Arc<AtomicBool>,
}

struct QueueState {
    items: VecDeque<RerankRequest>,
    closed: bool,
}

struct RerankQueue {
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

impl RerankQueue {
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

    fn push(&self, request: RerankRequest, deadline: Instant) -> Result<(), QueueError> {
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

    fn pop(&self) -> Option<RerankRequest> {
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

fn worker_loop(config: Arc<Config>, queue: Arc<RerankQueue>) {
    let mut state: Option<RerankerState> = None;
    let mut load_error: Option<String> = None;
    while let Some(request) = queue.pop() {
        if request.cancel.load(Ordering::SeqCst) || Instant::now() >= request.deadline {
            let _ = request.reply.send(Err("timeout".to_string()));
            continue;
        }
        if request.texts.is_empty() {
            let _ = request.reply.send(Ok(Vec::new()));
            continue;
        }
        if state.is_none() && load_error.is_none() {
            match load_reranker(&config) {
                Ok(mut loaded) => {
                    if let Err(err) = warmup_reranker(&mut loaded, config.reranker_batch_size) {
                        tracing::warn!("精排模型预热失败：{err}");
                    }
                    state = Some(loaded)
                }
                Err(err) => {
                    tracing::warn!("{err}（精排自动关闭，退回多粒度向量融合排序）");
                    load_error = Some(err);
                }
            }
        }
        let result = if let Some(err) = &load_error {
            Err(err.clone())
        } else if let Some(loaded) = state.as_mut() {
            score_in_state(
                loaded,
                &request.query,
                &request.texts,
                config.reranker_batch_size,
                request.deadline,
                Arc::clone(&request.cancel),
            )
        } else {
            Err("精排模型未加载".to_string())
        };
        let _ = request.reply.send(result);
    }
}

struct RerankerInner {
    config: Arc<Config>,
    queue: Arc<RerankQueue>,
    start_error: Option<String>,
    closed: AtomicBool,
}

impl Drop for RerankerInner {
    fn drop(&mut self) {
        if !self.closed.swap(true, Ordering::SeqCst) {
            self.queue.close();
        }
    }
}

#[derive(Clone)]
pub struct Reranker {
    pub config: Arc<Config>,
    inner: Arc<RerankerInner>,
}

impl Reranker {
    pub fn new(config: Arc<Config>) -> Self {
        let capacity = config.inference_queue_size.max(1);
        let queue = Arc::new(RerankQueue::new(capacity));
        let worker_queue = queue.clone();
        let worker_config = config.clone();
        let start_error = match thread::Builder::new()
            .name("mmarco-reranker".to_string())
            .spawn(move || worker_loop(worker_config, worker_queue))
        {
            Ok(_) => None,
            Err(err) => {
                queue.close();
                Some(format!("启动精排模型工作线程失败：{err}"))
            }
        };
        let inner = Arc::new(RerankerInner {
            config: config.clone(),
            queue,
            start_error,
            closed: AtomicBool::new(false),
        });
        Self { config, inner }
    }

    pub fn files_present(&self) -> bool {
        let dir = resolve_model_dir(&self.config.reranker_model_dir);
        dir.join("model_quint8_avx2.onnx").is_file() && dir.join("tokenizer.json").is_file()
    }

    /// Score `(query, text)` pairs. Returns `None` on disable/failure/timeout.
    pub fn score_pairs(&self, query: &str, texts: &[String], timeout_ms: u64) -> Option<Vec<f32>> {
        self.score_pairs_detailed(query, texts, timeout_ms).0
    }

    pub fn score_pairs_detailed(
        &self,
        query: &str,
        texts: &[String],
        timeout_ms: u64,
    ) -> (Option<Vec<f32>>, String) {
        if !self.config.reranker_enabled {
            return (None, "disabled".to_string());
        }
        if !self.files_present() {
            return (None, "model_missing".to_string());
        }
        if texts.is_empty() {
            return (Some(Vec::new()), String::new());
        }
        if let Some(err) = &self.inner.start_error {
            return (None, format!("inference_failed:{err}"));
        }
        let timeout = timeout_ms.max(1);
        let deadline = Instant::now() + Duration::from_millis(timeout);
        let (tx, rx) = sync_channel(1);
        let cancel = Arc::new(AtomicBool::new(false));
        let request = RerankRequest {
            query: query.to_string(),
            texts: texts.to_vec(),
            reply: tx,
            deadline,
            cancel: Arc::clone(&cancel),
        };
        match self.inner.queue.push(request, deadline) {
            Ok(()) => {}
            Err(QueueError::Timeout) => return (None, "timeout".to_string()),
            Err(QueueError::Closed) => return (None, "inference_failed:worker_closed".to_string()),
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        let received = if remaining.is_zero() {
            rx.try_recv().map_err(|_| "timeout".to_string())
        } else {
            match rx.recv_timeout(remaining) {
                Ok(value) => Ok(value),
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => Err("timeout".to_string()),
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                    Err("inference_failed:worker_exited".to_string())
                }
            }
        };
        if matches!(&received, Err(reason) if reason == "timeout") {
            // Tell the worker the caller gave up: queued work is skipped and an
            // in-flight inference is terminated via RunOptions.
            cancel.store(true, Ordering::SeqCst);
        }
        match received {
            Ok(Ok(scores)) => (Some(scores), String::new()),
            Ok(Err(message)) => (None, format!("inference_failed:{message}")),
            Err(reason) => (None, reason),
        }
    }

    pub async fn score_pairs_async(
        &self,
        query: &str,
        texts: &[String],
        timeout_ms: u64,
    ) -> (Option<Vec<f32>>, String) {
        let reranker = self.clone();
        let owned_query = query.to_string();
        let owned_texts = texts.to_vec();
        match tokio::task::spawn_blocking(move || {
            reranker.score_pairs_detailed(&owned_query, &owned_texts, timeout_ms)
        })
        .await
        {
            Ok(result) => result,
            Err(err) => (None, format!("inference_failed:task_error:{err}")),
        }
    }
}
