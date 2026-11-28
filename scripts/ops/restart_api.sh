#!/usr/bin/env bash
# 重启后端开发服务（幂等）。
#
# 注意：不要用 `pkill -f "uvicorn app.main:app"`——那条模式也会匹配到
# 发起命令的 shell 自身（命令行里含有同样的字符串），导致当前终端被杀。
# 这里改为按监听端口找 PID。
set -euo pipefail

PORT="${1:-8000}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOG="${MECHMIND_LOG:-/tmp/opencode/mechmind-api.log}"

PID="$(ss -ltnp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p {print $0}' \
  | grep -oP 'pid=\K[0-9]+' | head -1 || true)"
if [[ -n "${PID}" ]]; then
  echo "停止旧进程 pid=${PID}"
  kill "${PID}" 2>/dev/null || true
  for _ in $(seq 1 20); do
    ss -ltn 2>/dev/null | grep -q ":${PORT} " || break
    sleep 0.5
  done
fi

# 根目录 .venv 是项目唯一虚拟环境（服务端 + 向量检索 + CAD 转换三组依赖合在一起）；
# app 包在 server/ 下，用 --app-dir 指定，无需 cd 进 server。
cd "${ROOT}"
mkdir -p "$(dirname "${LOG}")"
nohup setsid .venv/bin/uvicorn app.main:app --app-dir server --host 127.0.0.1 --port "${PORT}" \
  > "${LOG}" 2>&1 < /dev/null &
disown || true

for _ in $(seq 1 60); do
  if curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" > /dev/null 2>&1; then
    echo "启动成功：http://127.0.0.1:${PORT}"
    curl -s -m 3 "http://127.0.0.1:${PORT}/api/health"
    echo
    exit 0
  fi
  sleep 0.5
done

echo "启动失败，日志尾部：" >&2
tail -20 "${LOG}" >&2
exit 1
