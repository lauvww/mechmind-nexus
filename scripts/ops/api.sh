#!/usr/bin/env bash
# 机理智枢后端服务（uvicorn）启停脚本。
#
# 用法：
#   bash /opt/AI_Workspace/Project/mechmind-nexus/scripts/ops/api.sh start      # 启动（已在运行时直接报错，不会起第二个实例）
#   bash /opt/AI_Workspace/Project/mechmind-nexus/scripts/ops/api.sh stop       # 停止（先 TERM，10 秒不退再 KILL）
#   bash /opt/AI_Workspace/Project/mechmind-nexus/scripts/ops/api.sh restart    # 停止后启动
#   bash /opt/AI_Workspace/Project/mechmind-nexus/scripts/ops/api.sh status     # 运行状态 + 健康检查
#   bash /opt/AI_Workspace/Project/mechmind-nexus/scripts/ops/api.sh logs       # 跟踪日志
#
# 环境变量：
#   PORT            监听端口，默认 8000
#   MECHMIND_LOG    日志文件，默认 /tmp/opencode/mechmind-api.log
#
# 注意：不要用 `pkill -f "uvicorn app.main:app"`——那条模式也会匹配到发起命令的
# shell 自身（命令行里含有同样的字符串），导致当前终端被杀。这里一律按监听端口
# 找 PID。生产部署不要用本脚本，改用 systemd 或容器（见 docx/DEPLOY.md）。
set -euo pipefail

PORT="${PORT:-8000}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOG="${MECHMIND_LOG:-/tmp/opencode/mechmind-api.log}"
PYTHON="${ROOT}/.venv/bin/python"

action="${1:-}"
case "${action}" in
  start | stop | restart | status | logs) ;;
  *) echo "用法：bash scripts/ops/api.sh {start|stop|restart|status|logs}" >&2; exit 2 ;;
esac

# 按监听端口取 PID（-H 去表头，-p 出进程信息；只认本地地址列，不匹配对端端口）
service_pid() {
  ss -ltnpH 2>/dev/null | awk -v p=":${PORT}$" '$4 ~ p {print $0}' \
    | grep -oP 'pid=\K[0-9]+' | head -1 || true
}

is_up() {
  [[ -n "$(service_pid)" ]]
}

port_busy() {
  # 注意：管道末尾不能加 `|| true`——那会把"没有匹配"（grep 返回 1）变成成功，
  # 端口明明空着也一直判定为占用，stop 就永远等不到端口释放。
  ss -ltnH 2>/dev/null | awk -v p=":${PORT}$" '$4 ~ p' | grep -q .
}

wait_down() {
  # 按端口判断，不按 PID：进程退出的瞬间 socket 还会短暂 LISTEN，
  # 只认 PID 会把这段窗口当成"已停止"，随后端口占用检查又报失败。
  for _ in $(seq 1 20); do
    port_busy || return 0
    sleep 0.5
  done
  return 1
}

wait_health() {
  for _ in $(seq 1 60); do
    if curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" > /dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

do_stop() {
  local pid
  pid="$(service_pid)"
  if [[ -z "${pid}" ]] && ! port_busy; then
    echo "未在运行（端口 ${PORT} 无监听）"
    return 0
  fi
  if [[ -z "${pid}" ]]; then
    echo "端口 ${PORT} 被其他进程占用（拿不到 PID，可能是别的用户启动的）" >&2
    return 1
  fi
  echo "停止 pid=${pid}"
  kill "${pid}" 2>/dev/null || true
  if wait_down; then
    echo "已停止"
    return 0
  fi
  # TERM 被忽略或正在优雅关闭（等待存量连接）：再给它一次机会，然后强制结束
  echo "10 秒未退出，强制结束"
  kill -9 "${pid}" 2>/dev/null || true
  if wait_down; then
    echo "已停止"
    return 0
  fi
  echo "端口 ${PORT} 仍在监听" >&2
  return 1
}

do_start() {
  if is_up; then
    echo "已在运行 pid=$(service_pid)（端口 ${PORT}）；如需重启用 restart"
    return 0
  fi
  if [[ ! -x "${PYTHON}" ]]; then
    echo "缺少 ${PYTHON}，先创建虚拟环境并安装依赖：" >&2
    echo "  python3 -m venv .venv && .venv/bin/pip install -r server/requirements.txt" >&2
    exit 1
  fi
  mkdir -p "$(dirname "${LOG}")"
  # 根目录 .venv 是项目唯一虚拟环境（服务端 + 向量检索 + CAD 转换三组依赖合在一起）；
  # app 包在 server/ 下，用 --app-dir 指定，无需 cd 进 server。
  cd "${ROOT}"
  # 数值库线程：向量检索的矩阵乘只有 9,844×384 这个量级，OpenBLAS 默认开满核
  # 全是同步开销——实测同一查询 16 线程 94 ms 响应 / 1,143 ms CPU，限成 1 线程
  # 后 55 ms / 46 ms。必须在 import numpy 之前设置，所以放在启动命令的环境里。
  export OPENBLAS_NUM_THREADS="${OPENBLAS_NUM_THREADS:-1}"
  export OMP_NUM_THREADS="${OMP_NUM_THREADS:-1}"
  nohup setsid "${PYTHON}" -m uvicorn app.main:app --app-dir server \
    --host 127.0.0.1 --port "${PORT}" > "${LOG}" 2>&1 < /dev/null &
  disown || true
  if wait_health; then
    echo "启动成功：http://127.0.0.1:${PORT}（日志 ${LOG}）"
    curl -s -m 3 "http://127.0.0.1:${PORT}/api/health"
    echo
  else
    echo "启动失败，日志尾部：" >&2
    tail -20 "${LOG}" >&2
    exit 1
  fi
}

case "${action}" in
  start)
    do_start
    ;;
  stop)
    do_stop
    ;;
  restart)
    do_stop
    do_start
    ;;
  status)
    pid="$(service_pid)"
    if [[ -z "${pid}" ]]; then
      echo "未运行（端口 ${PORT} 无监听）"
      exit 1
    fi
    echo "运行中 pid=${pid}"
    ps -o pid=,etime=,rss=,cmd= -p "${pid}" | sed 's/^ *//'
    curl -s -m 3 "http://127.0.0.1:${PORT}/api/health"
    echo
    ;;
  logs)
    mkdir -p "$(dirname "${LOG}")"
    touch "${LOG}"
    exec tail -n 40 -f "${LOG}"
    ;;
esac
