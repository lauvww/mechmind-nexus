#!/usr/bin/env python3
"""验证 $$ 公式在页面上的真实渲染结果：截图 + 检查 KaTeX DOM。"""
import asyncio
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))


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

    token = get_token()
    out_dir = Path("/tmp/opencode/mathcheck")
    out_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1440, "height": 1000})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        await page.goto("http://127.0.0.1:5199/login", wait_until="networkidle")
        await page.evaluate(
            """([tk]) => {
                localStorage.setItem('mechmind_token', tk)
                localStorage.setItem('mechmind_user', JSON.stringify({
                    id: 1, email: 'admin@mechmind.edu.cn', username: '管理员',
                    role: 'admin', is_active: true
                }))
            }""", [token])
        await page.goto("http://127.0.0.1:5199/dash", wait_until="networkidle")
        await page.wait_for_timeout(2500)
        # 确认已登录（能看到侧边栏/导航）
        logged = await page.evaluate("!!document.querySelector('.mm-layout, .el-menu, nav')")
        print("已登录态:", logged)

        # 直接测渲染：用一个含 $$ 公式的分块，走知识库预览
        # 先从 API 拿一个含 $$ 的 chunk
        import urllib.request
        req = urllib.request.Request(
            "http://127.0.0.1:8000/api/v1/mechmind/knowledge/search"
            "?course_uuid=course_547da46266ec4d0d94ea&q=%E8%BD%AE%E8%BE%85%E4%BC%A0%E5%8A%A8"
            "&limit=5",
            headers={"Authorization": f"Bearer {token}"})
        data = json.loads(urllib.request.urlopen(req).read())
        chunk_with_math = next(
            (c for c in data.get("candidates", []) if "$$" in c.get("text", "")), None)

        # 用知识库页面打开 doc12（带传动/齿轮传动笔记，含 $$）
        # 打开知识库页，等表格出现真实资料
        # 先点侧边栏「知识库」菜单，确保路由真正切过去
        await page.goto("http://127.0.0.1:5199/#/courses", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        menu = await page.query_selector("text=知识库")
        if menu:
            await menu.click()
            print("已点击知识库菜单")
        else:
            print("未找到知识库菜单，菜单项:", [ (await m.inner_text()).strip()[:8] for m in await page.query_selector_all(".el-menu-item, .mm-nav a, nav a") ][:14])
        await page.wait_for_timeout(3000)
        print("当前 URL:", page.url)
        # 课程详情页里有 tab，点「知识库」tab
        for label in ("知识库", "资料", "知识点"):
            tab = await page.query_selector(f"text={label}")
            if tab:
                await tab.click()
                print(f"已点击 tab：{label}")
                await page.wait_for_timeout(2500)
                break
        print("切 tab 后 URL:", page.url)
        print("表格行数:", len(await page.query_selector_all("table tbody tr")))
        print("按钮:", [ (await b.inner_text()).strip()[:10] for b in await page.query_selector_all("button") ][:16])
        # 知识库页需要先选课程
        print("页面 select 数:", len(await page.query_selector_all(".el-select")))
        print("页面按钮:", [ (await b.inner_text()).strip()[:12] for b in await page.query_selector_all("button") ][:12])
        print("URL:", page.url)
        sel = await page.query_selector(".el-select")
        if sel:
            await sel.click()
            await page.wait_for_timeout(800)
            opt = await page.query_selector(".el-select-dropdown__item:has-text('机械设计')")
            if opt:
                await opt.click()
                print("已选择课程：机械设计")
            await page.keyboard.press("Escape")
        await page.wait_for_timeout(3000)
        try:
            await page.wait_for_selector("table tbody tr", timeout=10000)
        except Exception:
            body = await page.inner_text("body")
            print("页面无表格，正文前 300 字:", body[:300])
        await page.screenshot(path=str(out_dir / "01_knowledge.png"), full_page=False)

        # 打开 doc12（齿轮传动笔记，含 $$ 公式）的分块预览
        rows = await page.query_selector_all("table tbody tr")
        print(f"表格 {len(rows)} 行")
        await page.screenshot(path=str(out_dir / "02_table.png"), full_page=False)
        # 直接点第一行的「分块」按钮
        if rows:
            btn = await rows[0].query_selector("button:has-text('分块')")
            if btn:
                await btn.click()
                await page.wait_for_timeout(3000)
                await page.screenshot(path=str(out_dir / "03_chunks.png"), full_page=False)
                # 统计弹窗里的 KaTeX
                st = await page.evaluate("""() => {
                    const dlg = document.querySelector('.el-dialog, .el-drawer')
                    if (!dlg) return { found: false }
                    return {
                        found: true,
                        katex: dlg.querySelectorAll('.katex').length,
                        rawDollar: (dlg.textContent.match(/\$\$/g) || []).length,
                        mathBlock: dlg.querySelectorAll('.mm-math-block').length,
                    }
                }""")
                print("分块弹窗统计:", json.dumps(st, ensure_ascii=False))

        # 在页面上直接注入一段含 $$ 的 Markdown 测渲染（组件级验证）
        sample = (
            "## 2-6 机械零件的设计准则\n\n"
            "### 强度准则\n\n"
            "$$ \\sigma \\leq \\frac{\\sigma_{lim}}{[S]} $$\n\n"
            "安全系数：\n\n"
            "$$ S_{\\sigma} = \\frac{\\sigma_{lim}}{\\sigma} \\geq [S_{\\sigma}] $$\n\n"
            "### 寿命准则\n\n影响寿命的主要因素：腐蚀、磨损、接触疲劳。\n\n"
            "$$ \\sigma_a = \\frac{\\sigma_{max}}{2} $$\n"
        )
        html = await page.evaluate(
            """async (sample) => {
                const mod = await import('/src/utils/markdown.ts')
                return mod.renderMarkdown(sample)
            }""", sample)
        (out_dir / "rendered.html").write_text(html, encoding="utf-8")

        # 统计 KaTeX 渲染结果
        stats = await page.evaluate(
            """async (sample) => {
                const mod = await import('/src/utils/markdown.ts')
                const html = mod.renderMarkdown(sample)
                const div = document.createElement('div')
                div.innerHTML = html
                document.body.appendChild(div)
                const katex = div.querySelectorAll('.katex').length
                const mathBlocks = div.querySelectorAll('.mm-math-block').length
                const rawDollar = (div.textContent.match(/\\$\\$/g) || []).length
                const annotations = [...div.querySelectorAll('.katex .base')].length
                const hasSigma = !!div.querySelector('.katex .mord.mathnormal')
                const hasFrac = div.querySelectorAll('.katex .mfrac').length
                const hasLeq = div.querySelectorAll('.katex .mrel').length
                return { katex, mathBlocks, rawDollar, annotations, hasSigma, hasFrac, hasLeq }
            }""", sample)
        print("渲染统计:", json.dumps({k: v for k, v in stats.items() if k != 'html'}, ensure_ascii=False, indent=1))
        await page.screenshot(path=str(out_dir / "02_sample.png"), full_page=False)

        print("\n控制台错误:", errors[:5] if errors else "无")
        await browser.close()

    print(f"\n截图与产物在 {out_dir}")


asyncio.run(main())
