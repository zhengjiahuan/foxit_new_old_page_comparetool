"""
reporter.py — 生成自包含 HTML 比对报告

报告包含：
  - 页头：站点信息 + 总览统计
  - 汇总表：所有语言 × 路径的通过/失败矩阵
  - 详细结果卡片（可折叠）：文本 diff、链接问题、视频比对、截图对比
  
截图以 base64 内嵌，无需额外文件即可查阅。
"""
from __future__ import annotations

import base64
import html as html_mod
from datetime import datetime
from typing import Optional
from urllib.parse import urlparse

from comparator import CompareResult, TextDiff, LinkIssue, VideoRow, ImageCompare, FormatDiff


# ── 工具函数 ─────────────────────────────────────────────────

def _b64img(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _esc(s: str) -> str:
    return html_mod.escape(s or "")


def _link(url: str, label: Optional[str] = None, max_len: int = 80) -> str:
    if not url:
        return "—"
    disp = _esc((label or url)[:max_len] + ("…" if len(url) > max_len else ""))
    return f'<a href="{_esc(url)}" target="_blank" rel="noopener">{disp}</a>'


def _badge(text: str, color: str) -> str:
    return f'<span class="badge bg-{color}">{_esc(text)}</span>'


# ── 各区块 HTML 片段 ─────────────────────────────────────────

def _section_text(td: Optional[TextDiff]) -> str:
    if td is None:
        return ""
    if not td.has_diff:
        return (
            '<div class="check-block">'
            '<h6>📝 文本比对 ' + _badge("完全一致", "success") + "</h6>"
            "</div>"
        )

    # 根据差异类型选不同徽章与说明
    if td.is_reorder_only:
        main_badge = _badge("顺序不一致", "warning text-dark")
        sub_note = (
            f'<p class="small mb-1" style="color:#856404">'
            f'⚠ 内容完全相同，但 <strong>{len(td.reorder_items)}</strong> 处文本位置与B站不符。'
            f'</p>'
        )
        if td.reorder_items:
            items_html = "".join(
                f'<li class="small"><code>{_esc(ln[:120])}</code></li>'
                for ln in td.reorder_items
            )
            sub_note += f'<ul class="mb-1 ps-3">{items_html}</ul>'
    else:
        main_badge = _badge("内容不一致", "danger")
        parts = []
        if td.missing_lines:
            parts.append(f'A站缺少 <strong>{len(td.missing_lines)}</strong> 行')
        if td.extra_lines:
            parts.append(f'A站多出 <strong>{len(td.extra_lines)}</strong> 行')
        sub_note = (
            f'<p class="small text-muted mb-1">'
            + "；".join(parts)
            + f'（相似度 {td.similarity:.1%}）</p>'
        ) if parts else ""

    legend = (
        '<span class="diff-add-label">绿＝B站有/A站无</span>，'
        '<span class="diff-del-label">红＝A站有/B站无</span>，'
        '<span class="diff-move-label">橙＝位置偏移</span>'
    )

    return f"""
<div class="check-block">
  <h6>📝 文本比对 {main_badge}</h6>
  {sub_note}
  <details>
    <summary class="small text-muted">点击展开 diff（{legend}）</summary>
    <div class="diff-viewer mt-2">{td.diff_html}</div>
  </details>
</div>"""


def _section_links(
    issues: list[LinkIssue],
    passing_int_paths: list[str],
    passing_ext_urls: list[str],
    test_base: str = "",
    ref_base: str = "",
    passing_int_labels: Optional[dict] = None,
    passing_ext_labels: Optional[dict] = None,
) -> str:
    passing_int_labels = passing_int_labels or {}
    passing_ext_labels = passing_ext_labels or {}
    errors = [i for i in issues if i.level == "error"]
    warns  = [i for i in issues if i.level == "warning"]
    pass_cnt = len(passing_int_paths) + len(passing_ext_urls)

    badges = ""
    if errors:
        badges += " " + _badge(f"{len(errors)} 个错误", "danger")
    if warns:
        badges += " " + _badge(f"{len(warns)} 个警告", "warning text-dark")
    if pass_cnt:
        badges += " " + _badge(f"{pass_cnt} 条一致", "success")
    if not issues and not pass_cnt:
        badges = " " + _badge("无链接", "secondary")

    # ── 问题链接表格 ─────────────────────────────────────────
    issue_rows = ""
    for iss in issues:
        if iss.issue_type == "link_changed":
            lvl_badge = _badge("地址变更", "primary")
        elif iss.level == "error":
            lvl_badge = _badge("错误", "danger")
        else:
            lvl_badge = _badge("警告", "warning text-dark")
        label_items = iss.ref_link_texts or iss.test_link_texts
        if label_items:
            labels_html = "<br>".join(
                f'<span class="text-secondary">📌 {_esc(t)}</span>'
                for t in label_items[:3]
            )
            if len(label_items) > 3:
                labels_html += f'<br><span class="text-muted">… 共 {len(label_items)} 处</span>'
        else:
            labels_html = '<span class="text-muted">—</span>'
        issue_rows += f"""
<tr>
  <td>{lvl_badge}</td>
  <td class="small">{_esc(iss.description)}</td>
  <td class="small">{labels_html}</td>
  <td class="small">{_link(iss.test_href or "") if iss.test_href else "—"}</td>
  <td class="small">{_link(iss.ref_href  or "") if iss.ref_href  else "—"}</td>
</tr>"""

    issue_block = ""
    if issue_rows:
        open_attr = ' open' if errors else ''
        issue_block = f"""
  <details{open_attr}>
    <summary class="small text-muted fw-semibold">
      问题链接（{len(errors)} 错误 / {len(warns)} 警告，共 {len(issues)} 条）
    </summary>
    <div class="table-responsive mt-1">
    <table class="table table-sm table-bordered align-middle mb-0">
      <thead class="table-light">
        <tr><th>级别</th><th>问题描述</th><th>链接文案</th><th>A站链接</th><th>B站链接</th></tr>
      </thead>
      <tbody>{issue_rows}</tbody>
    </table></div>
  </details>"""

    # ── 通过链接表格 ─────────────────────────────────────────
    def _labels_html(labels: list) -> str:
        if not labels:
            return '<span class="text-muted">—</span>'
        html = "<br>".join(
            f'<span class="text-secondary">📌 {_esc(t)}</span>'
            for t in labels[:3]
        )
        if len(labels) > 3:
            html += f'<br><span class="text-muted">… 共 {len(labels)} 处</span>'
        return html

    pass_rows = ""
    for p in passing_int_paths:
        a_url = f"https://{test_base}{p}" if test_base else p
        b_url = f"https://{ref_base}{p}"  if ref_base  else p
        labels = passing_int_labels.get(p, [])
        pass_rows += (
            f'<tr class="table-success">'
            f'<td class="text-center">✅</td>'
            f'<td class="small text-muted">站内链</td>'
            f'<td class="small font-monospace">{_esc(p)}</td>'
            f'<td class="small">{_labels_html(labels)}</td>'
            f'<td class="small">{_link(a_url)}</td>'
            f'<td class="small">{_link(b_url)}</td>'
            f'</tr>'
        )
    for u in passing_ext_urls:
        labels = passing_ext_labels.get(u, [])
        pass_rows += (
            f'<tr class="table-success">'
            f'<td class="text-center">✅</td>'
            f'<td class="small text-muted">外链</td>'
            f'<td class="small font-monospace">{_link(u)}</td>'
            f'<td class="small" colspan="2">{_labels_html(labels)}</td>'
            f'</tr>'
        )

    pass_block = ""
    if pass_rows:
        pass_block = f"""
  <details>
    <summary class="small text-muted">
      ✅ 检查通过链接（{pass_cnt} 条，点击展开）
    </summary>
    <div class="table-responsive mt-1">
    <table class="table table-sm table-bordered align-middle mb-0">
      <thead class="table-light">
        <tr><th></th><th>类型</th><th>路径 / URL</th><th>链接文案</th><th>A站</th><th>B站</th></tr>
      </thead>
      <tbody>{pass_rows}</tbody>
    </table></div>
  </details>"""

    if not issue_block and not pass_block:
        return (
            '<div class="check-block">'
            f'<h6>🔗 链接比对{badges}</h6>'
            '</div>'
        )

    return f"""
<div class="check-block">
  <h6>🔗 链接比对{badges}</h6>
  {issue_block}
  {pass_block}
</div>"""


def _section_videos(rows: list[VideoRow]) -> str:
    if not rows:
        return (
            '<div class="check-block">'
            '<h6>🎬 视频比对 ' + _badge("页面无视频", "secondary") + "</h6>"
            "</div>"
        )

    issues = [r for r in rows if r.issue]
    badge  = _badge(f"{len(issues)} 个问题", "danger") if issues else _badge("全部正常", "success")

    trs = ""
    for r in rows:
        id_icon    = "✅" if r.id_match else ("❌" if (r.ref_src and r.test_src) else "—")
        acc_icon   = {True: "✅", False: "❌", None: "—"}.get(r.test_accessible, "—")
        status_str = f"HTTP&nbsp;{r.http_status}" if r.http_status else ""
        issue_str  = f'<span class="text-danger small">{_esc(r.issue)}</span>' if r.issue else ""

        trs += f"""
<tr>
  <td class="small">{_link(r.ref_src or "")  if r.ref_src  else "—"}</td>
  <td class="text-center small">{_esc(r.ref_id  or "—")}</td>
  <td class="small">{_link(r.test_src or "") if r.test_src else "—"}</td>
  <td class="text-center small">{_esc(r.test_id or "—")}</td>
  <td class="text-center">{id_icon}</td>
  <td class="text-center">{acc_icon} {status_str}</td>
  <td>{issue_str}</td>
</tr>"""

    open_attr = ' open' if issues else ''
    return f"""
<div class="check-block">
  <h6>🎬 视频比对 {badge}</h6>
  <details{open_attr}>
    <summary class="small text-muted">点击查看视频比对详情（共 {len(rows)} 个）</summary>
    <div class="table-responsive mt-2">
    <table class="table table-sm table-bordered align-middle mb-0">
      <thead class="table-light">
        <tr>
          <th>B站视频地址</th><th>B站ID</th>
          <th>A站视频地址</th><th>A站ID</th>
          <th>ID一致</th><th>A站可访问</th><th>问题</th>
        </tr>
      </thead>
      <tbody>{trs}</tbody>
    </table>
    </div>
  </details>
</div>"""


def _ss_thumb(data: bytes, label: str, filename: str) -> str:
    """生成可点击放大的截图缩略图，附带下载按钮。"""
    b64 = _b64img(data)
    src = f"data:image/png;base64,{b64}"
    return (
        f'<div class="ss-thumb-wrap">'
        f'<img src="{src}" class="ss-thumb img-fluid border rounded" '
        f'     data-label="{_esc(label)}" data-filename="{_esc(filename)}" '
        f'     title="点击放大" style="cursor:zoom-in;max-height:500px">'
        f'</div>'
    )


def _section_images(
    ic: Optional[ImageCompare],
    test_ss: Optional[bytes],
    ref_ss: Optional[bytes],
) -> str:
    if ic is None:
        badge = _badge("无截图", "secondary")
        note = ""
    elif ic.has_significant_diff:
        badge = _badge(f"存在差异 {ic.similarity_pct:.1f}%", "danger")
        note = f'<p class="small text-muted mt-1">🔍 {_esc(ic.note)}</p>'
    else:
        badge = _badge(f"视觉一致 {ic.similarity_pct:.1f}%", "success")
        note = f'<p class="small text-muted mt-1">🔍 {_esc(ic.note)}</p>'

    ss_html = ""
    if test_ss or ref_ss:
        ref_part  = (
            _ss_thumb(ref_ss,  "B站（参考）", "screenshot_ref.png")
            if ref_ss else '<p class="text-muted">（无截图）</p>'
        )
        test_part = (
            _ss_thumb(test_ss, "A站（被测）", "screenshot_test.png")
            if test_ss else '<p class="text-muted">（无截图）</p>'
        )
        ss_html = f"""
<p class="small text-muted mb-2">💡 点击截图可放大查看，放大后可右键另存为，或使用右上角下载按钮保存。</p>
<div class="row g-3 mt-1">
  <div class="col-md-6">
    <p class="fw-semibold small mb-1">B站（参考）</p>{ref_part}
  </div>
  <div class="col-md-6">
    <p class="fw-semibold small mb-1">A站（被测）</p>{test_part}
  </div>
</div>"""

    open_attr = ' open' if (ic and ic.has_significant_diff) else ''
    return f"""
<div class="check-block">
  <h6>🖼 视觉截图比对 {badge}</h6>
  <p class="small text-muted mb-1">
    💡 图片 URL 可不同；此处通过像素对比判断正文区域视觉外观是否一致。
  </p>
  {note}
  <details{open_attr}>
    <summary class="small text-muted">点击查看截图对比</summary>
    {ss_html}
  </details>
</div>"""


def _section_responsive(screenshots: list[dict]) -> str:
    """A站响应式截图区块（多视口，仅截图展示，不做像素对比）。"""
    if not screenshots:
        return ""

    items_html = ""
    for item in screenshots:
        label = item.get("label", "?")
        width = item.get("width", 0)
        ss    = item.get("screenshot")
        err   = item.get("error")
        col_html = ""
        if ss:
            col_html = _ss_thumb(ss, label, f"responsive_{width}px.png")
        else:
            msg = _esc(err) if err else "截图失败"
            col_html = f'<p class="text-muted small">⚠ {msg}</p>'
        items_html += (
            f'<div class="col-md-6 mb-3">'
            f'<p class="fw-semibold small mb-1">{_esc(label)}</p>'
            f'{col_html}'
            f'</div>'
        )

    return f"""
<div class="check-block">
  <h6>📱 A站响应式截图</h6>
  <p class="small text-muted mb-1">
    💡 A站在不同屏幕宽度下的完整页面截图，点击可放大查看。
  </p>
  <details>
    <summary class="small text-muted">点击展开截图</summary>
    <p class="small text-muted mb-2">💡 点击截图可放大查看，放大后可右键另存为，或使用右上角下载按钮保存。</p>
    <div class="row g-2 mt-1">
      {items_html}
    </div>
  </details>
</div>"""


def _section_format(fd: Optional[FormatDiff]) -> str:
    if fd is None:
        return ""

    errors = len(fd.missing_bold) + len(fd.missing_highlight)
    warns  = len(fd.extra_bold)   + len(fd.extra_highlight)
    common_cnt = len(fd.common_bold) + len(fd.common_highlight)

    badges = ""
    if not fd.has_diff:
        badges = " " + _badge("一致", "success")
    else:
        if errors:
            badges += " " + _badge(f"{errors} 个错误", "danger")
        if warns:
            badges += " " + _badge(f"{warns} 个警告", "warning text-dark")
    if common_cnt:
        badges += " " + _badge(f"{common_cnt} 项一致", "success")

    note = (
        '<p class="small text-muted mb-1">'
        '💡 检测范围：语义标签 <code>&lt;strong&gt;</code> <code>&lt;b&gt;</code> '
        '<code>&lt;mark&gt;</code>，以及 CSS 计算样式 font-weight≥700 / 非默认背景色。'
        '</p>'
    )

    def _rows(items: list[str], icon: str, label: str, row_cls: str = "") -> str:
        cls_attr = f' class="{row_cls}"' if row_cls else ""
        return "".join(
            f'<tr{cls_attr}>'
            f'<td class="text-center" style="width:1.5em">{icon}</td>'
            f'<td class="small">{label}</td>'
            f'<td class="small text-break"><code>{_esc(it[:200])}</code></td></tr>'
            for it in items
        )

    # 差异行（错误/警告）
    diff_rows = (
        _rows(fd.missing_bold,      "❌", "B站加粗 / A站未加粗",  "table-danger")
        + _rows(fd.extra_bold,      "⚠️", "A站加粗 / B站未加粗",  "table-warning")
        + _rows(fd.missing_highlight, "❌", "B站高亮 / A站未高亮",  "table-danger")
        + _rows(fd.extra_highlight,   "⚠️", "A站高亮 / B站未高亮",  "table-warning")
    )

    # 通过行（两站一致）
    pass_rows = (
        _rows(fd.common_bold,      "✅", "两站均加粗")
        + _rows(fd.common_highlight, "✅", "两站均高亮")
    )

    diff_block = ""
    if diff_rows:
        diff_block = f"""
  <details open>
    <summary class="small text-muted fw-semibold">差异项（{errors} 错误 / {warns} 警告）</summary>
    <div class="table-responsive mt-1">
    <table class="table table-sm table-bordered align-middle mb-0">
      <thead class="table-light"><tr><th></th><th>说明</th><th>文本内容</th></tr></thead>
      <tbody>{diff_rows}</tbody>
    </table></div>
  </details>"""

    pass_block = ""
    if pass_rows:
        pass_block = f"""
  <details>
    <summary class="small text-muted">✅ 检查通过项（{common_cnt} 项，点击展开）</summary>
    <div class="table-responsive mt-1">
    <table class="table table-sm table-bordered align-middle mb-0">
      <thead class="table-light"><tr><th></th><th>说明</th><th>文本内容</th></tr></thead>
      <tbody>{pass_rows}</tbody>
    </table></div>
  </details>"""

    if not diff_rows and not pass_rows:
        return (
            '<div class="check-block">'
            f'<h6>🖊 格式比对（加粗/高亮）{badges}</h6>'
            f'{note}'
            '<p class="small text-muted">（未检测到加粗或高亮文本）</p>'
            '</div>'
        )

    return f"""
<div class="check-block">
  <h6>🖊 格式比对（加粗/高亮）{badges}</h6>
  {note}
  {diff_block}
  {pass_block}
</div>"""


# ── 辅助：汇总表单元格 ────────────────────────────────────────

def _cell_text(td: Optional[TextDiff]) -> str:
    if td is None:
        return '<span class="text-muted">—</span>'
    if not td.has_diff:
        return "✅"
    if td.is_reorder_only:
        return f'⚠ <small class="text-warning">顺序({len(td.reorder_items)}处)</small>'
    return f'❌ <small class="text-danger">({td.similarity:.0%})</small>'


def _cell_format(fd: Optional[FormatDiff]) -> str:
    if fd is None:
        return '<span class="text-muted">—</span>'
    if not fd.has_diff:
        return "✅"
    e = len(fd.missing_bold) + len(fd.missing_highlight)
    w = len(fd.extra_bold)   + len(fd.extra_highlight)
    parts = []
    if e:
        parts.append(f'<span class="text-danger">{e}错</span>')
    if w:
        parts.append(f'<span class="text-warning">{w}警</span>')
    return "❌ " + "/".join(parts)


def _cell_links(issues: list[LinkIssue]) -> str:
    if not issues:
        return "✅"
    e = sum(1 for i in issues if i.level == "error")
    w = sum(1 for i in issues if i.level == "warning")
    parts = []
    if e:
        parts.append(f'<span class="text-danger">{e}错</span>')
    if w:
        parts.append(f'<span class="text-warning">{w}警</span>')
    return "❌ " + "/".join(parts)


def _cell_videos(rows: list[VideoRow]) -> str:
    if not rows:
        return '<span class="text-muted">无视频</span>'
    bad = sum(1 for r in rows if r.issue)
    return f'❌ <small class="text-danger">({bad})</small>' if bad else "✅"


def _cell_images(ic: Optional[ImageCompare]) -> str:
    if ic is None:
        return '<span class="text-muted">—</span>'
    if ic.has_significant_diff:
        return f'❌ <small class="text-danger">({ic.similarity_pct:.0f}%)</small>'
    return f'✅ <small class="text-muted">({ic.similarity_pct:.0f}%)</small>'


_STATUS_BADGE = {
    "pass":  '<span class="badge bg-success">通过</span>',
    "fail":  '<span class="badge bg-danger">失败</span>',
    "error": '<span class="badge bg-warning text-dark">错误</span>',
}


# ── 主入口 ───────────────────────────────────────────────────

def generate_report(
    results: list[CompareResult],
    test_site: str,
    ref_site: str,
) -> str:
    now    = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _test_base = urlparse(test_site).netloc or test_site
    _ref_base  = urlparse(ref_site).netloc  or ref_site
    total  = len(results)
    passed = sum(1 for r in results if r.status == "pass")
    failed = sum(1 for r in results if r.status == "fail")
    errors = sum(1 for r in results if r.status == "error")

    # 汇总表
    summary_rows = ""
    for r in results:
        anchor   = f"r-{r.lang}-{r.path.strip('/').replace('/', '-')}"
        stat_bge = _STATUS_BADGE.get(r.status, "")
        summary_rows += f"""
<tr>
  <td><a href="#{anchor}">{_esc(r.lang.upper())}</a></td>
  <td><a href="#{anchor}" class="text-monospace">{_esc(r.path)}</a></td>
  <td class="text-center">{_cell_text(r.text_diff)}</td>
  <td class="text-center">{_cell_links(r.link_issues)}</td>
  <td class="text-center">{_cell_videos(r.video_rows)}</td>
  <td class="text-center">{_cell_images(r.image_compare)}</td>
  <td class="text-center">{stat_bge}</td>
</tr>"""

    # 详细卡片
    detail_cards = ""
    for r in results:
        anchor    = f"r-{r.lang}-{r.path.strip('/').replace('/', '-')}"
        stat_bge  = _STATUS_BADGE.get(r.status, "")

        err_html = ""
        if r.test_error:
            err_html += (
                f'<div class="alert alert-danger py-2 small">'
                f'<strong>A站加载错误：</strong>{_esc(r.test_error)}</div>'
            )
        if r.ref_error:
            err_html += (
                f'<div class="alert alert-warning py-2 small">'
                f'<strong>B站加载错误：</strong>{_esc(r.ref_error)}</div>'
            )

        body_html = ""
        if not r.test_error and not r.ref_error:
            body_html = (
                _section_text(r.text_diff)
                + _section_links(
                    r.link_issues,
                    r.passing_int_paths,
                    r.passing_ext_urls,
                    test_base=_test_base,
                    ref_base=_ref_base,
                    passing_int_labels=getattr(r, "passing_int_labels", {}),
                    passing_ext_labels=getattr(r, "passing_ext_labels", {}),
                )
                + _section_videos(r.video_rows)
                + _section_images(r.image_compare, r.test_screenshot, r.ref_screenshot)
                + _section_responsive(getattr(r, "responsive_screenshots", []))
            )

        detail_cards += f"""
<div class="card result-card mb-4" id="{anchor}">
  <div class="card-header d-flex align-items-center justify-content-between py-2">
    <span>
      <strong>{_esc(r.lang.upper())}</strong>
      <code class="ms-2">{_esc(r.path)}</code>
    </span>
    {stat_bge}
  </div>
  <div class="card-body pb-2">
    <div class="small text-muted mb-3">
      A站：{_link(r.test_url)}
      &emsp;B站：{_link(r.ref_url)}
    </div>
    {err_html}
    {body_html}
  </div>
</div>"""

    return _HTML_TEMPLATE.format(
        now=now,
        test_site=_esc(test_site),
        ref_site=_esc(ref_site),
        total=total,
        passed=passed,
        failed=failed,
        errors=errors,
        summary_rows=summary_rows,
        detail_cards=detail_cards,
    )


# ── HTML 模板 ────────────────────────────────────────────────

_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>页面比对报告 — {now}</title>
<link rel="stylesheet"
  href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css"
  integrity="sha384-QWTKZyjpPEjISv5WaRU9OFeRpok6YctnYmDr5pNlyT2bRjXh0JMhjY6hW+ALEwIH"
  crossorigin="anonymous">
<style>
  body {{ font-size: 14px; background: #f5f6fa; }}
  .result-card {{ border-left: 4px solid #dee2e6; }}
  .result-card[data-status="pass"]  {{ border-left-color: #198754; }}
  .result-card[data-status="fail"]  {{ border-left-color: #dc3545; }}
  .result-card[data-status="error"] {{ border-left-color: #ffc107; }}
  .check-block {{
    background: #fff;
    border: 1px solid #e9ecef;
    border-radius: 6px;
    padding: .75rem 1rem;
    margin-bottom: .75rem;
  }}
  .check-block h6 {{ margin-bottom: .4rem; }}
  .diff-viewer {{
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: 12px;
    max-height: 420px;
    overflow-y: auto;
    border: 1px solid #dee2e6;
    border-radius: 4px;
    padding: 6px 8px;
    background: #fafafa;
  }}
  .diff-add {{ background: #d4edda; color: #155724; white-space: pre-wrap; }}
  .diff-del {{ background: #f8d7da; color: #721c24; white-space: pre-wrap; }}
  .diff-eq  {{ color: #868e96; white-space: pre-wrap; }}
  .diff-move {{ background: #fff3cd; color: #856404; white-space: pre-wrap; }}
  .diff-move-ref {{ background: #ffeeba; color: #856404; white-space: pre-wrap; opacity:.7; }}
  .diff-skip {{ padding: 2px 4px; font-style: italic; }}
  .diff-add-label   {{ color: #155724; font-weight: 600; }}
  .diff-del-label   {{ color: #721c24; font-weight: 600; }}
  .diff-move-label  {{ color: #856404; font-weight: 600; }}
  details summary {{ cursor: pointer; user-select: none; }}
  details summary:hover {{ opacity: .75; }}
  code {{ font-size: 12px; }}
  .sticky-header {{ position: sticky; top: 0; z-index: 1000;
    background: #fff; box-shadow: 0 2px 6px rgba(0,0,0,.08); }}
  /* 截图灯箱（原生 dialog，无需 Bootstrap JS，离线可用） */
  .ss-thumb {{ transition: box-shadow .15s; cursor: zoom-in; }}
  .ss-thumb:hover {{ box-shadow: 0 0 0 3px #0d6efd55; }}
  #lb-modal {{
    border: none; border-radius: .5rem; padding: 0;
    background: #1a1a2e; max-width: 96vw; width: auto;
    box-shadow: 0 8px 40px rgba(0,0,0,.7);
  }}
  #lb-modal::backdrop {{ background: rgba(0,0,0,.75); }}
  #lb-header {{
    display: flex; align-items: center; justify-content: space-between;
    padding: .4rem .75rem; background: #212529; border-radius: .5rem .5rem 0 0;
  }}
  #lb-body {{
    overflow: auto; max-height: 84vh; text-align: center;
    background: #111; padding: .5rem;
  }}
  #lb-img {{
    max-width: 100%; display: block; margin: 0 auto;
    cursor: grab; transform-origin: center center; transition: transform .1s;
  }}
  #lb-img.zoomed {{ cursor: zoom-out; }}
  #lb-toolbar {{
    display: flex; align-items: center; gap: .5rem;
    padding: .4rem .75rem; background: #212529;
    border-radius: 0 0 .5rem .5rem;
  }}
  #lb-toolbar button, #lb-toolbar a {{
    color: #fff; background: transparent; border: 1px solid #6c757d;
    border-radius: .25rem; padding: .2rem .55rem; font-size: 13px;
    text-decoration: none; cursor: pointer;
  }}
  #lb-toolbar button:hover, #lb-toolbar a:hover {{ background: #495057; }}
  #lb-label {{ color: #ced4da; font-size: 13px; }}
  #lb-zoom-val {{ color: #adb5bd; font-size: 12px; min-width: 3em; text-align:center; }}
</style>
</head>
<body>
<div class="sticky-header px-4 py-2 mb-4">
  <div class="d-flex align-items-center flex-wrap gap-3">
    <span class="h5 mb-0 fw-bold">🔍 页面比对报告</span>
    <span class="text-muted small">生成时间：{now}</span>
    <span class="ms-auto d-flex gap-2">
      {_badge_tpl("通过 {passed}", "success")}
      {_badge_tpl("失败 {failed}", "danger")}
      {_badge_tpl("错误 {errors}", "warning text-dark")}
      {_badge_tpl("共 {total}", "secondary")}
    </span>
  </div>
  <div class="d-flex gap-4 mt-1 small">
    <span>
      <span class="text-muted">A站（被测）：</span>
      <a href="{test_site}" target="_blank">{test_site}</a>
    </span>
    <span>
      <span class="text-muted">B站（参考）：</span>
      <a href="{ref_site}" target="_blank">{ref_site}</a>
    </span>
  </div>
</div>

<div class="container-fluid px-4">

  <!-- 汇总表 -->
  <div class="card mb-4">
    <div class="card-header fw-semibold">📊 总览</div>
    <div class="card-body p-0">
      <div class="table-responsive">
      <table class="table table-hover table-bordered align-middle mb-0">
        <thead class="table-light">
          <tr>
            <th>语言</th><th>路径</th>
            <th class="text-center">文本</th>
            <th class="text-center">链接</th>
            <th class="text-center">视频</th>
            <th class="text-center">视觉截图</th>
            <th class="text-center">总体</th>
          </tr>
        </thead>
        <tbody>{summary_rows}</tbody>
      </table>
      </div>
    </div>
  </div>

  <!-- 详细结果 -->
  <h2 class="h6 fw-semibold mb-3 text-muted text-uppercase">详细结果</h2>
  {detail_cards}

</div>

<!-- ── 截图灯箱（原生 dialog，无需 Bootstrap JS） ─────────── -->
<dialog id="lb-modal">
  <div id="lb-header">
    <span id="lb-label" style="color:#ced4da;font-size:13px;font-weight:600"></span>
    <button id="lb-close" title="关闭 (Esc)"
            style="color:#fff;background:transparent;border:1px solid #6c757d;
                   border-radius:.25rem;padding:.2rem .6rem;font-size:14px;cursor:pointer">✕</button>
  </div>
  <div id="lb-body">
    <img id="lb-img" src="" alt="截图预览">
  </div>
  <div id="lb-toolbar">
    <button id="lb-zoom-out" title="缩小">－</button>
    <span id="lb-zoom-val">100%</span>
    <button id="lb-zoom-in"  title="放大">＋</button>
    <button id="lb-zoom-fit" title="适应窗口">适应</button>
    <button id="lb-zoom-orig" title="原始大小">1:1</button>
    <a id="lb-download" download="" title="保存图片">⬇ 保存</a>
  </div>
</dialog>

<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"
  integrity="sha384-YvpcrYf0tY3lHB60NNkmXc4s9bIOgUxi8T/jzmHIDO3TYn1oBer2cpRjQ9gqk7b5"
  crossorigin="anonymous"></script>
<script>
(function () {{
  var dlg     = document.getElementById('lb-modal');
  var lbImg   = document.getElementById('lb-img');
  var lbLabel = document.getElementById('lb-label');
  var lbDl    = document.getElementById('lb-download');
  var lbZoomVal = document.getElementById('lb-zoom-val');
  var scale   = 1;

  function setScale(s) {{
    scale = Math.min(Math.max(s, 0.1), 8);
    lbImg.style.transform = 'scale(' + scale.toFixed(2) + ')';
    lbZoomVal.textContent = Math.round(scale * 100) + '%';
    lbImg.classList.toggle('zoomed', scale > 1);
  }}

  function openLightbox(src, label, filename) {{
    lbImg.src = src;
    lbLabel.textContent = label;
    lbDl.href     = src;
    lbDl.download = filename;
    setScale(1);
    dlg.showModal();
  }}

  function closeLightbox() {{
    dlg.close();
    lbImg.src = '';
    setScale(1);
  }}

  // 点击缩略图打开灯箱
  document.addEventListener('click', function (e) {{
    var thumb = e.target.closest('.ss-thumb');
    if (!thumb) return;
    openLightbox(
      thumb.src,
      thumb.dataset.label    || '截图',
      thumb.dataset.filename || 'screenshot.png'
    );
  }});

  // 关闭按钮
  document.getElementById('lb-close').addEventListener('click', closeLightbox);

  // 点击背景（backdrop）关闭
  dlg.addEventListener('click', function (e) {{
    if (e.target === dlg) closeLightbox();
  }});

  // Esc 键（dialog 原生支持，监听 close 事件还原状态）
  dlg.addEventListener('close', function () {{
    lbImg.src = '';
    setScale(1);
  }});

  // 滚轮缩放
  document.getElementById('lb-body').addEventListener('wheel', function (e) {{
    e.preventDefault();
    setScale(scale * (e.deltaY < 0 ? 1.12 : 0.9));
  }}, {{ passive: false }});

  // 工具栏按钮
  document.getElementById('lb-zoom-in').addEventListener('click',   function () {{ setScale(scale * 1.25); }});
  document.getElementById('lb-zoom-out').addEventListener('click',  function () {{ setScale(scale * 0.8);  }});
  document.getElementById('lb-zoom-fit').addEventListener('click',  function () {{ setScale(1); }});
  document.getElementById('lb-zoom-orig').addEventListener('click', function () {{
    var nw = lbImg.naturalWidth;
    var cw = document.getElementById('lb-body').clientWidth;
    setScale(nw > 0 ? nw / cw : 1);
  }});

  // 点击图片本身切换放大/适应
  lbImg.addEventListener('click', function () {{
    setScale(scale > 1.05 ? 1 : 2);
  }});
}})();
</script>
</body>
</html>
"""

# 模板中的 badge 占位（避免与 .format() 冲突，单独渲染后替换）
_HTML_TEMPLATE = _HTML_TEMPLATE.replace(
    "{_badge_tpl(\"通过 {passed}\", \"success\")}",
    '<span class="badge bg-success fs-6">通过 {passed}</span>',
).replace(
    "{_badge_tpl(\"失败 {failed}\", \"danger\")}",
    '<span class="badge bg-danger fs-6">失败 {failed}</span>',
).replace(
    "{_badge_tpl(\"错误 {errors}\", \"warning text-dark\")}",
    '<span class="badge bg-warning text-dark fs-6">错误 {errors}</span>',
).replace(
    "{_badge_tpl(\"共 {total}\", \"secondary\")}",
    '<span class="badge bg-secondary fs-6">共 {total}</span>',
)
