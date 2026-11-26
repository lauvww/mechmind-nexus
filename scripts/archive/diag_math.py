#!/usr/bin/env python3
"""精确诊断：从浏览器抓真实 DOM，看 $$ 到底变成了什么。"""
import asyncio
import json
from pathlib import Path


async def main() -> None:
    from playwright.async_api import async_playwright

    data = json.loads(Path("/tmp/opencode/mathsamples.json").read_text(encoding="utf-8"))
    item = data[0]  # doc3，含 $$ \sigma \leq \frac{\sigma_{\lim}}{S} $$

    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1200, "height": 1200})
        await page.goto("http://127.0.0.1:5199/", wait_until="networkidle")
        await page.wait_for_timeout(1500)

        md = f"强度准则 {item['context']}"

        # 1) 先拿 renderMarkdown 的原始输出
        html = await page.evaluate(
            """async (md) => {
                const mod = await import('/src/utils/markdown.ts')
                return mod.renderMarkdown(md)
            }""", md)
        print("=== renderMarkdown 输出（前 600 字）===")
        print(html[:600])
        print()

        # 2) 挂到 DOM 后看 textContent 与实际显示
        info = await page.evaluate(
            """async (md) => {
                const mod = await import('/src/utils/markdown.ts')
                const html = mod.renderMarkdown(md)
                const div = document.createElement('div')
                div.className = 'mm-markdown'
                div.innerHTML = html
                document.body.innerHTML = ''
                document.body.appendChild(div)
                // 等一帧让布局稳定
                await new Promise(r => requestAnimationFrame(r))
                const katexEls = div.querySelectorAll('.katex')
                const first = katexEls[0]
                return {
                    html_len: html.length,
                    katex_count: katexEls.length,
                    textContent: div.textContent.slice(0, 300),
                    first_katex_text: first ? first.textContent : null,
                    first_katex_html: first ? first.outerHTML.slice(0, 200) : null,
                    // KaTeX 字体是否加载
                    katex_font_loaded: document.fonts ? document.fonts.check('10px KaTeX_Main') : 'n/a',
                    body_font: getComputedStyle(div).fontFamily,
                }
            }""", md)
        print("=== 浏览器 DOM 信息 ===")
        print(json.dumps(info, ensure_ascii=False, indent=1))
        await page.screenshot(path="/tmp/opencode/mathcheck/06_diag.png", full_page=False)
        await browser.close()


asyncio.run(main())
