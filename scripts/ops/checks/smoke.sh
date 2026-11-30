#!/usr/bin/env bash
# 机理智枢后端端到端验收脚本（真实 HTTP，真实 SQLite；无 LLM key 时走降级）。
# 用法：bash scripts/ops/checks/smoke.sh（后端需已在 8000 运行）
#
# 这是**开发机**上的验收脚本，需要宿主有 curl 与 python3（只用来解析 JSON）。
# 部署本身不需要宿主 Python/Node，两者不是一回事。
set -uo pipefail
BASE=${MECHMIND_BASE:-http://127.0.0.1:8000}
EMAIL=${MECHMIND_ADMIN_EMAIL:-}
PASS=${MECHMIND_ADMIN_PASSWORD:-}
if [ -f server/.env ]; then
  [ -n "$EMAIL" ] || EMAIL=$(grep -m1 '^MECHMIND_ADMIN_EMAIL=' server/.env | cut -d= -f2- | tr -d '"')
  [ -n "$PASS" ] || PASS=$(grep -m1 '^MECHMIND_ADMIN_PASSWORD=' server/.env | cut -d= -f2- | tr -d '"')
fi
[ -n "$EMAIL" ] || { echo "请先设置 MECHMIND_ADMIN_EMAIL，或在 server/.env 中配置" >&2; exit 1; }
[ -n "$PASS" ] || { echo "请先设置 MECHMIND_ADMIN_PASSWORD，或在 server/.env 中配置" >&2; exit 1; }
J() { python3 -c "import sys,json;d=json.load(sys.stdin);print($1)"; }

echo "=========== 0. 健康检查 ==========="
curl -s "$BASE/api/health"; echo

echo
echo "=========== 1. 登录 ==========="
TOKEN=$(curl -s -X POST "$BASE/api/auth/login" -H 'Content-Type: application/json' \
  -d "{\"identifier\":\"$EMAIL\",\"password\":\"$PASS\"}" | J 'd["access_token"]')
H="Authorization: Bearer $TOKEN"
echo "token length = ${#TOKEN}"
curl -s "$BASE/api/auth/me" -H "$H" | J 'd["email"], d["role"]'

echo
echo "=========== 2. 建课程 ==========="
CU=$(curl -s -X POST "$BASE/api/v1/mechmind/courses" -H "$H" -H 'Content-Type: application/json' \
  -d '{"title":"机械原理与机器人技术","description":"机械臂结构、关节驱动与控制系统","status":"published"}' | J 'd["course_uuid"]')
echo "course_uuid = $CU"

echo
echo "=========== 3. 建 2 章 ==========="
CH1=$(curl -s -X POST "$BASE/api/v1/mechmind/courses/$CU/chapters" -H "$H" -H 'Content-Type: application/json' \
  -d '{"title":"第一章 机械臂结构","description":"基座、连杆、关节与末端执行器"}' | J 'd["id"]')
CH2=$(curl -s -X POST "$BASE/api/v1/mechmind/courses/$CU/chapters" -H "$H" -H 'Content-Type: application/json' \
  -d '{"title":"第二章 关节驱动与控制","description":"伺服电机、减速器与闭环控制"}' | J 'd["id"]')
echo "chapter ids = $CH1, $CH2"

echo
echo "=========== 4. 建 3 个知识点 ==========="
KP1=$(curl -s -X POST "$BASE/api/v1/mechmind/courses/$CU/knowledge-points" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"chapter_id\":$CH1,\"code\":\"1.1\",\"title\":\"机械臂的组成\",\"objectives\":[\"说出机械臂四个组成部分\"],\"difficulty\":\"easy\",\"keywords\":[\"机械臂\",\"基座\",\"连杆\",\"关节\",\"末端执行器\"],\"order_index\":1}" | J 'd["id"]')
KP2=$(curl -s -X POST "$BASE/api/v1/mechmind/courses/$CU/knowledge-points" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"chapter_id\":$CH1,\"code\":\"1.2\",\"parent_code\":\"1.1\",\"title\":\"末端执行器与工作空间\",\"objectives\":[\"说明末端执行器类型\"],\"difficulty\":\"medium\",\"keywords\":[\"末端执行器\",\"工作空间\",\"自由度\"],\"order_index\":2}" | J 'd["id"]')
KP3=$(curl -s -X POST "$BASE/api/v1/mechmind/courses/$CU/knowledge-points" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"chapter_id\":$CH2,\"code\":\"2.1\",\"title\":\"伺服电机与闭环控制\",\"objectives\":[\"说明伺服电机工作原理\"],\"difficulty\":\"hard\",\"keywords\":[\"伺服电机\",\"编码器\",\"减速器\",\"闭环\"],\"order_index\":3}" | J 'd["id"]')
echo "knowledge point ids = $KP1, $KP2, $KP3"
curl -s "$BASE/api/v1/mechmind/courses/$CU/knowledge-points" -H "$H" | J '"count=",d["count"],"tree codes=",[n["code"] for n in d["tree"]]'

echo
echo "=========== 5. 上传 2 段知识文本（自动索引）==========="
curl -s -X POST "$BASE/api/v1/mechmind/knowledge/documents" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP1,\"title\":\"机械臂结构讲义\",\"license\":\"CC BY 4.0 / 课程组自编\",\"raw_text\":\"机械臂由基座、连杆、关节和末端执行器四部分组成。基座固定在地面或移动平台上，提供支撑与整体回转自由度。连杆连接各关节，决定机械臂的工作空间大小。末端执行器安装在最后一个关节上，用于抓取、焊接或喷涂工件。\"}" \
  | J '"  ",d["id"], d["title"], "chunks=",d["chunk_count"], d["license"]'
curl -s -X POST "$BASE/api/v1/mechmind/knowledge/documents" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP1,\"title\":\"关节驱动说明\",\"license\":\"CC BY-NC-SA 4.0 / 课程组自编\",\"raw_text\":\"关节通常由伺服电机驱动，配合减速器提升输出扭矩。编码器实时反馈关节角度，控制器据此完成闭环位置控制。常见的六轴工业机器人共有六个旋转关节，每个关节对应一个自由度。\"}" \
  | J '"  ",d["id"], d["title"], "chunks=",d["chunk_count"], d["license"]'

echo
echo "=========== 6. 索引状态 ==========="
curl -s "$BASE/api/v1/mechmind/knowledge/index/status?course_uuid=$CU" -H "$H" \
  | J '"  documents=",d["document_count"],"chunks=",d["chunk_count"],"tokens=",d["token_estimate"]'

echo
echo "=========== 7. 检索：库内 vs 库外 ==========="
printf "  库内「机械臂由哪些部分组成」→ "
curl -s --get "$BASE/api/v1/mechmind/knowledge/search" -H "$H" \
  --data-urlencode "course_uuid=$CU" --data-urlencode "q=机械臂由哪些部分组成" \
  | J '"has_evidence=",d["has_evidence"],"count=",d["count"],"top=",d["candidates"][0]["title"]'
printf "  库外「量子纠缠的退相干时间」→ "
curl -s --get "$BASE/api/v1/mechmind/knowledge/search" -H "$H" \
  --data-urlencode "course_uuid=$CU" --data-urlencode "q=量子纠缠的退相干时间" \
  | J '"has_evidence=",d["has_evidence"],"count=",d["count"]'

echo
echo "=========== 8. 画像对话两轮 ==========="
curl -s -X POST "$BASE/api/v1/mechmind/profile/chat" -H "$H" -H 'Content-Type: application/json' \
  -d '{"message":"我是机电一体化专业大二学生，学过机械制图和工程力学，想准备明年的工业机器人技能大赛，每天能学2小时，喜欢看动画和动手拆装。"}' \
  | J '"  round1 degraded=",d["degraded"],"| dims=",sorted(d["dimensions"])'
curl -s -X POST "$BASE/api/v1/mechmind/profile/chat" -H "$H" -H 'Content-Type: application/json' \
  -d '{"message":"我的薄弱环节是减速器选型和闭环参数整定，希望多讲视觉引导抓取的案例。"}' \
  | J '"  round2 degraded=",d["degraded"],"| weaknesses=",d["dimensions"].get("weaknesses")'
echo "  GET /profile:"
curl -s "$BASE/api/v1/mechmind/profile" -H "$H" > /tmp/mm_profile.json
python3 - <<'PY'
import json
d = json.load(open("/tmp/mm_profile.json"))
print("    exists =", d["exists"])
for key, value in d["dimensions"].items():
    shown = json.dumps(value, ensure_ascii=False)[:68]
    print("    {:16} = {:<70} conf={}".format(key, shown, d["confidence"][key]))
PY

echo
echo "=========== 9. 生成 quiz（无 key → degraded，内容来自知识库原文）==========="
curl -s -X POST "$BASE/api/v1/mechmind/resources/generate" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP1,\"resource_type\":\"quiz\"}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin); r=d["resource"]; c=r["content"]
print("  degraded  =",d["degraded"],"| status =",r["status"],"| citations =",len(d["citations"]))
print("  notice    =",c.get("notice"))
print("  questions =",len(c["questions"]))
print("  q1 stem   =",c["questions"][0]["stem"][:70])
print("  q1 answer =",c["questions"][0]["answer"][:70])
print("  citation1 =",d["citations"][0]["title"],"/",d["citations"][0]["license"])
print("  trace     =",[t["type"] for t in d["trace"]])
'

echo
echo "=========== 10. 其余四类资源 ==========="
for T in doc mindmap reading animation; do
  printf "  %-10s → " "$T"
  curl -s -X POST "$BASE/api/v1/mechmind/resources/generate" -H "$H" -H 'Content-Type: application/json' \
    -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP1,\"resource_type\":\"$T\"}" \
    | python3 -c "
import sys,json
d=json.load(sys.stdin); c=d['resource']['content']
key={'doc':'sections','mindmap':'children','reading':'items','animation':'scenes'}['$T']
print('degraded=',d['degraded'],'status=',d['resource']['status'],key+'=',len(c[key]),'citations=',len(d['citations']))
"
done

echo
echo "=========== 11. 辅导：库内问题 ==========="
curl -s -X POST "$BASE/api/v1/mechmind/tutor/ask" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"question\":\"机械臂由哪些部分组成？\"}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  refused =",d["refused"],"| degraded =",d["degraded"],"| citations =",len(d["citations"]))
print("  answer  =",d["answer"][:150].replace("\n"," "))
print("  cite1   =",d["citations"][0]["title"],"|",d["citations"][0].get("kp_title"))
'

echo
echo "=========== 12. 辅导：库外问题（应 refused）==========="
curl -s -X POST "$BASE/api/v1/mechmind/tutor/ask" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"question\":\"2026 年世界杯冠军是哪支球队？\"}" \
  | J '"  refused =",d["refused"],"| reason =",d["reason"]'

echo
echo "=========== 13. 生成路径 ==========="
curl -s -X POST "$BASE/api/v1/mechmind/paths/generate" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"goal\":\"掌握机械臂结构与驱动\"}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  degraded =",d["degraded"],"| steps =",len(d["steps"]))
for s in d["steps"]:
    print("   {}. {} {} [{}] {}min".format(s["order_index"], s["kp_code"], s["kp_title"], s["action"], s["est_minutes"]))
'
printf "  current → "
curl -s "$BASE/api/v1/mechmind/paths/current?course_uuid=$CU" -H "$H" \
  | J '"exists=",d["exists"],"total=",d["path"]["total_steps"],"completed=",d["path"]["completed_steps"]'

echo
echo "=========== 14. 提交作答 → 批改 → 掌握度 ==========="
RES=$(curl -s --get "$BASE/api/v1/mechmind/resources" -H "$H" \
  --data-urlencode "course_uuid=$CU" --data-urlencode "resource_type=quiz" | J 'd["resources"][0]["id"]')
echo "  quiz resource_id = $RES"
ITEMS=$(curl -s "$BASE/api/v1/mechmind/resources/$RES/quiz-items" -H "$H")
echo "$ITEMS" | J '"  quiz items =",d["count"],"| first id =",d["items"][0]["id"]'
BODY=$(echo "$ITEMS" | python3 -c '
import json,sys
d=json.load(sys.stdin)
answers=[{"quiz_item_id": it["id"], "answer": (it.get("answer") or "伺服电机加减速器编码器闭环")} for it in d["items"]]
print(json.dumps({"answers": answers}, ensure_ascii=False))
')
curl -s -X POST "$BASE/api/v1/mechmind/assess/attempts" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"resource_id\":$RES,$(echo "$BODY" | sed 's/^{//;s/}$//')}" \
  | python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  score = {:.2f} (满分 {} 题) | correct = {} | degraded = {}".format(d["score"], d["total"], d["correct"], d["degraded"]))
print("  per-item:",[(x["quiz_item_id"], x["correct"], x["score"]) for x in d["details"]])
print("  mastery changes:",[(m["kp_id"], m["before"], "→", m["after"], "attempts", m["attempts"]) for m in d["mastery"]])
print("  weak kps:",d["weak_knowledge_points"])
'
echo "  GET /assess/mastery:"
curl -s "$BASE/api/v1/mechmind/assess/mastery" -H "$H" \
  | J '"   count=",d["count"],"| rows=",[(r["kp_code"],r["mastery"],r["attempts"],r["weak"]) for r in d["mastery"]]'

echo
echo "=========== 15. 运行轨迹 ==========="
curl -s "$BASE/api/v1/mechmind/runs?limit=5" -H "$H" \
  | J '"  total=",d["count"],"| recent=",[(r["id"],r["agent_type"],r["status"],r["trace_steps"]) for r in d["runs"]]'
RUN=$(curl -s "$BASE/api/v1/mechmind/runs?agent_type=tutor&limit=1" -H "$H" | J 'd["runs"][0]["id"]')
echo "  tutor run #$RUN trace:"
curl -s "$BASE/api/v1/mechmind/runs/$RUN" -H "$H" \
  | python3 -c 'import sys,json;d=json.load(sys.stdin);[print("   ",t["type"],"|",t["summary"][:60],"|",t["elapsed_ms"],"ms") for t in d["trace"]]'

echo
echo "=========== 16. SSE 流式（资源生成）==========="
curl -sN -X POST "$BASE/api/v1/mechmind/resources/generate/stream" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP1,\"resource_type\":\"mindmap\"}" \
  | grep -E "^event:" | sort | uniq -c

echo
echo "=========== 17. SSE 流式（辅导）==========="
curl -sN -X POST "$BASE/api/v1/mechmind/tutor/ask/stream" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"question\":\"关节是怎么驱动的？\"}" \
  | grep -E "^event:" | sort | uniq -c

echo
echo "=========== 18. 3D 资源 CRUD ==========="
# glb_path 只接受本系统已上传的 GLB 媒体（media_uuid），先传一个最小 GLB
TMPGLB=$(mktemp --suffix=.glb)
printf 'glTF\x02\x00\x00\x00' > "$TMPGLB"
GMEDIA=$(curl -s -X POST "$BASE/api/media" -H "$H" -F "file=@$TMPGLB;type=application/octet-stream" | J 'd["media_uuid"]')
rm -f "$TMPGLB"
A=$(curl -s -X POST "$BASE/api/v1/mechmind/assets3d" -H "$H" -H 'Content-Type: application/json' \
  -d "{\"course_uuid\":\"$CU\",\"kp_id\":$KP1,\"name\":\"六轴机械臂\",\"glb_path\":\"$GMEDIA\",\"manifest\":{\"nodes\":[\"base\",\"link1\"]},\"hotspots\":[{\"node\":\"base\",\"label\":\"基座\"}],\"status\":\"published\"}")
AID=$(echo "$A" | J 'd["id"]')
echo "$A" | J '"  created id=",d["id"],"| manifest=",d["manifest"],"| hotspots=",d["hotspots"]'
curl -s -X PATCH "$BASE/api/v1/mechmind/assets3d/$AID" -H "$H" -H 'Content-Type: application/json' \
  -d '{"hotspots":[{"node":"link1","label":"连杆"}]}' | J '"  patched hotspots=",d["hotspots"]'
curl -s "$BASE/api/v1/mechmind/assets3d?course_uuid=$CU" -H "$H" | J '"  list count=",d["count"]'

echo
echo "=========== 19. LLM 供应商管理（key 只写不读）==========="
P=$(curl -s -X POST "$BASE/api/v1/mechmind/admin/llm/providers" -H "$H" -H 'Content-Type: application/json' \
  -d '{"name":"示例供应商","base_url":"https://api.example.com/v1","api_key":"sk-should-never-leak","model_standard":"example-model"}')
echo "$P" | J '"  id=",d["id"],"| api_key_set=",d["api_key_set"],"| masked=",d["api_key_masked"]'
PID=$(echo "$P" | J 'd["id"]')
if curl -s "$BASE/api/v1/mechmind/admin/llm/providers" -H "$H" | grep -q "sk-should-never-leak"; then
  echo "  !! 明文 key 泄露（异常）"
else
  echo "  明文 key 未出现在任何响应中 ✓"
fi
curl -s -X POST "$BASE/api/v1/mechmind/admin/llm/providers/$PID/test" -H "$H" -w '\n  HTTP %{http_code}\n' | head -c 300; echo
curl -s -X DELETE "$BASE/api/v1/mechmind/admin/llm/providers/$PID" -H "$H" | J '"  deleted=",d["deleted"]'

echo
echo "=========== 20. 用量统计 ==========="
curl -s "$BASE/api/v1/mechmind/admin/llm/usage?days=7" -H "$H" \
  | J '"  totals=",d["totals"],"| models=",d["by_model"]'

echo
echo "=========== 完成 ==========="
