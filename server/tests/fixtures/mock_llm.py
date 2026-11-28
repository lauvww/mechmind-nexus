"""一个最小的 OpenAI 兼容协议对端，用于端到端验证「真实 HTTP 调用 LLM」链路。

用途：在没有真实 API key 的机器上，验证 gateway 的协议实现是否正确
（URL、Bearer 头、JSON 体、usage 解析、SSE 增量、错误码）。

**它不是 mock 被测逻辑**：被测的 gateway / Agent / 校验 / 落库全部是生产代码，
只有"上游模型服务"被替换成这个本地实现。

用法：
    python server/tests/fixtures/mock_llm.py 8811
然后把它当作供应商 base_url：http://127.0.0.1:8811/v1
"""

from __future__ import annotations

import json
import sys

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="Mock OpenAI-Compatible Endpoint")


def _profile_payload() -> str:
    """一份六维齐全的画像 JSON。"""
    return json.dumps(
        {
            "knowledge_base": "已学过工程力学与机械制图",
            "cognitive_style": "视觉型，偏好动画演示",
            "pace": "每天 2 小时，节奏稳定",
            "goal": "备战工业机器人技能大赛",
            "weaknesses": ["减速器选型", "闭环参数整定"],
            "interests": ["机器人", "视觉引导"],
            "confidence": {
                "knowledge_base": 0.9,
                "cognitive_style": 0.8,
                "pace": 0.7,
                "goal": 0.9,
                "weaknesses": 0.6,
                "interests": 0.75,
            },
            "reply": "已记录：你的薄弱点在减速器选型与闭环整定。",
        },
        ensure_ascii=False,
    )


def _path_payload(user_text: str) -> str:
    """从用户提示词里抽 kp_code 拼一条合法路径。

    真实实现应由模型规划；这个对端只保证"结构合法 + kp 真实存在"，
    以便验证校验器与落库链路。
    """
    import re

    # 只认行首形如 "- 1.1 标题：..." 的知识点编号，避免把"掌握度 1.00"当成 kp_code
    codes = re.findall(r"(?m)^-\s*([0-9]+\.[0-9]+)\s", user_text)
    codes = list(dict.fromkeys(codes))[:6]
    steps = [
        {
            "kp_code": code,
            "action": "learn" if index == 0 else ("practice" if index % 2 else "review"),
            "est_minutes": 30 + index * 10,
            "reason": f"按掌握度排序：先巩固 {code}",
        }
        for index, code in enumerate(codes[:6])
    ]
    if len(steps) < 2:
        steps.append({"kp_code": codes[0] if codes else "1.1", "action": "review", "est_minutes": 20, "reason": "复习"})
    return json.dumps(
        {
            "goal": "掌握机械臂结构与驱动原理",
            "rationale": "依据画像中的薄弱环节（减速器选型）与课程知识点顺序安排",
            "steps": steps,
        },
        ensure_ascii=False,
    )


def _quiz_payload() -> str:
    """一份结构合法的测验 JSON。"""
    return json.dumps(
        {
            "title": "机械臂组成测验（协议对端生成）",
            "instructions": "选择正确项",
            "questions": [
                {
                    "stem": "机械臂由哪些部分组成？",
                    "question_type": "single_choice",
                    "options": ["基座、连杆、关节、末端执行器", "仅基座"],
                    "answer": "A",
                    "explanation": "资料原文列出了四个组成部分。",
                },
                {
                    "stem": "基座提供整体回转自由度。",
                    "question_type": "true_false",
                    "options": [],
                    "answer": "true",
                    "explanation": "基座提供支撑与回转自由度。",
                },
                {
                    "stem": "简述末端执行器的作用。",
                    "question_type": "short_answer",
                    "options": [],
                    "answer": "用于抓取、焊接或喷涂工件",
                    "explanation": "见资料原文。",
                    "rubric": ["抓取", "焊接"],
                },
            ],
        },
        ensure_ascii=False,
    )


@app.post("/v1/chat/completions")
async def chat(request: Request):  # noqa: ANN201
    """按请求内容决定返回答疑文本还是结构化测验 JSON。"""
    body = await request.json()
    messages = body.get("messages") or []
    system = " ".join(m.get("content", "") for m in messages if m.get("role") == "system")
    user = " ".join(m.get("content", "") for m in messages if m.get("role") == "user")

    # 按系统提示词判断"这个请求想要什么"——顺序很重要：
    # 路径规划与画像都用 json_object 模式，不能只看 response_format。
    if "路径规划" in system or "学习路径" in system:
        content = _path_payload(user)
    elif "画像" in system:
        content = _profile_payload()
    elif body.get("response_format") or "试卷" in system or "测验" in system or "题目" in system:
        content = _quiz_payload()
    else:
        content = (
            "机械臂由基座、连杆、关节和末端执行器四部分组成 [1]。"
            "基座提供支撑与回转自由度，连杆决定工作空间，"
            "末端执行器负责抓取、焊接或喷涂工件 [1]。"
        )

    if body.get("stream"):
        async def events():  # noqa: ANN202
            for index in range(0, len(content), 12):
                payload = {
                    "choices": [{"delta": {"content": content[index : index + 12]}}],
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return JSONResponse(
        {
            "id": "chatcmpl-local",
            "object": "chat.completion",
            "model": body.get("model", "local-mock"),
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 320, "completion_tokens": 180, "total_tokens": 500},
        }
    )


@app.get("/v1/models")
async def models() -> dict:
    """供连通性检查使用。"""
    return {"data": [{"id": "local-mock", "object": "model"}]}


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8811
    print(f"mock OpenAI endpoint on http://127.0.0.1:{port}/v1")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
