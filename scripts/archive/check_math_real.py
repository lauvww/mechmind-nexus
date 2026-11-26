#!/usr/bin/env python3
"""用真实含公式的分块文本，验证 KaTeX 渲染结果（截图 + DOM 统计）。"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))


def get_token() -> str:
    env = (ROOT / "server" / ".env").read_text(encoding="utf-8")
    pw = next(l.split("=", 1)[1].strip().strip('"').strip("'")
              for l in env.splitlines() if l.startswith("MECHMIND_ADMIN_PASSWORD="))
    out = subprocess.run(
        ["curl", "-s", "-X", "POST", "http://127.0.0.1:8000/api/auth/login",
         "-H", "Content-Type: application/json",
         "-d", json.dumps({"email": "admin@mechmind.edu.cn", "password": pw})],
        capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["access_token"]


async def main() -> None:
    from playwright.async_api import async_playwright
    # 从库里取真实含 $$ 的分块（用 server 的 venv 查询）
    D = chr(36)
    code = (
        "import sys; sys.path.insert(0,'server')\n"
        "from sqlmodel import Session\n"
        "from sqlalchemy import text\n"
        "from app.db import engine\n"
        "D=chr(36)\n"
        "with Session(engine) as s:\n"
        "    for r in s.exec(text('select id, text from mm_knowledge_chunk where text like :p order by id limit 4').bindparams(p=f'%{D*2}%')).all():\n"
        "        print(r[0]); print(r[1][:600])\n"
    )
    out = subprocess.run([sys.executable, "-c", code],
                         capture_output=True, text=True, check=True)
    blocks = out.stdout.split("\n")
    samples = []
    idx = 0
    while idx < len(blocks):
        if blocks[idx].strip().isdigit():
            cid = blocks[idx].strip()
            body = []
            idx += 1
            while idx < len(blocks) and not blocks[idx].strip().isdigit():
                body.append(blocks[idx])
                idx += 1
            samples.append(f"### 来自 chunk {cid}\n\n" + "\n".join(body))
        else:
            idx += 1
    samples = [s for s in samples if s.strip()][:4]

    out_dir = Path("/tmp/opencode/mathcheck")
    out_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1280, "height": 1400})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        await page.goto("http://127.0.0.1:5199/", wait_until="networkidle")
        await page.wait_for_timeout(2000)

        for i, sample in enumerate(samples):
            stats = await page.evaluate(
                """async (sample) => {
                    const mod = await import('/src/utils/markdown.ts')
                    const html = mod.renderMarkdown(sample)
                    const div = document.createElement('div')
                    div.className = 'mm-markdown'
                    div.innerHTML = html
                    document.body.appendChild(div)
                    const katex = div.querySelectorAll('.katex').length
                    const raw = (div.textContent.match(/\\$\\$/g) || []).length
                    const frac = div.querySelectorAll('.katex .mfrac').length
                    const sub = div.querySelectorAll('.katex .msupsub').length
                    return { katex, raw, frac, sub }
                }""", sample)
            print(f"样本 {i}: {json.dumps(stats, ensure_ascii=False)}")

        # 截图：把真实分块挂上去拍一张
        await page.evaluate(
            """async (samples) => {
                const mod = await import('/src/utils/markdown.ts')
                const wrap = document.createElement('div')
                wrap.style.cssText = 'padding:32px;max-width:1100px;font-family:sans-serif'
                wrap.innerHTML = '<h2 style="font-size:22px">公式渲染验证（真实分块）</h2>'
                for (const s of samples) {
                    const d = document.createElement('div')
                    d.className = 'mm-markdown'
                    d.innerHTML = mod.renderMarkdown(s)
                    d.style.cssText = 'border:1px solid #ddd;margin:16px 0;padding:16px;border-radius:8px'
                    wrap.appendChild(d)
                }
                document.body.innerHTML = ''
                document.body.appendChild(wrap)
            }""", samples)
        await page.wait_for_timeout(1500)
        await page.screenshot(path=str(out_dir / "04_real_chunks.png"), full_page=True)

        print("\n控制台错误:", errors[:5] if errors else "无")
        await browser.close()
    print(f"截图在 {out_dir / '04_real_chunks.png'}")


asyncio.run(main())
