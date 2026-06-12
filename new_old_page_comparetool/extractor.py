"""
extractor.py — 用 Playwright 从页面 <main> 提取可比对内容

提取内容：文本、链接、视频（iframe/video）、图片信息、<main> 截图
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field  # noqa: F401 (field used in PageData)
from typing import Optional
from urllib.parse import urlparse, urljoin

from playwright.sync_api import Page, Error as PlaywrightError


# ── Cookie 弹窗拒绝选择器（按优先级排列） ──────────────────
_COOKIE_REJECT_SELECTORS = [
    # OneTrust（Foxit 使用，多版本）
    "#onetrust-reject-all-handler",
    "button#onetrust-reject-all-handler",
    ".ot-sdk-container button.onetrust-close-btn-handler",
    # Cookiebot
    "#CybotCookiebotDialogBodyButtonDecline",
    # 通用 ID/class 模式
    "button[id*='reject-all']",
    "button[id*='decline-all']",
    "button[id*='reject']",
    "button[class*='reject-all']",
    "button[class*='decline-all']",
    # 通用关闭按钮
    "button.cookie-close",
]

# 通过文本内容匹配的拒绝按钮关键词（按精确度由高到低排列，不区分大小写）
_COOKIE_REJECT_TEXTS = [
    "Reject all cookies",   # foxit.com OneTrust 实际按钮文字
    "Reject All Cookies",
    "Reject All", "Decline All", "Reject Cookies",
    "Decline", "Reject", "No Thanks",
    "拒绝所有 Cookie", "拒绝所有", "拒绝全部", "拒绝",
]


def _dismiss_cookie_banner(page: Page, timeout: int = 5_000) -> None:
    """检测并点击 Cookie 弹窗的拒绝/关闭按钮，找不到则静默跳过。"""
    # 等弹窗渲染（OneTrust 在 DOMContentLoaded 后 1~2 秒才出现）
    page.wait_for_timeout(2_000)

    # 1. 通过 CSS 选择器精确匹配
    for selector in _COOKIE_REJECT_SELECTORS:
        try:
            loc = page.locator(selector).first
            if loc.is_visible(timeout=600):
                loc.click(timeout=timeout)
                page.wait_for_timeout(1_000)
                return
        except Exception:
            continue

    # 2. 通过按钮文本精确/模糊匹配
    for text in _COOKIE_REJECT_TEXTS:
        try:
            loc = page.get_by_role("button", name=re.compile(
                re.escape(text), re.IGNORECASE)).first
            if loc.is_visible(timeout=600):
                loc.click(timeout=timeout)
                page.wait_for_timeout(1_000)
                return
        except Exception:
            continue


def _prepare_for_screenshot(page: Page) -> None:
    """
    截图前清理：
      1. 按 Escape 关闭所有弹窗/modal（视频弹窗等）
      2. 再次拒绝 Cookie 弹窗（部分站点在用户交互后重新弹出）
      3. Cookie 消失后重新完整滚动一遍（确保被弹窗遮挡的懒加载图片触发请求）
      4. 等待所有图片真正加载完成（naturalHeight > 0）
      5. 网络空闲短暂等待
      6. 滚回顶部，等待布局稳定
    """
    # 1. 关闭 modal
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(800)
    except Exception:
        pass

    # 2. 再次拒绝 Cookie（_dismiss_cookie_banner 内含 2s 等待）
    _dismiss_cookie_banner(page)

    # 3. Cookie 关闭后重新滚动，触发被遮挡区域的懒加载（步长 300px，间隔 500ms）
    _do_full_scroll(page, step=300, pause_ms=500)

    # 4. 额外等待，给慢速 CDN / Intersection Observer 回调留时间
    page.wait_for_timeout(2_000)

    # 5. 等待所有图片 complete（加载完成或已失败/SVG 均算完成）
    _wait_for_images(page, timeout_ms=45_000)

    # 6. 网络空闲（适当延长超时）
    try:
        page.wait_for_load_state("networkidle", timeout=12_000)
    except Exception:
        pass

    # 7. 再做一次完整滚动，把网络空闲后懒加载进来的新图片也等完
    _do_full_scroll(page, step=300, pause_ms=400)
    _wait_for_images(page, timeout_ms=20_000)

    # 8. 滚回顶部，等待布局稳定
    try:
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(2_000)
    except Exception:
        pass


_IMG_LOADED_JS = (
    "() => {"
    "  const imgs = [...document.querySelectorAll('img')];"
    "  return imgs.every(img => {"
    "    const src = img.getAttribute('src') || '';"
    "    if (!src || src.startsWith('data:')) return true;"  # 无 src / 内联 base64 跳过
    # complete=true 表示"已结束"（成功加载或失败/404/SVG 均算完成），
    # 不用 naturalHeight>0，避免因 SVG 或 404 图片永久阻塞等待
    "    return img.complete;"
    "  });"
    "}"
)


def _do_full_scroll(page: Page, step: int = 300, pause_ms: int = 500) -> None:
    """从当前位置向下逐步滚动到底部，触发所有懒加载内容。
    默认步长 300px（< 视口高度 900px），确保每张懒加载图片都进入过视口。
    """
    try:
        total_h: int = page.evaluate("() => document.body.scrollHeight") or 0
        pos = 0
        while pos < total_h:
            page.evaluate(f"window.scrollTo(0, {pos})")
            page.wait_for_timeout(pause_ms)
            pos += step
            total_h = page.evaluate("() => document.body.scrollHeight") or total_h
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(800)
    except Exception:
        pass


def _wait_for_images(page: Page, timeout_ms: int = 30_000) -> None:
    """等待页面所有 <img>（有 src 且非 base64）加载完成（naturalHeight > 0）。"""
    try:
        page.wait_for_function(_IMG_LOADED_JS, timeout=timeout_ms)
    except Exception:
        pass  # 超时也继续，不阻断流程


def _scroll_to_trigger_lazy_load(page: Page) -> None:
    """
    分步向下滚动整页以触发懒加载：
      - 步长 400px（比视口小，确保懒加载触发区域不被跳过）
      - 每步等待 400ms（给慢速 CDN 图片请求时间）
      - 用 naturalHeight > 0 验证图片真正加载完成
      - 最后滚回顶部稳定布局
    """
    _do_full_scroll(page, step=400, pause_ms=400)
    _wait_for_images(page, timeout_ms=30_000)

    # 滚回顶部
    try:
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(800)
    except Exception:
        pass


def _expand_accordions(page: Page, main_selector: str, click_wait_ms: int = 350) -> None:
    """
    展开主内容区内所有折叠面板（accordion / FAQ / details），
    确保隐藏文本能被 innerText 提取到。

    策略（按侵入性由低到高）：
      1. <details> 元素 — 直接设置 open 属性
      2. aria-expanded="false" 的触发器 — 逐一点击
      3. Bootstrap .collapse:not(.show) — 直接操作 class + style 强制显示
      4. CSS max-height / height 为 0 的隐藏面板 — 直接改样式
      5. 常见 accordion 触发器 class / data 属性 — 点击展开
    """
    # ── 第一轮：纯 JS 直接操作 DOM，无点击副作用 ──────────────
    try:
        page.evaluate(
            """(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return;

            // 1. <details> 直接 open
            mainEl.querySelectorAll('details:not([open])').forEach(d => {
                d.setAttribute('open', '');
            });

            // 3. Bootstrap collapse panel — 加 .show，移除 display:none
            mainEl.querySelectorAll(
                '.collapse:not(.show), .accordion-collapse:not(.show)'
            ).forEach(el => {
                el.classList.add('show');
                el.style.setProperty('display', 'block', 'important');
                el.style.setProperty('height', 'auto', 'important');
                el.style.setProperty('overflow', 'visible', 'important');
            });

            // 4. CSS max-height:0 / height:0 隐藏面板（CSS-only accordion 常见手法）
            mainEl.querySelectorAll('*').forEach(el => {
                const cs = window.getComputedStyle(el);
                const tag = el.tagName.toLowerCase();
                if (['script','style','meta','link','img','svg'].includes(tag)) return;
                const mh = parseFloat(cs.maxHeight);
                const h  = parseFloat(cs.height);
                const ov = cs.overflow;
                if (!isNaN(mh) && mh === 0 && (ov === 'hidden' || ov === 'clip')) {
                    el.style.setProperty('max-height', 'none', 'important');
                    el.style.setProperty('overflow', 'visible', 'important');
                }
                if (!isNaN(h) && h === 0 && (ov === 'hidden' || ov === 'clip')) {
                    el.style.setProperty('height', 'auto', 'important');
                    el.style.setProperty('overflow', 'visible', 'important');
                }
            });

            // sync aria-expanded 属性（让后续点击策略的去重逻辑正确工作）
            mainEl.querySelectorAll('[aria-expanded="false"]').forEach(el => {
                const ctrlId = el.getAttribute('aria-controls');
                if (ctrlId) {
                    const panel = document.getElementById(ctrlId);
                    if (panel && window.getComputedStyle(panel).display !== 'none') {
                        el.setAttribute('aria-expanded', 'true');
                    }
                }
            });
            }""",
            main_selector,
        )
        # 等待 CSS transition 完成
        page.wait_for_timeout(400)
    except Exception:
        pass

    # ── 第二轮：点击仍处于折叠状态的触发器 ──────────────────
    # 2. aria-expanded="false"
    try:
        triggers = page.locator(
            f"{main_selector} [aria-expanded='false']"
        ).all()
        for el in triggers:
            try:
                if not el.is_visible(timeout=300):
                    continue
                el.scroll_into_view_if_needed()
                el.click(timeout=1_500)
                page.wait_for_timeout(click_wait_ms)
            except Exception:
                continue
    except Exception:
        pass

    # 5. 常见 accordion 触发器 class / data 属性
    _TRIGGER_SELECTORS = [
        ".accordion-button.collapsed",
        ".accordion-toggle:not(.active)",
        ".faq-toggle",
        ".faq-question",
        ".collapse-toggle",
        "[data-toggle='collapse']",
        "[data-bs-toggle='collapse']",
        "[data-accordion-trigger]",
    ]
    for sel in _TRIGGER_SELECTORS:
        try:
            elements = page.locator(f"{main_selector} {sel}").all()
            for el in elements:
                try:
                    if not el.is_visible(timeout=300):
                        continue
                    aria_exp = el.get_attribute("aria-expanded")
                    if aria_exp and aria_exp.lower() == "true":
                        continue
                    el.scroll_into_view_if_needed()
                    el.click(timeout=1_500)
                    page.wait_for_timeout(click_wait_ms)
                except Exception:
                    continue
        except Exception:
            continue

    # ── 第二·五轮：Tab 组件 — 逐个点击 role="tab" 使所有面板依次激活 ──
    # 适用于左右/上下 tab 切换组件（aria-selected / role=tab）
    try:
        tab_triggers = page.locator(
            f"{main_selector} [role='tab']"
        ).all()
        for el in tab_triggers:
            try:
                if not el.is_visible(timeout=300):
                    continue
                # 跳过已激活的 tab
                selected = (el.get_attribute("aria-selected") or "").lower()
                if selected == "true":
                    continue
                el.scroll_into_view_if_needed()
                el.click(timeout=1_500)
                page.wait_for_timeout(click_wait_ms)
            except Exception:
                continue
    except Exception:
        pass

    # ── 第三轮：兜底 — 对任何仍然隐藏的非空文本容器直接强制显示 ──
    try:
        page.evaluate(
            """(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return;
            const skipTags = new Set(['script','style','meta','link',
                                       'img','svg','iframe','video','audio',
                                       'nav','header','footer']);
            mainEl.querySelectorAll('*').forEach(el => {
                if (skipTags.has(el.tagName.toLowerCase())) return;
                const cs = window.getComputedStyle(el);
                // 仅处理 display:none 且包含文字内容的节点
                if (cs.display === 'none') {
                    const txt = el.textContent.trim();
                    if (txt.length > 10) {
                        el.style.setProperty('display', 'block', 'important');
                    }
                }
                if (cs.visibility === 'hidden') {
                    const txt = el.textContent.trim();
                    if (txt.length > 10) {
                        el.style.setProperty('visibility', 'visible', 'important');
                    }
                }
            });
            }""",
            main_selector,
        )
        page.wait_for_timeout(300)
    except Exception:
        pass


# ── 数据结构 ────────────────────────────────────────────────

@dataclass
class LinkInfo:
    href: str          # 完整 URL（已补全 scheme + domain）
    text: str          # 链接文字
    is_internal: bool  # 是否为站内链（同域名）
    domain: str        # 链接所属域名
    path: str          # URL 路径部分
    section_hint: str = ""  # 该链接前最近的页面标题（定位用）


@dataclass
class VideoInfo:
    src: str                       # iframe/video src
    video_type: str                # 'iframe' | 'video' | 'video_source'
    video_id: Optional[str] = None # YouTube / Vimeo 视频 ID（可提取时）


@dataclass
class ImageInfo:
    src: str   # 图片地址
    alt: str   # alt 文字


@dataclass
class PageData:
    url: str
    base_domain: str
    text: str
    links: list[LinkInfo]
    videos: list[VideoInfo]
    images: list[ImageInfo]
    screenshot: Optional[bytes]
    bold_texts: list[str] = field(default_factory=list)
    highlight_texts: list[str] = field(default_factory=list)
    error: Optional[str] = None  # 非 None 时表示页面加载/提取失败


# ── 内部工具函数 ────────────────────────────────────────────

def _extract_video_id(src: str) -> Optional[str]:
    """从 YouTube / Vimeo 嵌入地址中提取视频 ID"""
    lower = src.lower()
    if "youtube.com/embed/" in lower:
        raw = src.split("/embed/")[-1]
        return raw.split("?")[0].split("/")[0].strip()
    if "youtu.be/" in lower:
        raw = src.split("youtu.be/")[-1]
        return raw.split("?")[0].strip()
    if "vimeo.com/" in lower:
        raw = src.split("vimeo.com/")[-1]
        return raw.split("?")[0].split("#")[0].rstrip("/").split("/")[-1]
    return None


def _normalize_text(text: str) -> str:
    """合并连续空白、去除首尾空格"""
    return re.sub(r"[ \t]+", " ", text).strip()


# 视频触发按钮的文本关键词（不区分大小写）
_VIDEO_BTN_PATTERNS = re.compile(
    r"watch\s*video|play\s*video|watch\s*now|play\s*now|watch\s*demo|"
    r"view\s*video|see\s*video|watch\s*it|play\b",
    re.IGNORECASE,
)


def _find_click_triggered_videos(
    page: Page,
    main,
    wait_ms: int = 2_500,
) -> list["VideoInfo"]:
    """
    点击 <main> 内带视频关键词的按钮，等待 YouTube/Vimeo iframe 出现，
    提取视频 ID 后按 Escape 关闭 modal，返回新发现的视频列表。
    """
    found: list[VideoInfo] = []
    seen_srcs: set[str] = set()

    # 收集候选按钮（按钮文字匹配视频关键词）
    try:
        candidate_btns = [
            el for el in main.locator("button").all()
            if _VIDEO_BTN_PATTERNS.search(el.inner_text())
        ]
    except Exception:
        return found

    for btn in candidate_btns:
        try:
            if not btn.is_visible(timeout=400):
                continue

            # 点击前记录已有 iframe srcs
            before: set[str] = set(page.evaluate(
                "() => [...document.querySelectorAll('iframe')].map(f => f.src.trim())"
            ) or [])

            btn.scroll_into_view_if_needed()
            btn.click(timeout=3_000)
            page.wait_for_timeout(wait_ms)

            # 收集点击后新出现的 iframe
            after: set[str] = set(page.evaluate(
                "() => [...document.querySelectorAll('iframe')].map(f => f.src.trim())"
            ) or [])

            for src in after - before:
                if not src or src in seen_srcs:
                    continue
                lower = src.lower()
                if "youtube" in lower or "vimeo" in lower or "wistia" in lower:
                    seen_srcs.add(src)
                    vid_id = _extract_video_id(src)
                    found.append(VideoInfo(
                        src=src,
                        video_type="iframe_modal",
                        video_id=vid_id,
                    ))

            # 关闭 modal
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            except Exception:
                pass

        except Exception:
            continue

    return found


def _resolve_href(href: str, base_domain: str, page_url: str) -> Optional[str]:
    """将相对路径解析为完整 URL；跳过锚点、javascript、mailto、tel"""
    href = href.strip()
    if not href:
        return None
    if href.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return f"https://{base_domain}{href}"
    if href.startswith("http"):
        return href
    # 相对路径
    return urljoin(page_url, href)


# ── 主提取函数 ───────────────────────────────────────────────

def extract_page_data(
    page: Page,
    url: str,
    base_domain: str,
    wait_after_load: int = 3000,
    page_timeout: int = 60_000,
) -> PageData:
    """
    导航到 url，从 <main> 提取全部可比对内容。
    若无 <main> 则返回 error。
    """
    # 1. 页面加载
    # 使用 "domcontentloaded"：DOM 解析完即继续，不等待图片/字体/广告等外部资源。
    # 后续的 _scroll_to_trigger_lazy_load 会自行等待所有 <img> complete，
    # 因此不依赖 "load" 事件，避免重型生产页面因慢资源导致超时。
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=page_timeout)
    except PlaywrightError as exc:
        return PageData(
            url=url, base_domain=base_domain,
            text="", links=[], videos=[], images=[],
            screenshot=None, error=f"页面加载失败: {exc}",
        )
    # 加载完成后再等一段时间让 JS 框架完成初次渲染
    page.wait_for_timeout(wait_after_load)

    # 1b. 处理 Cookie 弹窗（先拒绝，避免遮挡内容和截图）
    _dismiss_cookie_banner(page)

    # 1c. 滚动全页触发懒加载，等待图片就绪，再滚回顶部
    _scroll_to_trigger_lazy_load(page)

    # 2. 定位主内容区（语义标签优先，逐级降级，最终兜底至 body）
    _MAIN_SELECTORS = [
        "main",
        "[role='main']",
        "div[role='main']",
        "div.main",
        "div#main",
        "article",
        "div#content",
        "div.content",
        "div#page-content",
        "div.page-content",
        "div#primary",
        "div.primary",
        "div.site-content",
        "div.entry-content",
        "div#page",
        "div.page",
        "div#wrapper",
        "div.wrapper",
        "body",          # 最终兜底：页面无语义容器时直接用 body
    ]
    try:
        main = None
        matched_selector = None
        for sel in _MAIN_SELECTORS:
            loc = page.locator(sel)
            if loc.count() > 0:
                main = loc.first
                matched_selector = sel
                break
        if main is None:
            # 理论上不会走到这里（body 始终存在）
            return PageData(
                url=url, base_domain=base_domain,
                text="", links=[], videos=[], images=[],
                screenshot=None, error="定位主内容区失败：页面结构异常",
            )
    except Exception as exc:
        return PageData(
            url=url, base_domain=base_domain,
            text="", links=[], videos=[], images=[],
            screenshot=None, error=f"定位主内容区失败: {exc}",
        )

    # 2b. 展开 accordion / FAQ 折叠面板，确保隐藏文本能被提取
    _expand_accordions(page, matched_selector)

    # 3. 文本提取（两步合并）
    #
    # 步骤 A：DOM 树遍历（textContent），获取当前已挂载的所有文本，
    #         完全忽略 CSS 可见性。
    # 步骤 B：逐个点击有 aria 标记的交互式触发器，每次点击后立刻提取刚挂载的面板文本。
    #         覆盖以下两类"懒挂载"组件：
    #           - accordion / FAQ : aria-expanded="false"
    #           - tabs (Radix UI等): aria-selected="false" 或 data-state="inactive"
    # 步骤 C：点击无 aria 标记的自定义 Tab 按钮（仅用 CSS 类切换状态），
    #         捕获按钮自身文字（Tab 描述可能在 button 内部）+ 点击后 DOM 增量文本。
    # 三步结果合并后再做 normalize，确保 tab 面板、FAQ accordion 全覆盖。

    # ── A. 当前 DOM 文本 ────────────────────────────────────────
    _DOM_WALK_JS = """(sel) => {
        const mainEl = document.querySelector(sel);
        if (!mainEl) return '';
        const skipTags = new Set([
            'script','style','noscript','head','meta','link',
            'img','svg','canvas','iframe','video','audio',
            'input','select','textarea','button','template'
        ]);
        const structTags = new Set(['header','nav','footer','aside']);
        const parts = [];
        function walk(node) {
            if (node.nodeType === 3) {
                const t = node.textContent.trim();
                if (t) parts.push(t);
                return;
            }
            if (node.nodeType !== 1) return;
            const tag = node.tagName.toLowerCase();
            if (skipTags.has(tag)) return;
            if (structTags.has(tag) && node.parentElement === mainEl) return;
            // <pre> 整体作为原子单元：语法高亮会把每个 token 包在独立 <span> 里，
            // 若继续递归则一行代码变成多行 token，改为直接取 textContent 按真实换行切割。
            if (tag === 'pre') {
                node.textContent.split('\\n')
                    .map(l => l.trim()).filter(l => l)
                    .forEach(l => parts.push(l));
                return;
            }
            for (const child of node.childNodes) walk(child);
        }
        walk(mainEl);
        return parts.join('\\n');
    }"""

    raw_parts: list[str] = []
    try:
        raw_parts.append(page.evaluate(_DOM_WALK_JS, matched_selector) or "")
    except Exception:
        pass

    # ── B. 逐个点击懒挂载面板，收集每次激活后的文本 ────────────
    # 从面板元素中提取文本，跳过内部的触发器按钮（避免"问题标题+答案"拼接）
    _PANEL_TEXT_JS = """([sel, ctrlId]) => {
        const mainEl = document.querySelector(sel);
        if (!mainEl) return '';

        // 使用 DOM 树遍历提取文本，跳过 button/script/style（避免把触发器文本拼入答案）
        const skipTags = new Set(['button','script','style','noscript','img','svg',
                                   'canvas','iframe','video','audio','input','select',
                                   'textarea','template']);
        function walkText(root) {
            const parts = [];
            function walk(node) {
                if (node.nodeType === 3) {
                    const t = node.textContent.trim();
                    if (t) parts.push(t);
                    return;
                }
                if (node.nodeType !== 1) return;
                const tag = node.tagName.toLowerCase();
                if (skipTags.has(tag)) return;
                if (tag === 'pre') {
                    node.textContent.split('\\n')
                        .map(l => l.trim()).filter(l => l)
                        .forEach(l => parts.push(l));
                    return;
                }
                for (const child of node.childNodes) walk(child);
            }
            walk(root);
            return parts.join('\\n');
        }

        // 优先用 aria-controls 精确定位面板
        if (ctrlId) {
            const el = document.getElementById(ctrlId);
            if (el) return walkText(el);
        }
        // 兜底：找当前激活的面板（data-state=open/active，非触发器）
        const panel = mainEl.querySelector(
            '[data-state=open]:not(button):not([role=tab]):not([aria-expanded]),' +
            '[data-state=active]:not(button):not([role=tab]),' +
            '[role=tabpanel]:not([hidden]):not([aria-hidden=true])'
        );
        return panel ? walkText(panel) : '';
    }"""

    # 收集所有需要点击的触发器（去重，保留第一次出现的 DOM 节点）
    # 选择器覆盖：
    #   accordion/FAQ  → [aria-expanded='false']
    #   Radix tabs     → [aria-selected='false']
    #   Radix/其他     → [data-state='inactive'], [data-state='closed']:not([data-state='open'])
    _INTERACTIVE_SEL = ", ".join([
        f"{matched_selector} [aria-expanded='false']",
        f"{matched_selector} [aria-selected='false']",
        f"{matched_selector} [data-state='inactive']",
        f"{matched_selector} [data-state='closed']:not([data-radix-accordion-item])",
    ])
    try:
        seen_triggers: set[str] = set()
        all_triggers = page.locator(_INTERACTIVE_SEL).all()
        for trigger in all_triggers:
            try:
                if not trigger.is_visible(timeout=300):
                    continue
                # 用元素的文本作去重 key，避免同一触发器被多个选择器重复点击
                trigger_key = (trigger.inner_text(timeout=300) or "").strip()[:80]
                if trigger_key in seen_triggers:
                    continue
                seen_triggers.add(trigger_key)

                ctrl_id = trigger.get_attribute("aria-controls") or ""
                trigger.scroll_into_view_if_needed()
                trigger.click(timeout=1_500)
                page.wait_for_timeout(500)          # 等待内容挂载
                panel_raw = page.evaluate(_PANEL_TEXT_JS, [matched_selector, ctrl_id]) or ""
                if panel_raw.strip():
                    raw_parts.append(panel_raw)
            except Exception:
                continue
    except Exception:
        pass

    # ── C. 点击无 aria 标记的自定义 Tab 按钮（懒挂载面板，无 aria-expanded/aria-selected）
    # 针对仅用 CSS 类切换状态的 Tab 导航（如部分页面的左侧/顶部 Tab 面板）：
    #   1. 点击每个有文本内容的非提交按钮
    #   2. 捕获按钮自身的 innerText（描述可能在按钮内部）
    #   3. 捕获点击后 DOM 新增的文本（右侧面板懒挂载内容）
    # 只收集相对于已见内容的"增量"，避免大量重复
    try:
        # 已见文本行集合（用于去重）
        seen_lines: set[str] = set()
        for part in raw_parts:
            for ln in part.split("\n"):
                ln = ln.strip()
                if ln:
                    seen_lines.add(ln)

        c_btns = page.locator(
            f"{matched_selector} button[type='button']"
            ":not([aria-expanded]):not([aria-selected]):not([data-state])"
        ).all()

        c_seen_keys: set[str] = set()   # 按 innerText 去重，同文字按钮只点一次
        for btn in c_btns:
            try:
                if not btn.is_visible(timeout=300):
                    continue
                btn_inner = (btn.inner_text() or "").strip()
                # 跳过纯图标按钮（文字过短）或已处理的重复按钮
                if len(btn_inner) < 4:
                    continue
                btn_key = btn_inner[:100]
                if btn_key in c_seen_keys:
                    continue
                c_seen_keys.add(btn_key)

                btn.scroll_into_view_if_needed()
                btn.click(timeout=1_500)
                page.wait_for_timeout(600)

                # ① 按钮自身文字（可能包含 Tab 描述）：每行单独作为文本条目
                btn_lines = [ln.strip() for ln in btn_inner.split("\n") if ln.strip()]
                new_btn_lines = [ln for ln in btn_lines if ln not in seen_lines]
                if new_btn_lines:
                    chunk = "\n".join(new_btn_lines)
                    raw_parts.append(chunk)
                    seen_lines.update(new_btn_lines)

                # ② 点击后 DOM 全量文本，收集增量行（面板懒挂载内容）
                dom_after = page.evaluate(_DOM_WALK_JS, matched_selector) or ""
                new_dom_lines = [
                    ln.strip() for ln in dom_after.split("\n")
                    if ln.strip() and ln.strip() not in seen_lines
                ]
                if new_dom_lines:
                    chunk = "\n".join(new_dom_lines)
                    raw_parts.append(chunk)
                    seen_lines.update(new_dom_lines)

            except Exception:
                continue
    except Exception:
        pass

    try:
        text = _normalize_text("\n".join(raw_parts))
    except Exception:
        text = ""

    # 4. 链接（排除容器直属结构区域内的链接）
    links: list[LinkInfo] = []
    try:
        for el in main.locator("a[href]").all():
            try:
                if el.evaluate(
                    """(el, sel) => {
                    const cont = document.querySelector(sel);
                    if (!cont) return false;
                    const zone = el.closest('header, footer, nav, aside');
                    return !!(zone && zone.parentElement === cont);
                    }""",
                    matched_selector,
                ):
                    continue
            except Exception:
                pass
            try:
                raw_href = el.get_attribute("href") or ""
            except Exception:
                continue
            resolved = _resolve_href(raw_href, base_domain, url)
            if not resolved:
                continue
            parsed = urlparse(resolved)
            is_internal = (
                parsed.netloc == base_domain
                or parsed.netloc == ""
                or parsed.netloc.endswith("." + base_domain)
            )
            try:
                link_text = el.inner_text().strip()
            except Exception:
                link_text = ""
            try:
                section_hint: str = el.evaluate(
                    """el => {
                        const hs = Array.from(document.querySelectorAll(
                            'h1,h2,h3,h4,h5,h6'));
                        let hint = '';
                        for (const h of hs) {
                            // DOCUMENT_POSITION_PRECEDING = 2
                            if (el.compareDocumentPosition(h) & 2) {
                                hint = h.textContent.trim().replace(/\\s+/g, ' ');
                            }
                        }
                        return hint.slice(0, 80);
                    }"""
                ) or ""
            except Exception:
                section_hint = ""
            links.append(LinkInfo(
                href=resolved,
                text=link_text,
                is_internal=is_internal,
                domain=parsed.netloc,
                path=parsed.path or "/",
                section_hint=section_hint,
            ))
    except Exception:
        pass

    # 5. 视频（JS 全量扫描，排除 main > header；覆盖懒加载/Wistia/自定义播放器等场景）
    videos: list[VideoInfo] = []
    try:
        js_videos: list[dict] = page.evaluate(
            r"""(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return [];
            const results = [];
            const seen = new Set();

            function extractYTId(src) {
                if (!src) return null;
                const m = src.match(/(?:youtube(?:-nocookie)?\.com\/(?:embed\/|v\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/);
                return m ? m[1] : null;
            }
            function extractVimeoId(src) {
                if (!src) return null;
                const m = src.match(/vimeo\.com\/(?:video\/)?(\d+)/);
                return m ? m[1] : null;
            }
            function add(type, src, video_id) {
                src = (src || '').trim();
                if (!src || seen.has(src)) return;
                seen.add(src);
                results.push({ type, src, video_id: video_id || null });
            }
            function _skipZone(el) {
                const z = el.closest('header, footer, nav, aside');
                return !!(z && z.parentElement === mainEl);
            }

            // ── <iframe> ──────────────────────────────────────────────
            mainEl.querySelectorAll('iframe').forEach(el => {
                if (_skipZone(el)) return;
                const src = el.src
                    || el.getAttribute('data-src')
                    || el.getAttribute('data-lazy-src')
                    || el.getAttribute('data-original')
                    || '';
                const vid = extractYTId(src) || extractVimeoId(src);
                add('iframe', src, vid);
            });

            // ── <video> + <source> ────────────────────────────────────
            mainEl.querySelectorAll('video').forEach(el => {
                if (_skipZone(el)) return;
                const src = el.src || el.currentSrc
                    || el.getAttribute('data-src')
                    || el.getAttribute('data-lazy-src') || '';
                add('video', src, null);
                el.querySelectorAll('source').forEach(s => {
                    const ss = s.src || s.getAttribute('src') || '';
                    add('video_source', ss, null);
                });
            });

            // ── Wistia async embed ────────────────────────────────────
            // 形如 <div class="wistia_embed wistia_async_abc123ef ...">
            mainEl.querySelectorAll('[class*="wistia_async_"]').forEach(el => {
                if (_skipZone(el)) return;
                const wClass = [...el.classList].find(c => c.startsWith('wistia_async_'));
                if (wClass) {
                    const id = wClass.replace('wistia_async_', '').split(' ')[0];
                    add('wistia', 'https://fast.wistia.net/embed/iframe/' + id, id);
                }
            });

            // ── data-* 属性携带视频 ID / URL ──────────────────────────
            const dataAttrMap = [
                ['data-video-id',   v => v],
                ['data-wistia-id',  v => 'https://fast.wistia.net/embed/iframe/' + v],
                ['data-vimeo-id',   v => 'https://player.vimeo.com/video/' + v],
                ['data-youtube-id', v => 'https://www.youtube.com/embed/' + v],
                ['data-embed-id',   v => v],
                ['data-video-url',  v => v],
                ['data-src',        v => v],
            ];
            dataAttrMap.forEach(([attr, toSrc]) => {
                mainEl.querySelectorAll('[' + attr + ']').forEach(el => {
                    if (_skipZone(el)) return;
                    // 跳过已被 iframe/video 处理过的元素
                    if (el.tagName === 'IFRAME' || el.tagName === 'VIDEO'
                            || el.tagName === 'SOURCE') return;
                    const val = el.getAttribute(attr) || '';
                    if (!val) return;
                    const src = toSrc(val);
                    const vid = extractYTId(src) || extractVimeoId(src) || null;
                    add('data-attr', src, vid);
                });
            });

            // ── 包含视频 URL 的任意 data-* 属性 ─────────────────────
            const videoUrlPatterns = [
                /youtube(?:-nocookie)?\.com\/embed\//,
                /youtu\.be\//,
                /vimeo\.com\/(?:video\/)?\d+/,
                /fast\.wistia\.net\/embed/,
                /player\.vimeo\.com/,
                /brightcove\.net/,
                /vidyard\.com\/watch/,
            ];
            mainEl.querySelectorAll('*').forEach(el => {
                if (_skipZone(el)) return;
                if (['IFRAME','VIDEO','SOURCE','SCRIPT','STYLE'].includes(el.tagName)) return;
                [...el.attributes].forEach(attr => {
                    if (!attr.name.startsWith('data-')) return;
                    const val = attr.value || '';
                    if (videoUrlPatterns.some(p => p.test(val))) {
                        const vid = extractYTId(val) || extractVimeoId(val) || null;
                        add('data-attr', val, vid);
                    }
                });
            });

            return results;
            }""",
            matched_selector,
        ) or []

        for item in js_videos:
            src = (item.get("src") or "").strip()
            if not src:
                continue
            video_id = item.get("video_id") or _extract_video_id(src) or None
            videos.append(VideoInfo(
                src=src,
                video_type=item.get("type", "unknown"),
                video_id=video_id,
            ))
    except Exception:
        pass

    # 6. 图片（收集 alt 文字用于辅助比对；排除容器直属结构区域内的图片）
    images: list[ImageInfo] = []
    try:
        for el in main.locator("img").all():
            try:
                if el.evaluate(
                    """(el, sel) => {
                    const cont = document.querySelector(sel);
                    if (!cont) return false;
                    const zone = el.closest('header, footer, nav, aside');
                    return !!(zone && zone.parentElement === cont);
                    }""",
                    matched_selector,
                ):
                    continue
            except Exception:
                pass
            try:
                src = (
                    el.get_attribute("src")
                    or el.get_attribute("data-src")
                    or el.get_attribute("data-lazy-src")
                    or ""
                ).strip()
                alt = (el.get_attribute("alt") or "").strip()
                images.append(ImageInfo(src=src, alt=alt))
            except Exception:
                continue
    except Exception:
        pass

    # 7. <main> 截图（截图前清理弹窗、等待图片就绪、再隐藏 main > header）
    screenshot: Optional[bytes] = None
    try:
        # 清理：关闭弹窗、拒绝Cookie、等待图片、滚回顶部
        _prepare_for_screenshot(page)

        page.evaluate(
            """(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return;
            mainEl.querySelectorAll(
                ':scope > header, :scope > nav, :scope > footer, :scope > aside'
            ).forEach(el => el.style.visibility = 'hidden');
            }""",
            matched_selector,
        )
        screenshot = main.screenshot()
    except Exception:
        pass
    finally:
        try:
            page.evaluate(
                """(sel) => {
                const mainEl = document.querySelector(sel);
                if (!mainEl) return;
                mainEl.querySelectorAll(
                    ':scope > header, :scope > nav, :scope > footer, :scope > aside'
                ).forEach(el => el.style.visibility = '');
                }""",
                matched_selector,
            )
        except Exception:
            pass

    # 8. 加粗 / 高亮文本
    #    优先用语义标签（<strong>/<b>/<mark>），再用 JS 计算样式补充 CSS 类型
    bold_texts: list[str] = []
    highlight_texts: list[str] = []
    try:
        # 语义加粗：<strong> / <b>（排除容器直属结构区域）
        for el in main.locator("strong, b").all():
            try:
                if el.evaluate(
                    """(el, sel) => {
                    const cont = document.querySelector(sel);
                    if (!cont) return false;
                    const zone = el.closest('header, footer, nav, aside');
                    return !!(zone && zone.parentElement === cont);
                    }""",
                    matched_selector,
                ):
                    continue
            except Exception:
                pass
            try:
                t = el.inner_text().strip()
                if t and len(t) <= 300:
                    bold_texts.append(t)
            except Exception:
                continue

        # CSS 加粗：计算样式 font-weight >= 600 且与父元素不同
        # h1~h6 不再从 skip 集合中排除，由计算样式决定是否粗体：
        #   - 有显式高字重（font-800、font-bold 等）的标题 → 纳入
        #   - font-normal 等覆盖为低字重的标题 → 不纳入
        # 使用 fw !== pFW（而非 fw > pFW），确保元素有显式字重设置而非纯继承
        css_bold: list[str] = page.evaluate(
            """(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return [];
            function _skipZone(el) {
                const z = el.closest('header, footer, nav, aside');
                return !!(z && z.parentElement === mainEl);
            }
            const skip = new Set(['strong','b','th','a',
                                   'script','style','nav']);
            // button 特殊处理：普通按钮跳过，手风琴/Tab 触发器（有 aria-expanded/aria-selected）保留检测
            const texts = [];
            mainEl.querySelectorAll('*').forEach(el => {
                if (_skipZone(el)) return;
                const tag = el.tagName.toLowerCase();
                if (skip.has(tag)) return;
                const cs  = window.getComputedStyle(el);
                const fw  = parseInt(cs.fontWeight) || 400;
                const pEl = el.parentElement;
                const pFW = pEl ? (parseInt(window.getComputedStyle(pEl).fontWeight) || 400) : 400;
                // 普通 button 跳过（不是手风琴/Tab 触发器）
                if (tag === 'button' &&
                    !el.hasAttribute('aria-expanded') &&
                    !el.hasAttribute('aria-selected')) return;
                const isHeading = /^h[1-6]$/.test(tag);
                // 标题（h1-h6）：视觉粗度来自字号，font-weight 可能只有 400/500；
                //   只要 fw >= 400 即视为"强调文本"纳入检测
                // 非标题：fw >= 600 且与父元素字重不同（避免重复上报继承值）
                const fwThreshold = isHeading ? 400 : 600;
                if (fw >= fwThreshold && (isHeading ? true : fw !== pFW)) {
                    let t = el.innerText.trim();
                    if (!t || t.length > 300) return;
                    if (isHeading) {
                        // 标题内可能有 <br> 换行（响应式排版），统一折叠为空格再比对
                        // 注意：用 \\n / \\t 避免 Python 在传入 JS 前先转义为真实字符导致 regex 跨行语法错误
                        t = t.replace(/[ \\t]*\\n[ \\t]*/g, ' ').trim();
                    } else if (t.indexOf('\\n') !== -1) {
                        // 非标题含换行说明是多段文字块，跳过
                        return;
                    }
                    if (t) texts.push(t);
                }
            });
            return [...new Set(texts)];
            }""",
            matched_selector,
        ) or []
        bold_texts.extend(css_bold)
        bold_texts = list(dict.fromkeys(bold_texts))  # 去重保序

        # 语义高亮：<mark>（排除容器直属结构区域）
        for el in main.locator("mark").all():
            try:
                if el.evaluate(
                    """(el, sel) => {
                    const cont = document.querySelector(sel);
                    if (!cont) return false;
                    const zone = el.closest('header, footer, nav, aside');
                    return !!(zone && zone.parentElement === cont);
                    }""",
                    matched_selector,
                ):
                    continue
            except Exception:
                pass
            try:
                t = el.inner_text().strip()
                if t and len(t) <= 300:
                    highlight_texts.append(t)
            except Exception:
                continue

        # CSS 高亮（背景色）：background-color 与父元素/页面默认背景色不同
        css_hl: list[str] = page.evaluate(
            """(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return [];
            function _skipZone(el) {
                const z = el.closest('header, footer, nav, aside');
                return !!(z && z.parentElement === mainEl);
            }
            const bodyBG = window.getComputedStyle(document.body).backgroundColor;
            const htmlBG = window.getComputedStyle(document.documentElement).backgroundColor;
            const skipBG = new Set([bodyBG, htmlBG,
                                     'rgba(0, 0, 0, 0)', 'rgb(255, 255, 255)',
                                     'transparent']);
            const skipTags = new Set(['mark','script','style','img','video','iframe']);
            const texts = [];
            mainEl.querySelectorAll('*:not(mark)').forEach(el => {
                if (_skipZone(el)) return;
                if (skipTags.has(el.tagName.toLowerCase())) return;
                const cs   = window.getComputedStyle(el);
                const bg   = cs.backgroundColor;
                const pEl  = el.parentElement;
                const pBG  = pEl ? window.getComputedStyle(pEl).backgroundColor : null;
                if (bg && !skipBG.has(bg) && bg !== pBG) {
                    const t = el.innerText.trim();
                    if (t && t.length <= 300) texts.push(t);
                }
            });
            return [...new Set(texts)];
            }""",
            matched_selector,
        ) or []
        highlight_texts.extend(css_hl)

        # CSS 高亮（文字颜色）：仅捕获高饱和度强调色（如橙色 text-orange-550）
        # 过滤掉深色正文、灰色说明文字等非强调性颜色，避免误报
        css_color_hl: list[str] = page.evaluate(
            """(sel) => {
            const mainEl = document.querySelector(sel);
            if (!mainEl) return [];
            const skipTags = new Set([
                'a','button','mark','h1','h2','h3','h4','h5','h6',
                'nav','script','style','img','video','iframe','th'
            ]);

            // 将 rgb(r,g,b) 转为 HSL，返回 {h, s, l}（s/l 均为 0~1）
            function rgbToHsl(color) {
                const m = color.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                if (!m) return null;
                const r = parseInt(m[1]) / 255;
                const g = parseInt(m[2]) / 255;
                const b = parseInt(m[3]) / 255;
                const max = Math.max(r, g, b), min = Math.min(r, g, b);
                const l = (max + min) / 2;
                if (max === min) return { h: 0, s: 0, l };
                const d = max - min;
                const s = d / (1 - Math.abs(2 * l - 1));
                let h = 0;
                if (max === r) h = ((g - b) / d + 6) % 6;
                else if (max === g) h = (b - r) / d + 2;
                else h = (r - g) / d + 4;
                return { h: h / 6, s, l };
            }

            // 只接受高饱和度（S>50%）且亮度适中（非纯黑/纯白）的强调色
            function isAccentColor(color) {
                const hsl = rgbToHsl(color);
                if (!hsl) return false;
                return hsl.s > 0.5 && hsl.l > 0.15 && hsl.l < 0.85;
            }

            function _skipZone(el) {
                const z = el.closest('header, footer, nav, aside');
                return !!(z && z.parentElement === mainEl);
            }
            const texts = [];
            mainEl.querySelectorAll('*').forEach(el => {
                if (_skipZone(el)) return;
                if (skipTags.has(el.tagName.toLowerCase())) return;
                const cs    = window.getComputedStyle(el);
                const color = cs.color;
                const pEl   = el.parentElement;
                const pColor = pEl ? window.getComputedStyle(pEl).color : null;
                // 直接文本子节点判断，避免父容器颜色重复上报
                const hasDirectText = Array.from(el.childNodes)
                    .some(n => n.nodeType === 3 && n.textContent.trim());
                if (color !== pColor && isAccentColor(color) && hasDirectText) {
                    const t = el.innerText.trim();
                    if (t && t.length <= 300) texts.push(t);
                }
            });
            return [...new Set(texts)];
            }""",
            matched_selector,
        ) or []
        highlight_texts.extend(css_color_hl)

        highlight_texts = list(dict.fromkeys(highlight_texts))

    except Exception:
        pass  # 格式化提取失败不阻塞其他检查

    # 9. 点击触发型视频（截图完成后再做，避免弹窗污染截图）
    try:
        click_videos = _find_click_triggered_videos(page, main)
        existing_ids = {v.video_id for v in videos if v.video_id}
        existing_srcs = {v.src for v in videos}
        for cv in click_videos:
            if cv.video_id and cv.video_id in existing_ids:
                continue
            if cv.src in existing_srcs:
                continue
            videos.append(cv)
    except Exception:
        pass

    return PageData(
        url=url,
        base_domain=base_domain,
        text=text,
        links=links,
        videos=videos,
        images=images,
        screenshot=screenshot,
        bold_texts=bold_texts,
        highlight_texts=highlight_texts,
    )


# ── 响应式截图（A 站多视口） ────────────────────────────────────

def take_responsive_screenshots(
    page: Page,
    viewports: list[dict],
) -> list[dict]:
    """
    在不同视口宽度下对 **已加载** 的页面截完整页面截图。

    直接在现有页面上切换视口尺寸（不重新导航），避免触发 Cloudflare 等人机校验。

    参数：
        page      — 已完成加载的 Playwright Page
        viewports — 断点列表，每项 {"label": str, "width": int, "height": int}

    返回：
        [{"label": str, "width": int, "screenshot": Optional[bytes], "error": Optional[str]}, ...]
    """
    results: list[dict] = []

    # 记录原始视口，截图结束后恢复
    try:
        orig_vp = page.viewport_size or {"width": 1280, "height": 900}
    except Exception:
        orig_vp = {"width": 1280, "height": 900}

    for vp in viewports:
        width  = int(vp.get("width",  1280))
        height = int(vp.get("height", 900))
        label  = str(vp.get("label",  f"{width}px"))
        entry: dict = {"label": label, "width": width, "screenshot": None, "error": None}

        try:
            # 切换视口（不重新导航，页面已通过人机校验）
            page.set_viewport_size({"width": width, "height": height})

            # 等待浏览器完成重排/重绘
            page.wait_for_timeout(1_500)

            # 重新滚动，触发新视口下可能出现的懒加载内容（步长 300px）
            _do_full_scroll(page, step=300, pause_ms=500)
            page.wait_for_timeout(2_000)
            _wait_for_images(page, timeout_ms=30_000)

            # 滚回顶部，稳定布局
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(1_500)

            # 截图前隐藏页脚，截完恢复
            page.evaluate("""() => {
                const FOOTER_SEL = 'footer, [role="contentinfo"], #footer, .footer, .site-footer, .page-footer';
                window.__resp_hidden_footers = [];
                document.querySelectorAll(FOOTER_SEL).forEach(el => {
                    window.__resp_hidden_footers.push([el, el.style.display]);
                    el.style.display = 'none';
                });
            }""")
            try:
                entry["screenshot"] = page.screenshot(full_page=True)
            finally:
                page.evaluate("""() => {
                    (window.__resp_hidden_footers || []).forEach(([el, orig]) => {
                        el.style.display = orig;
                    });
                    delete window.__resp_hidden_footers;
                }""")

        except Exception as exc:
            entry["error"] = str(exc)

        results.append(entry)

    # 恢复原始视口
    try:
        page.set_viewport_size(orig_vp)
    except Exception:
        pass

    return results
