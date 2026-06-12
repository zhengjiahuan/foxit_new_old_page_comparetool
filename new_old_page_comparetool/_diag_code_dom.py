"""
诊断脚本：找出 B 站页面代码块的实际 DOM 容器标签和 class。
运行：python _diag_code_dom.py
"""
from playwright.sync_api import sync_playwright

URL = "https://developers.foxit.com/products/mac/"

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
    page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
    page.wait_for_timeout(5_000)

    result = page.evaluate("""() => {
        // 搜索含有 "FSPDFDoc" 文字的节点，找其祖先容器
        const all = [...document.querySelectorAll('*')];
        const candidates = all.filter(el =>
            el.childNodes.length > 0 &&
            el.textContent.includes('FSPDFDoc') &&
            !['SCRIPT','STYLE','HTML','HEAD','BODY'].includes(el.tagName)
        );

        // 找最小的包含节点（叶子方向）
        const smallest = candidates.filter(el =>
            !candidates.some(other => other !== el && el.contains(other))
        );

        return smallest.slice(0, 5).map(el => {
            // 上溯5层，看祖先结构
            const ancestors = [];
            let cur = el;
            for (let i = 0; i < 8 && cur; i++) {
                ancestors.push({
                    tag: cur.tagName,
                    id: cur.id || '',
                    cls: cur.className || '',
                    childCount: cur.childElementCount
                });
                cur = cur.parentElement;
            }
            return {
                tag: el.tagName,
                id: el.id || '',
                cls: (el.className || '').slice(0, 120),
                textSnippet: el.textContent.slice(0, 80).replace(/\s+/g, ' '),
                ancestors
            };
        });
    }""")

    print("=== FSPDFDoc 所在容器 ===")
    for i, item in enumerate(result):
        print(f"\n[{i}] <{item['tag']}> id={item['id']!r} class={item['cls']!r}")
        print(f"     text: {item['textSnippet']!r}")
        print("     祖先链:")
        for a in item['ancestors']:
            print(f"       <{a['tag']}> id={a['id']!r} class={str(a['cls'])[:80]!r} children={a['childCount']}")

    # 额外：列出页面内所有 pre / code 元素数量
    counts = page.evaluate("""() => ({
        pre: document.querySelectorAll('pre').length,
        code: document.querySelectorAll('code').length,
        mainPre: document.querySelectorAll('main pre').length,
        mainCode: document.querySelectorAll('main code').length,
    })""")
    print(f"\n=== 页面内标签数量 ===")
    for k, v in counts.items():
        print(f"  {k}: {v}")

    browser.close()
