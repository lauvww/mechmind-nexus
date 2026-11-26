#!/usr/bin/env python3
"""用真实公式样本（从 mathsamples.json 读）验证 KaTeX 渲染并截图。"""
import asyncio
import json
from pathlib import Path

SAMPLES = Path("/tmp/opencode/mathsamples.json")


async def main() -> None:
    from playwright.async_api import async_playwright

    data = json.loads(SAMPLES.read_text(encoding="utf-8"))
    # 取有实质内容的公式（排除单字母），并按资料分散取样
    real = [x for x in data if len(x["formula"]) > 3][:8]

    out_dir = Path("/tmp/opencode/mathcheck")
    out_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1200, "height": 1600})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        await page.goto("http://127.0.0.1:5199/", wait_until="networkidle")
        await page.wait_for_timeout(1500)

        total_katex = 0
        total_raw = 0
        for i, item in enumerate(real):
            md = f"### {item['title']}\n\n{item['context']}"
            stats = await page.evaluate(
                """async (md) => {
                    const mod = await import('/src/utils/markdown.ts')
                    const html = mod.renderMarkdown(md)
                    const div = document.createElement('div')
                    div.innerHTML = html
                    return {
                        katex: div.querySelectorAll('.katex').length,
                        raw: (div.textContent.match(/\\$\\$/g) || []).length,
                        ok: div.querySelectorAll('.katex .katex-html').length,
                    }
                }""", md)
            total_katex += stats["katex"]
            total_raw += stats["raw"]
            print(f"样本 {i} doc{item['doc']:4d}: katex={stats['katex']} 残留$$={stats['raw']} | $$ {item['formula'][:44]} $$")

        # 截图：把真实上下文挂上去
        await page.evaluate(
            """async (items) => {
                const mod = await import('/src/utils/markdown.ts')
                const wrap = document.createElement('div')
                wrap.style.cssText = 'padding:36px;max-width:1080px;font-family:system-ui'
                wrap.innerHTML = '<h1 style="font-size:24px;margin-bottom:24px">公式渲染验证（真实分块上下文）</h1>'
                for (const it of items) {
                    const d = document.createElement('div')
                    d.className = 'mm-markdown'
                    d.innerHTML = mod.renderMarkdown('### ' + it.title + '\\n\\n' + it.context)
                    d.style.cssText = 'border:1px solid #e0e0e0;margin:18px 0;padding:18px;border-radius:10px;background:#fafafa'
                    wrap.appendChild(d)
                }
                document.body.innerHTML = ''
                document.body.style.background = '#fff'
                document.body.appendChild(wrap)
            }""", real)
        await page.wait_for_timeout(2000)
        await page.screenshot(path=str(out_dir / "05_real_formulas.png"), full_page=True)

        print(f"\n合计: katex={total_katex} 残留$$={total_raw}")
        print("控制台错误:", errors[:5] if errors else "无")
        await browser.close()
    print(f"截图在 {out_dir / '05_real_formulas.png'}")


asyncio.run(main())
