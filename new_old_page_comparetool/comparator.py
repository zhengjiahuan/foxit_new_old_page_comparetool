"""
comparator.py — 对两个 PageData 进行逐项比对

比对维度：
  1. 文本     —— 归一化后全量对比，用 difflib 生成有序 diff；
               区分「内容不同」与「内容一致但顺序错误」两种情况
  2. 链接     —— 站内链只比路径；外链全量比较；检查 A 站域名正确性
  3. 视频     —— 匹配视频 ID（YouTube/Vimeo）；HTTP 检查 A 站视频 URL 可访问性
  4. 截图视觉 —— Pillow 像素差比较（与图片 URL 无关）
"""
from __future__ import annotations

import collections
import difflib
import html as html_mod
import io
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import requests
from PIL import Image, ImageChops

from extractor import PageData, LinkInfo, VideoInfo

# ── 数据结构 ────────────────────────────────────────────────

@dataclass
class TextDiff:
    similarity: float       # 0.0 ~ 1.0，基于 SequenceMatcher
    diff_html: str          # 带颜色的 HTML 片段（含上下文）
    has_diff: bool

    # 顺序相关诊断
    is_reorder_only: bool = False   # True = 内容完全相同，仅顺序不同
    reorder_items: list[str] = field(default_factory=list)
    # 内容级差异（不考虑顺序）
    missing_lines: list[str] = field(default_factory=list)   # B站有 A站无
    extra_lines:   list[str] = field(default_factory=list)   # A站有 B站无


@dataclass
class LinkIssue:
    level: str                  # 'error' | 'warning'
    issue_type: str             # 见下方常量
    test_href: Optional[str]
    ref_href: Optional[str]
    description: str
    ref_link_texts:  list[str] = field(default_factory=list)  # B站该URL对应的"文案 › 区块"
    test_link_texts: list[str] = field(default_factory=list)  # A站该URL对应的"文案 › 区块"


@dataclass
class VideoRow:
    ref_src: Optional[str]
    test_src: Optional[str]
    ref_id: Optional[str]
    test_id: Optional[str]
    id_match: bool
    test_accessible: Optional[bool]  # None = 未检查
    http_status: Optional[int]
    issue: Optional[str]             # None = 无问题


@dataclass
class ImageCompare:
    similarity_pct: float      # 0 ~ 100
    has_significant_diff: bool
    note: str = ""


@dataclass
class CompareResult:
    lang: str
    path: str
    test_url: str
    ref_url: str
    test_error: Optional[str]
    ref_error: Optional[str]
    text_diff: Optional[TextDiff]
    link_issues: list[LinkIssue]
    video_rows: list[VideoRow]
    image_compare: Optional[ImageCompare]
    test_screenshot: Optional[bytes]
    ref_screenshot: Optional[bytes]
    format_diff: Optional[FormatDiff] = None   # 加粗/高亮格式比对
    passing_int_paths: list[str] = field(default_factory=list)  # 两站均有的站内链路径
    passing_ext_urls:  list[str] = field(default_factory=list)  # 两站均有的外链 URL
    passing_int_labels: dict = field(default_factory=dict)  # 路径 → 文案列表
    passing_ext_labels: dict = field(default_factory=dict)  # URL  → 文案列表
    # A站多视口响应式截图；每项: {"label": str, "width": int, "screenshot": bytes|None, "error": str|None}
    responsive_screenshots: list[dict] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.test_error or self.ref_error:
            return "error"
        fail = (
            (self.text_diff and self.text_diff.has_diff)
            or any(i.level == "error" for i in self.link_issues)
            or any(v.issue for v in self.video_rows)
            or (self.image_compare and self.image_compare.has_significant_diff)
        )
        return "fail" if fail else "pass"

    @property
    def failed_checks(self) -> list[str]:
        items: list[str] = []
        if self.text_diff and self.text_diff.has_diff:
            if self.text_diff.is_reorder_only:
                items.append(f"文本顺序({len(self.text_diff.reorder_items)}处位移)")
            else:
                items.append(f"文本({self.text_diff.similarity:.0%})")
        errs = [i for i in self.link_issues if i.level == "error"]
        warns = [i for i in self.link_issues if i.level == "warning"]
        if errs:
            items.append(f"链接({len(errs)}错误{',' + str(len(warns)) + '警告' if warns else ''})")
        elif warns:
            items.append(f"链接({len(warns)}警告)")
        vi = [v for v in self.video_rows if v.issue]
        if vi:
            items.append(f"视频({len(vi)}处)")
        if self.image_compare and self.image_compare.has_significant_diff:
            items.append(f"截图({self.image_compare.similarity_pct:.0f}%)")
        return items


# ── 1. 文本比对 ──────────────────────────────────────────────

_CONTEXT = 3   # diff 上下文行数


def compare_text(test_text: str, ref_text: str) -> TextDiff:
    """
    归一化后逐行有序比对，区分两种差异类型：
      - 内容差异：某行在 B站 有，A站 无（或反之）→ 红/绿高亮
      - 顺序差异：相同内容行但先后位置不一致   → 橙色 ↕ 标记
    """
    if not test_text and not ref_text:
        return TextDiff(similarity=1.0, diff_html="", has_diff=False)
    if not test_text:
        return TextDiff(similarity=0.0,
                        diff_html='<p class="text-danger">⚠ A站 &lt;main&gt; 无文本内容</p>',
                        has_diff=True)
    if not ref_text:
        return TextDiff(similarity=0.0,
                        diff_html='<p class="text-danger">⚠ B站 &lt;main&gt; 无文本内容</p>',
                        has_diff=True)

    lines_a = _split_lines(test_text)   # A站（被测）
    lines_b = _split_lines(ref_text)    # B站（参考）

    # ── 内容差异分析（顺序无关，用 Counter 比较） ──────────────
    # 文本比对以"内容是否存在"为准，不因提取顺序不同而报位置偏移
    counter_a = collections.Counter(lines_a)
    counter_b = collections.Counter(lines_b)

    missing_lines: list[str] = []   # B站有，A站无
    extra_lines:   list[str] = []   # A站有，B站无
    for line in sorted(set(counter_a) | set(counter_b)):
        diff_cnt = counter_b[line] - counter_a[line]
        if diff_cnt > 0:
            missing_lines.extend([line] * diff_cnt)
        elif diff_cnt < 0:
            extra_lines.extend([line] * (-diff_cnt))

    has_diff = bool(missing_lines or extra_lines)

    if not has_diff:
        return TextDiff(similarity=1.0, diff_html="", has_diff=False)

    # 相似度：基于内容匹配行数，顺序无关
    common_count = sum((counter_a & counter_b).values())
    total_count  = len(lines_a) + len(lines_b)
    similarity   = (2 * common_count / total_count) if total_count else 1.0

    # ── 生成 diff HTML（顺序无关版）──────────────────────────────
    # 策略：用 difflib 生成带上下文的视图，但把"两端都有、只是顺序不同"的行
    #       当作普通匹配行（灰色）而非位置偏移（橙色），彻底消除误报。
    matcher = difflib.SequenceMatcher(None, lines_a, lines_b, autojunk=False)
    parts: list[str] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            block = lines_a[i1:i2]
            if len(block) > _CONTEXT * 2 + 1:
                for ln in block[:_CONTEXT]:
                    parts.append(f'<div class="diff-eq">&nbsp; {_esc(ln)}</div>')
                parts.append(
                    f'<div class="diff-skip text-muted small">'
                    f'… 省略 {len(block) - _CONTEXT * 2} 行相同内容 …'
                    f'</div>'
                )
                for ln in block[-_CONTEXT:]:
                    parts.append(f'<div class="diff-eq">&nbsp; {_esc(ln)}</div>')
            else:
                for ln in block:
                    parts.append(f'<div class="diff-eq">&nbsp; {_esc(ln)}</div>')

        elif tag in ("replace", "delete"):
            for ln in lines_a[i1:i2]:
                if counter_b[ln] > 0:
                    # B站也有此行，仅提取顺序不同 → 视为匹配，不报位置偏移
                    parts.append(f'<div class="diff-eq">&nbsp; {_esc(ln)}</div>')
                else:
                    # A站多余（B站无此行）
                    parts.append(f'<div class="diff-del">－ {_esc(ln)}</div>')

        if tag in ("replace", "insert"):
            for ln in lines_b[j1:j2]:
                if counter_a[ln] > 0:
                    # A站也有此行，已在上面以灰色显示，此处跳过避免重复
                    pass
                else:
                    # A站缺失（B站有，A站无）
                    parts.append(f'<div class="diff-add">＋ {_esc(ln)}</div>')

    return TextDiff(
        similarity=similarity,
        diff_html="\n".join(parts),
        has_diff=True,
        is_reorder_only=False,     # 不再区分"仅顺序不同"，顺序差异不影响结果
        reorder_items=[],
        missing_lines=missing_lines[:20],
        extra_lines=extra_lines[:20],
    )


def _normalize_quotes(s: str) -> str:
    """将各种撇号/引号形式统一为 ASCII 直引号，避免因字符编码不同产生误报。
    处理范围：
      &#x27; / &#39;（HTML 实体）→ 先由上层 html.unescape 处理，此处只处理 Unicode
      \u2019  右单引号 '（弯引号 / smart quote）→ '
      \u2018  左单引号 '                          → '
      \u02bc  修饰用撇号 ʼ                        → '
    """
    return (s
            .replace('\u2019', "'")
            .replace('\u2018', "'")
            .replace('\u02bc', "'"))


def _split_lines(text: str) -> list[str]:
    import html as _html
    return [
        _normalize_quotes(_html.unescape(ln.strip()))
        for ln in text.splitlines()
        if ln.strip()
    ]


def _esc(s: str) -> str:
    return html_mod.escape(s)


# ── 2. 格式化文本比对（加粗 / 高亮） ────────────────────────

@dataclass
class FormatDiff:
    missing_bold: list[str]       # B站加粗，A站未加粗 → 错误
    extra_bold: list[str]         # A站加粗，B站未加粗 → 警告
    missing_highlight: list[str]  # B站高亮，A站未高亮 → 错误
    extra_highlight: list[str]    # A站高亮，B站未高亮 → 警告
    has_diff: bool
    common_bold: list[str] = field(default_factory=list)       # 两站均加粗（一致）
    common_highlight: list[str] = field(default_factory=list)  # 两站均高亮（一致）


def _ordered_diff(source: list[str], exclude: set[str]) -> list[str]:
    """按 source 的页面顺序输出差集（去重，保留首次出现位置）。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in source:
        if item not in exclude and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def compare_formatting(test_data: PageData, ref_data: PageData) -> FormatDiff:
    """
    比较加粗与高亮文本集合。
    B站有而A站无 → error；A站有而B站无 → warning。
    输出顺序按差异项在页面中从上到下的位置排列。
    """
    test_bold = set(test_data.bold_texts)
    ref_bold  = set(ref_data.bold_texts)
    test_hl   = set(test_data.highlight_texts)
    ref_hl    = set(ref_data.highlight_texts)

    # 按 B站（ref）页面顺序输出 missing；按 A站（test）页面顺序输出 extra
    missing_bold = _ordered_diff(ref_data.bold_texts,  test_bold)
    extra_bold   = _ordered_diff(test_data.bold_texts, ref_bold)
    missing_hl   = _ordered_diff(ref_data.highlight_texts,  test_hl)
    extra_hl     = _ordered_diff(test_data.highlight_texts, ref_hl)

    # 两站均存在的项（按 B站页面顺序去重）
    _seen: set[str] = set()
    common_bold: list[str] = []
    for t in ref_data.bold_texts:
        if t in test_bold and t not in _seen:
            _seen.add(t); common_bold.append(t)
    _seen2: set[str] = set()
    common_hl: list[str] = []
    for t in ref_data.highlight_texts:
        if t in test_hl and t not in _seen2:
            _seen2.add(t); common_hl.append(t)

    return FormatDiff(
        missing_bold=missing_bold,
        extra_bold=extra_bold,
        missing_highlight=missing_hl,
        extra_highlight=extra_hl,
        has_diff=bool(missing_bold or extra_bold or missing_hl or extra_hl),
        common_bold=common_bold,
        common_highlight=common_hl,
    )


# ── 3. 链接比对 ──────────────────────────────────────────────

def _link_label(link: "LinkInfo") -> str:
    """将一条 LinkInfo 格式化为可读的「文案 › 区块」标注。"""
    text = link.text.replace("\n", " ").strip()
    hint = link.section_hint.strip()
    if text and hint:
        return f"{text}  ›  {hint}"
    return text or hint or "（无文案）"


def _page_order(links: list, key_fn) -> dict:
    """返回 {key: 首次出现的索引}，用于按页面位置排序（DOM 顺序即上→下、左→右）。"""
    result: dict = {}
    for i, lk in enumerate(links):
        k = key_fn(lk)
        if k not in result:
            result[k] = i
    return result


def _collect_labels(links: list, key_fn) -> dict:
    """按 key_fn(link) 分组，返回 {key: [label, ...]}（去重保序）。"""
    result: dict = {}
    for lk in links:
        k = key_fn(lk)
        label = _link_label(lk)
        if k not in result:
            result[k] = []
        if label not in result[k]:
            result[k].append(label)
    return result


def compare_links(
    test_data: PageData,
    ref_data: PageData,
    test_base: str,
    ref_base: str,
) -> list[LinkIssue]:
    issues: list[LinkIssue] = []

    # 整理路径集合
    test_int_paths = {_norm_path(l.path) for l in test_data.links if l.is_internal}
    ref_int_paths  = {_norm_path(l.path) for l in ref_data.links  if l.is_internal}
    test_ext_urls  = {_norm_ext(l.href)  for l in test_data.links if not l.is_internal}
    ref_ext_urls   = {_norm_ext(l.href)  for l in ref_data.links  if not l.is_internal}

    # 构建「路径/URL → 文案标注」映射，供后续回填
    ref_int_labels  = _collect_labels([l for l in ref_data.links  if l.is_internal],
                                      lambda l: _norm_path(l.path))
    test_int_labels = _collect_labels([l for l in test_data.links if l.is_internal],
                                      lambda l: _norm_path(l.path))
    ref_ext_labels  = _collect_labels([l for l in ref_data.links  if not l.is_internal],
                                      lambda l: _norm_ext(l.href))
    test_ext_labels = _collect_labels([l for l in test_data.links if not l.is_internal],
                                      lambda l: _norm_ext(l.href))

    # 构建「路径/URL → 页面位置索引」，用于按页面上下顺序排列结果
    ref_int_order  = _page_order([l for l in ref_data.links  if l.is_internal],
                                 lambda l: _norm_path(l.path))
    test_int_order = _page_order([l for l in test_data.links if l.is_internal],
                                 lambda l: _norm_path(l.path))
    ref_ext_order  = _page_order([l for l in ref_data.links  if not l.is_internal],
                                 lambda l: _norm_ext(l.href))
    test_ext_order = _page_order([l for l in test_data.links if not l.is_internal],
                                 lambda l: _norm_ext(l.href))

    # (a) 站内链路径比对（按链接在 B站/A站 页面中的位置排序）
    for path in sorted(ref_int_paths - test_int_paths,
                       key=lambda p: ref_int_order.get(p, 9999)):
        issues.append(LinkIssue(
            level="error", issue_type="internal_missing",
            test_href=None, ref_href=f"https://{ref_base}{path}",
            description=f"A站缺少站内链路径：{path}",
            ref_link_texts=ref_int_labels.get(path, []),
        ))
    for path in sorted(test_int_paths - ref_int_paths,
                       key=lambda p: test_int_order.get(p, 9999)):
        issues.append(LinkIssue(
            level="warning", issue_type="internal_extra",
            test_href=f"https://{test_base}{path}", ref_href=None,
            description=f"A站多出站内链路径（B站无）：{path}",
            test_link_texts=test_int_labels.get(path, []),
        ))

    # (b) A站站内链域名检查 —— 不能出现 B站域名
    for link in test_data.links:
        if not link.is_internal:
            continue
        dom = link.domain
        if not dom:
            continue
        if ref_base in dom:
            issues.append(LinkIssue(
                level="error", issue_type="wrong_domain",
                test_href=link.href, ref_href=None,
                description=f"A站站内链域名错误（含B站域名 {dom}）：{link.href}",
                test_link_texts=[_link_label(link)],
            ))
        elif dom != test_base:
            issues.append(LinkIssue(
                level="warning", issue_type="unexpected_domain",
                test_href=link.href, ref_href=None,
                description=f"A站站内链使用了非预期域名 {dom}：{link.href}",
                test_link_texts=[_link_label(link)],
            ))

    # (c) 外链完全一致（按链接在 B站/A站 页面中的位置排序）
    for url in sorted(ref_ext_urls - test_ext_urls,
                      key=lambda u: ref_ext_order.get(u, 9999)):
        issues.append(LinkIssue(
            level="error", issue_type="external_missing",
            test_href=None, ref_href=url,
            description=f"A站缺少外链：{url}",
            ref_link_texts=ref_ext_labels.get(url, []),
        ))
    for url in sorted(test_ext_urls - ref_ext_urls,
                      key=lambda u: test_ext_order.get(u, 9999)):
        issues.append(LinkIssue(
            level="warning", issue_type="external_extra",
            test_href=url, ref_href=None,
            description=f"A站多出外链（B站无）：{url}",
            test_link_texts=test_ext_labels.get(url, []),
        ))

    # ── 后处理：合并"同一文案/同一位置，A/B 链接地址不同"的两条记录为一条 ──
    # 当"A站多出"和"A站缺少"两条 issue 共享相同的锚文本时，说明两端同一位置
    # 的链接地址不同，合并展示更直观。
    issues = _merge_changed_links(issues)

    return issues


def _merge_changed_links(issues: list[LinkIssue]) -> list[LinkIssue]:
    """把共享锚文本的"多出"+"缺少"对合并为一条"链接地址不一致"记录。"""
    _extra_types   = {"internal_extra",   "external_extra"}
    _missing_types = {"internal_missing", "external_missing"}

    extra_issues   = [i for i in issues if i.issue_type in _extra_types]
    missing_issues = [i for i in issues if i.issue_type in _missing_types]
    other_issues   = [i for i in issues if i.issue_type not in _extra_types | _missing_types]

    used_extra   = set()
    used_missing = set()
    merged: list[LinkIssue] = []

    for mi, miss in enumerate(missing_issues):
        miss_texts = set(miss.ref_link_texts)
        if not miss_texts:
            continue
        for ei, ext in enumerate(extra_issues):
            if ei in used_extra:
                continue
            ext_texts = set(ext.test_link_texts)
            # 任意一个锚文本相同 → 视为同一位置的链接变更
            if miss_texts & ext_texts:
                shared_texts = list(miss_texts & ext_texts)
                merged.append(LinkIssue(
                    level="error",
                    issue_type="link_changed",
                    test_href=ext.test_href,
                    ref_href=miss.ref_href,
                    description="链接地址不一致（A站与B站同一位置指向不同地址）",
                    test_link_texts=shared_texts,
                    ref_link_texts=shared_texts,
                ))
                used_missing.add(mi)
                used_extra.add(ei)
                break

    result = (
        other_issues
        + merged
        + [m for i, m in enumerate(missing_issues) if i not in used_missing]
        + [e for i, e in enumerate(extra_issues)   if i not in used_extra]
    )
    return result


def _norm_path(path: str) -> str:
    """路径统一加尾部斜杠"""
    path = path.rstrip("/")
    return (path + "/") if path else "/"


def _norm_ext(url: str) -> str:
    """外链规范化：去掉尾部斜杠（保留查询字符串）"""
    p = urlparse(url)
    path = p.path.rstrip("/") or "/"
    base = f"{p.scheme}://{p.netloc}{path}"
    return f"{base}?{p.query}" if p.query else base


# ── 4. 视频比对 ──────────────────────────────────────────────

def compare_videos(
    test_data: PageData,
    ref_data: PageData,
    http_timeout: int = 10,
) -> list[VideoRow]:
    rows: list[VideoRow] = []
    rv = ref_data.videos
    tv = test_data.videos

    if not rv and not tv:
        return rows

    for i in range(max(len(rv), len(tv))):
        ref_v  = rv[i] if i < len(rv) else None
        test_v = tv[i] if i < len(tv) else None

        id_match = False
        issue: Optional[str] = None

        if ref_v and test_v:
            if ref_v.video_id and test_v.video_id:
                id_match = ref_v.video_id == test_v.video_id
                if not id_match:
                    issue = f"视频ID不一致 — B站:{ref_v.video_id}，A站:{test_v.video_id}"
            elif ref_v.src == test_v.src:
                id_match = True
            else:
                issue = "视频地址不一致且无法提取ID进行比对"
        elif ref_v and not test_v:
            issue = f"A站缺少视频（B站：{ref_v.src[:80]}）"
        else:
            issue = f"A站多出视频（B站无）：{(test_v.src or '')[:80]}"

        # A站视频 URL 可访问性检查
        accessible: Optional[bool] = None
        http_status: Optional[int] = None
        if test_v and test_v.src.startswith("http"):
            accessible, http_status = _check_url(test_v.src, http_timeout)
            if accessible is False:
                msg = f"A站视频URL不可访问（HTTP {http_status or 'N/A'}）"
                issue = f"{issue}；{msg}" if issue else msg

        rows.append(VideoRow(
            ref_src=ref_v.src if ref_v else None,
            test_src=test_v.src if test_v else None,
            ref_id=ref_v.video_id if ref_v else None,
            test_id=test_v.video_id if test_v else None,
            id_match=id_match,
            test_accessible=accessible,
            http_status=http_status,
            issue=issue,
        ))

    return rows


_HTTP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

def _check_url(url: str, timeout: int) -> tuple[bool, Optional[int]]:
    headers = {"User-Agent": _HTTP_UA}
    try:
        r = requests.head(url, headers=headers, timeout=timeout,
                          allow_redirects=True)
        ok = 200 <= r.status_code < 400
        return ok, r.status_code
    except Exception:
        pass
    try:
        r = requests.get(url, headers=headers, timeout=timeout,
                         allow_redirects=True, stream=True)
        ok = 200 <= r.status_code < 400
        return ok, r.status_code
    except Exception:
        return False, None


# ── 5. 截图视觉比对 ──────────────────────────────────────────

def compare_screenshots(
    test_bytes: bytes,
    ref_bytes: bytes,
    threshold_pct: float = 5.0,
    pixel_diff_threshold: int = 30,
) -> ImageCompare:
    """
    像素级比对：以灰度差直方图统计"显著差异像素"比例。
    threshold_pct   : 显著差异像素超过多少百分比才报警
    pixel_diff_threshold : 单像素亮度差超过此值才算"显著"（0~255）
    """
    try:
        img_a = Image.open(io.BytesIO(test_bytes)).convert("RGB")
        img_b = Image.open(io.BytesIO(ref_bytes)).convert("RGB")

        if img_a.size != img_b.size:
            img_a = img_a.resize(img_b.size, Image.LANCZOS)

        diff = ImageChops.difference(img_a, img_b).convert("L")
        hist = diff.histogram()                       # 256 个灰度桶
        total = img_a.width * img_a.height
        significant = sum(hist[pixel_diff_threshold:])
        diff_pct = (significant / total) * 100 if total else 0.0

        return ImageCompare(
            similarity_pct=100.0 - diff_pct,
            has_significant_diff=diff_pct > threshold_pct,
            note=(
                f"差异像素占比 {diff_pct:.2f}%"
                f"（阈值 {pixel_diff_threshold}/255，告警线 {threshold_pct}%）"
            ),
        )
    except Exception as exc:
        return ImageCompare(
            similarity_pct=0.0,
            has_significant_diff=True,
            note=f"截图比对异常：{exc}",
        )


# ── 汇总入口 ─────────────────────────────────────────────────

def compare_pages(
    test_data: PageData,
    ref_data: PageData,
    test_base: str,
    ref_base: str,
    lang: str,
    path: str,
    image_diff_threshold: float = 5.0,
    http_timeout: int = 10,
) -> CompareResult:
    text_diff: Optional[TextDiff] = None
    link_issues: list[LinkIssue] = []
    video_rows: list[VideoRow] = []
    image_compare: Optional[ImageCompare] = None

    format_diff: Optional[FormatDiff] = None

    passing_int_paths: list[str] = []
    passing_ext_urls:  list[str] = []

    if not test_data.error and not ref_data.error:
        text_diff    = compare_text(test_data.text, ref_data.text)
        link_issues  = compare_links(test_data, ref_data, test_base, ref_base)
        video_rows   = compare_videos(test_data, ref_data, http_timeout)
        if test_data.screenshot and ref_data.screenshot:
            image_compare = compare_screenshots(
                test_data.screenshot,
                ref_data.screenshot,
                threshold_pct=image_diff_threshold,
            )

        # 计算通过的链接（两站均存在）及其文案，按 B站页面位置排序
        _t_int = {_norm_path(l.path) for l in test_data.links if l.is_internal}
        _r_int = {_norm_path(l.path) for l in ref_data.links  if l.is_internal}
        _t_ext = {_norm_ext(l.href)  for l in test_data.links if not l.is_internal}
        _r_ext = {_norm_ext(l.href)  for l in ref_data.links  if not l.is_internal}

        _r_int_order = _page_order([l for l in ref_data.links if l.is_internal],
                                   lambda l: _norm_path(l.path))
        _r_ext_order = _page_order([l for l in ref_data.links if not l.is_internal],
                                   lambda l: _norm_ext(l.href))
        passing_int_paths = sorted(_r_int & _t_int, key=lambda p: _r_int_order.get(p, 9999))
        passing_ext_urls  = sorted(_r_ext & _t_ext, key=lambda u: _r_ext_order.get(u, 9999))

        # 收集通过链接的文案（优先用 B站，合并 A站）
        _ri_labels = _collect_labels([l for l in ref_data.links  if l.is_internal],
                                     lambda l: _norm_path(l.path))
        _ti_labels = _collect_labels([l for l in test_data.links if l.is_internal],
                                     lambda l: _norm_path(l.path))
        passing_int_labels: dict = {}
        for p in passing_int_paths:
            labels: list[str] = list(dict.fromkeys(
                _ri_labels.get(p, []) + _ti_labels.get(p, [])
            ))
            passing_int_labels[p] = labels

        _re_labels = _collect_labels([l for l in ref_data.links  if not l.is_internal],
                                     lambda l: _norm_ext(l.href))
        _te_labels = _collect_labels([l for l in test_data.links if not l.is_internal],
                                     lambda l: _norm_ext(l.href))
        passing_ext_labels: dict = {}
        for u in passing_ext_urls:
            labels = list(dict.fromkeys(
                _re_labels.get(u, []) + _te_labels.get(u, [])
            ))
            passing_ext_labels[u] = labels

    return CompareResult(
        lang=lang,
        path=path,
        test_url=test_data.url,
        ref_url=ref_data.url,
        test_error=test_data.error,
        ref_error=ref_data.error,
        text_diff=text_diff,
        link_issues=link_issues,
        video_rows=video_rows,
        image_compare=image_compare,
        test_screenshot=test_data.screenshot,
        ref_screenshot=ref_data.screenshot,
        format_diff=format_diff,
        passing_int_paths=passing_int_paths,
        passing_ext_urls=passing_ext_urls,
        passing_int_labels=passing_int_labels,
        passing_ext_labels=passing_ext_labels,
    )
