"""
main.py — 页面比对工具入口

用法示例：
  python main.py                                                # 按 config.py 全量运行
  python main.py --path /pdf-editor/mobile/                    # 只跑指定路径（A/B 相同）
  python main.py --path "/oem/::/oem.html"                     # A/B 路径不同（用 :: 分隔）
  python main.py --lang en,es                                  # 只跑指定语言
  python main.py --path /p1/ --lang en --no-headless           # 显示浏览器窗口
  python main.py --output my_report.html                       # 自定义报告文件名
"""
from __future__ import annotations

import argparse
import io
import sys
import time

# Windows 终端强制 UTF-8，避免打印中文时报 UnicodeEncodeError
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

import config
from comparator import compare_pages, CompareResult
from extractor import extract_page_data, take_responsive_screenshots
from reporter import generate_report


# ── URL 构造 ─────────────────────────────────────────────────

def build_url(base: str, lang_prefix: str, path: str) -> str:
    """
    拼装完整 URL：
      EN  → https://base/path
      ES  → https://base/es/path
    有文件扩展名（如 .html）的路径不加尾部斜杠。
    """
    import os
    base = base.rstrip("/")
    clean = path.strip("/")
    # 有扩展名（如 .html .htm .php）则不加尾部 /
    if os.path.splitext(clean)[1]:
        path = "/" + clean
    else:
        path = "/" + clean + "/"
    if lang_prefix:
        return f"{base}/{lang_prefix.strip('/')}{path}"
    return f"{base}{path}"


def domain_of(url: str) -> str:
    return urlparse(url).netloc


# ── 进度打印 ─────────────────────────────────────────────────

_RESET  = "\033[0m"
_GREEN  = "\033[32m"
_RED    = "\033[31m"
_YELLOW = "\033[33m"
_CYAN   = "\033[36m"
_BOLD   = "\033[1m"

def _status_color(status: str) -> str:
    return {
        "pass":  _GREEN  + "✅ 通过" + _RESET,
        "fail":  _RED    + "❌ 失败" + _RESET,
        "error": _YELLOW + "⚠  错误" + _RESET,
    }.get(status, status)


def _print_progress(lang: str, path: str, stage: str) -> None:
    print(f"  {_CYAN}[{lang.upper():>2}]{_RESET} {path}  — {stage}", flush=True)


def _print_result(result: CompareResult) -> None:
    status_str = _status_color(result.status)
    label = f"{_BOLD}[{result.lang.upper():>2}]{_RESET} {result.path}"
    print(f"  {label}  →  {status_str}", end="")
    if result.failed_checks:
        print(f"  ({', '.join(result.failed_checks)})", end="")
    print()


# ── 主流程 ───────────────────────────────────────────────────

def run(
    paths: list[str],
    langs: dict[str, str],
    test_site: str,
    ref_site: str,
    headless: bool,
    output: str,
) -> list[CompareResult]:

    test_domain = domain_of(test_site)
    ref_domain  = domain_of(ref_site)

    total_tasks = len(paths) * len(langs)
    results: list[CompareResult] = []

    print(f"\n{_BOLD}页面比对工具{_RESET}")
    print(f"  A站（被测）：{test_site}")
    print(f"  B站（参考）：{ref_site}")
    print(f"  路径数：{len(paths)}  |  语言数：{len(langs)}  |  共 {total_tasks} 个任务\n")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        context = browser.new_context(
            viewport={"width": config.VIEWPORT_WIDTH, "height": config.VIEWPORT_HEIGHT},
            ignore_https_errors=True,
        )

        for path in paths:
            # path 可以是字符串（两站相同路径）或二元组 (test_path, ref_path)
            if isinstance(path, (tuple, list)) and len(path) == 2:
                test_path, ref_path = path
                display_path = f"{test_path} :: {ref_path}"
            else:
                test_path = ref_path = str(path)
                display_path = test_path

            for lang, prefix in langs.items():
                test_url = build_url(test_site, prefix, test_path)
                ref_url  = build_url(ref_site,  prefix, ref_path)

                _print_progress(lang, display_path, f"A站 {test_url}")
                t0 = time.time()
                test_page = context.new_page()
                test_data = extract_page_data(
                    test_page, test_url, test_domain,
                    wait_after_load=config.WAIT_AFTER_LOAD,
                    page_timeout=config.PAGE_LOAD_TIMEOUT,
                )
                # A站响应式截图（在已加载的 test_page 上切换视口，避免重新触发人机校验）
                resp_screenshots: list[dict] = []
                if getattr(config, "RESPONSIVE_VIEWPORTS", []):
                    _print_progress(lang, display_path, "A站响应式截图…")
                    try:
                        resp_screenshots = take_responsive_screenshots(
                            test_page,
                            viewports=config.RESPONSIVE_VIEWPORTS,
                        )
                    except Exception:
                        pass

                test_page.close()

                _print_progress(lang, display_path, f"B站 {ref_url}")
                ref_page = context.new_page()
                ref_data = extract_page_data(
                    ref_page, ref_url, ref_domain,
                    wait_after_load=config.WAIT_AFTER_LOAD,
                    page_timeout=config.PAGE_LOAD_TIMEOUT,
                )
                ref_page.close()

                _print_progress(lang, display_path, "比对中…")
                result = compare_pages(
                    test_data=test_data,
                    ref_data=ref_data,
                    test_base=test_domain,
                    ref_base=ref_domain,
                    lang=lang,
                    path=display_path,
                    image_diff_threshold=config.IMAGE_DIFF_THRESHOLD,
                    http_timeout=config.HTTP_CHECK_TIMEOUT,
                )
                result.responsive_screenshots = resp_screenshots
                elapsed = time.time() - t0
                results.append(result)
                _print_result(result)
                print(f"       用时 {elapsed:.1f}s")

        context.close()
        browser.close()

    return results


# ── 报告输出 ─────────────────────────────────────────────────

def save_report(results: list[CompareResult], output: str, test_site: str, ref_site: str) -> None:
    html = generate_report(results, test_site, ref_site)
    out_path = Path(output)
    out_path.write_text(html, encoding="utf-8")
    print(f"\n{_GREEN}报告已生成：{_BOLD}{out_path.resolve()}{_RESET}")


# ── 汇总打印 ─────────────────────────────────────────────────

def print_summary(results: list[CompareResult]) -> None:
    passed = sum(1 for r in results if r.status == "pass")
    failed = sum(1 for r in results if r.status == "fail")
    errors = sum(1 for r in results if r.status == "error")
    total  = len(results)

    print(f"\n{'─'*50}")
    print(f"  总计：{total}  |  {_GREEN}通过：{passed}{_RESET}  |  "
          f"{_RED}失败：{failed}{_RESET}  |  {_YELLOW}错误：{errors}{_RESET}")
    if failed or errors:
        print(f"\n  需关注的条目：")
        for r in results:
            if r.status != "pass":
                print(f"    [{r.lang.upper():>2}] {r.path}  →  {_status_color(r.status)}")
    print(f"{'─'*50}\n")


# ── CLI 解析 ─────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="A站 vs B站 页面内容比对工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--path", dest="paths", metavar="PATH",
        help="指定比对路径（多个用逗号分隔），默认使用 config.py 中的 COMPARE_PATHS",
    )
    parser.add_argument(
        "--lang", dest="langs", metavar="LANG",
        help="指定语言代码（多个用逗号分隔，如 en,es），默认全部语言",
    )
    parser.add_argument(
        "--test-site", default=config.TEST_SITE,
        help=f"A站地址（默认：{config.TEST_SITE}）",
    )
    parser.add_argument(
        "--ref-site", default=config.REF_SITE,
        help=f"B站地址（默认：{config.REF_SITE}）",
    )
    parser.add_argument(
        "--output", "-o", default=config.REPORT_PATH,
        help=f"报告输出文件（默认：{config.REPORT_PATH}）",
    )
    parser.add_argument(
        "--no-headless", action="store_true",
        help="显示浏览器窗口（调试用）",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    # 解析路径
    # 支持两种格式（逗号分隔多条）：
    #   /same/path/           → A/B 使用同一路径
    #   /test/path/::/ref.html → A站用第一个，B站用第二个（:: 分隔）
    if args.paths:
        raw_paths = [p.strip() for p in args.paths.split(",") if p.strip()]
        paths = []
        for p in raw_paths:
            if "::" in p:
                parts = p.split("::", 1)
                paths.append((parts[0].strip(), parts[1].strip()))
            else:
                paths.append(p)
    else:
        paths = config.COMPARE_PATHS

    # 解析语言
    if args.langs:
        requested = {l.strip() for l in args.langs.split(",") if l.strip()}
        langs = {k: v for k, v in config.LANGUAGES.items() if k in requested}
        if not langs:
            print(f"❌ 未找到指定语言：{args.langs}（可用：{', '.join(config.LANGUAGES)}）")
            sys.exit(1)
    else:
        langs = config.LANGUAGES

    headless = not args.no_headless

    results = run(
        paths=paths,
        langs=langs,
        test_site=args.test_site,
        ref_site=args.ref_site,
        headless=headless,
        output=args.output,
    )

    print_summary(results)
    save_report(results, args.output, args.test_site, args.ref_site)

    # 有失败则以非零退出码退出（便于 CI 集成）
    if any(r.status != "pass" for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
