#!/usr/bin/env bash
# 「有 LLM」链路验收：把数据库里的供应商指向本地协议对端，真实走 HTTP 调用。
#
# 前置：
#   1. 后端运行在 8000（开发机需有 curl 与 python3；部署不需要）
#   2. 协议对端已启动，且服务容器能访问到它：
#      docker compose exec -d api python tests/fixtures/mock_llm.py 8811
#      （跑在 api 容器内，供应商 base_url 用 http://127.0.0.1:8811/v1 即可）
#
# 与 smoke.sh 的区别：smoke.sh 验证降级路径；本脚本验证
# gateway 真的发出 HTTP 请求、解析 usage、写 TokenUsage、产出非降级内容。
set -uo pipefail
BASE=${MECHMIND_BASE:-http://127.0.0.1:8000}
LLM=${MECHMIND_LLM_BASE:-http://127.0.0.1:8811/v1}
EMAIL=${MECHMIND_ADMIN_EMAIL:-admin@mechmind.edu.cn}
PASS=${MECHMIND_ADMIN_PASSWORD:-}
if [ -z "$PASS" ] && [ -f server/.env ]; then
  PASS=$(grep -m1 '^MECHMIND_ADMIN_PASSWORD=' server/.env | cut -d= -f2- | tr -d '"')
fi
[ -n "$PASS" ] || { echo "请先设置 MECHMIND_ADMIN_PASSWORD，或在 server/.env 中配置" >&2; exit 1; }
J() { python3 -c "import sys,json;d=json.load(sys.stdin);print($1)"; }

TOKEN=$(curl -s -X POST "$BASE/api/auth/login" -H 'Content-Type: application/json' \
  -d "{\"identifier\":\"$EMAIL\",\"password\":\"$PASS\"}" | J 'd["access_token"]')
H="Authorization: Bearer $TOKEN"

echo "=========== 1. 录入供应商（指向本地协议对端）==========="
P=$(curl -s -X POST "$BASE/api/v1/mechmind/admin/llm/providers" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"name\":\"本地协议对端\",\"base_url\":\"$LLM\",\"api_key\":\"sk-local-verify\",\"model_standard\":\"local-mock\",\"model_fast\":\"local-mock\",\"model_pro\":\"local-mock\",\"input_price_per_mtok\":1.0,\"output_price_per_mtok\":2.0,\"is_default\":true,\"is_enabled\":true}")
PID=$(echo "$P" | J 'd["id"]')
echo "$P" | J '"  provider_id=",d["id"],"| api_key_masked=",d["api_key_masked"],"| default=",d["is_default"]'

echo
echo "=========== 2. 连通性测试（真实 HTTP）==========="
curl -s -X POST "$BASE/api/v1/mechmind/admin/llm/providers/$PID/test" -H "$H" | J '"  ok=",d["ok"],"| error=",d["error"]'

echo
echo "=========== 3. 当前生效供应商 ==========="
curl -s "$BASE/api/v1/mechmind/admin/llm/status" -H "$H" | J '"  configured=",d["configured"],"| source=",d["source"],"| url=",d["base_url"]'

CU=$(curl -s "$BASE/api/v1/mechmind/courses" -H "$H" | J 'd["courses"][0]["course_uuid"]')
KP=$(curl -s "$BASE/api/v1/mechmind/courses/$CU/knowledge-points" -H "$H" | J 'd["points"][0]["id"]')
echo "  course=$CU kp=$KP"

echo
echo "=========== 4. 答疑（真实 LLM，应 degraded=false 且带引用）==========="
curl -s -X POST "$BASE/api/v1/mechmind/tutor/ask" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"question\":\"机械臂由哪些部分组成？\"}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  refused =",d["refused"],"| degraded =",d["degraded"],"| citations =",len(d["citations"]))
print("  answer  =",d["answer"][:120])
print("  trace   =",[(t["type"], t["elapsed_ms"]) for t in d["trace"]])
'

echo
echo "=========== 5. 生成 quiz（真实 LLM，应 degraded=false 且通过结构校验）==========="
curl -s -X POST "$BASE/api/v1/mechmind/resources/generate" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP,\"resource_type\":\"quiz\"}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin); r=d["resource"]
print("  degraded        =",d["degraded"])
print("  title           =",r["title"])
print("  status          =",r["status"])
print("  validation_error=",r["validation_error"])
print("  questions       =",len(r["content"]["questions"]))
print("  citations       =",len(d["citations"]))
'

echo
echo "=========== 6. 画像（真实 LLM 抽取六维）==========="
curl -s -X POST "$BASE/api/v1/mechmind/profile/chat" -H "$H" -H 'Content-Type: application/json' \
  -d '{"message":"我学过工程力学，想准备机器人比赛，薄弱点是减速器选型，喜欢动画。"}' \
  > /tmp/mm_llm_profile.json
python3 - <<'PY'
import json
d = json.load(open("/tmp/mm_llm_profile.json"))
print("  degraded =", d["degraded"])
for key, value in d["dimensions"].items():
    shown = json.dumps(value, ensure_ascii=False)[:58]
    print("   {:16} = {:<62} conf={}".format(key, shown, d["confidence"][key]))
PY

echo
echo "=========== 7. 路径（真实 LLM 规划）==========="
curl -s -X POST "$BASE/api/v1/mechmind/paths/generate" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"goal\":\"掌握机械臂结构\"}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  degraded =",d["degraded"],"| goal =",d.get("goal",""),"| steps =",len(d.get("steps") or []))
'

echo
echo "=========== 8. SSE 流式答疑（真实 LLM 增量）==========="
curl -sN -X POST "$BASE/api/v1/mechmind/tutor/ask/stream" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"question\":\"关节是怎么驱动的？\"}" \
  | grep -c "^event: delta" | xargs -I{} echo "  delta 事件数 = {}"

echo
echo "=========== 9. 用量统计（应出现真实 token 与成本）==========="
curl -s "$BASE/api/v1/mechmind/admin/llm/usage?days=1" -H "$H" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  totals    =",d["totals"])
print("  by_model  =",d["by_model"])
'

echo
echo "=========== 10. 运行轨迹（token 应非 0）==========="
curl -s "$BASE/api/v1/mechmind/runs?limit=4" -H "$H" \
  | J '"  ",[(r["id"],r["agent_type"],r["status"],r["prompt_tokens"],r["completion_tokens"],round(r["cost_usd"],6)) for r in d["runs"]]'

echo
echo "=========== 11. 清理供应商 ==========="
curl -s -X DELETE "$BASE/api/v1/mechmind/admin/llm/providers/$PID" -H "$H" | J '"  deleted=",d["deleted"]'
echo "=========== 完成 ==========="
