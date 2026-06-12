"""
debug_tabs.py - 诊断 B站 tab 内容是否在 DOM 中
运行方式：python debug_tabs.py
"""
from playwright.sync_api import sync_playwright

URL    = "http://192.168.1.3:8090/document-management-system/"
SEARCH = "Enterprise-grade document control"

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    ctx  = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()

    print(f"Loading: {URL}")
    page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
    page.wait_for_timeout(3_000)

    # ── 1. 全页 body.textContent 检查 ─────────────────────────
    in_body = page.evaluate(
        f"() => document.body.textContent.includes('{SEARCH}')"
    )
    print(f"\n[1] Text in body.textContent   : {in_body}")

    # ── 2. main / 常见容器检查 ────────────────────────────────
    in_main = page.evaluate(
        f"""() => {{
        const m = document.querySelector('main,[role=main],article,body');
        return m ? m.textContent.includes('{SEARCH}') : false;
        }}"""
    )
    print(f"[2] Text in main.textContent   : {in_main}")

    # ── 3. iframe 检查 ────────────────────────────────────────
    frames = page.frames
    print(f"[3] Total frames               : {len(frames)}")
    for i, fr in enumerate(frames):
        try:
            found = fr.evaluate(
                f"() => document.body ? document.body.textContent.includes('{SEARCH}') : false"
            )
            print(f"    frame[{i}] {fr.url[:60]:60s} found={found}")
        except Exception as e:
            print(f"    frame[{i}] error: {e}")

    # ── 4. tab 元素统计 ───────────────────────────────────────
    tab_info = page.evaluate(
        """() => {
        const tabs = [...document.querySelectorAll('[role=tab]')];
        return tabs.map(t => ({
            text: t.innerText.trim().slice(0, 60),
            selected: t.getAttribute('aria-selected'),
            controls: t.getAttribute('aria-controls'),
        }));
        }"""
    )
    print(f"\n[4] role=tab count             : {len(tab_info)}")
    for t in tab_info:
        print(f"    tab: {t['text']!r:40s} selected={t['selected']}  controls={t['controls']}")

    # ── 5. 逐个点击 tab，检查文本是否出现 ────────────────────
    print(f"\n[5] Clicking each tab and checking for text...")
    tab_els = page.locator("[role='tab']").all()
    for i, el in enumerate(tab_els):
        try:
            label = (el.inner_text() or "").strip()[:40]
            el.click(timeout=2_000)
            page.wait_for_timeout(800)
            found_after = page.evaluate(
                f"() => document.body.textContent.includes('{SEARCH}')"
            )
            print(f"    after click tab[{i}] {label!r:40s} → found={found_after}")
        except Exception as e:
            print(f"    tab[{i}] click error: {e}")

    ctx.close()
    browser.close()
    print("\nDone.")
