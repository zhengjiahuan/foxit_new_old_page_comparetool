"""
页面比对工具 — 配置文件
修改此文件来切换环境、路径、语言范围。
"""

# ── 站点配置 ────────────────────────────────────────────────
# 被测站点（A站：新项目 / Staging）
#TEST_SITE = "https://www-test2.foxitsoftware.com"
TEST_SITE = "https://developers-test.foxitsoftware.com"
# 参考站点（B站：旧 HTML 项目 / Production，以此为准）
#REF_SITE = "https://www.foxit.com"
#REF_SITE = "http://192.168.1.3:8090"

REF_SITE = "https://developers.foxit.com"

# ── 待比对路径 ───────────────────────────────────────────────
# 可添加多条，每次运行会遍历所有路径 × 所有语言

COMPARE_PATHS = [
    "/pdf-editor/mobile/",                         # 两边路径相同
    ("/pdf-editor/addons/", "/pdf-editor/addons.html"),  # A站 vs B站不同路径
    "/pdf-reader/",
    "/company/ai-assistant-security-privacy/",
    "/company/smart-redact-security-privacy/",
    "/company/ai-user-guidelines/",
    ("/support/security-bulletins-oem/","/support/security-bulletins-oem.html"),
    "document-management-system",
    "/document-management-system/pdf-editor-integration/","/integration/pdf",
    "/document-management-system/esignature-integration/",
   ("/support/security-advisories/","/support/security-advisories.html"),
   ("/product/terms-of-service.html","/product/terms-of-service.html" ),
   "/pdf-editor/cloud/",
   "/pdf-editor/compliance/foxit-phantompdf-reader-accessibility-conformance-v10/",
   ("/pdf-editor/compliance/foxit-phantompdf-reader-accessibility-conformance/","/pdf-editor/compliance/foxit-phantompdf-reader-accessibility-conformance.html"),
   "/products/web",
   "/products/windows",
   "/products/mac",
   "/products/linux",
   "/products/ios",
   "/products/android",
   "/products/pdf-conversion-sdk",
   "/products/pdf-activex-sdk",
   "/products/pdf-sdk",
   "/resources/latest-release",
   
]

# ── 多语言前缀 ───────────────────────────────────────────────
# key = 语言代码（仅用于显示）；value = URL 路径前缀（EN 为空）
LANGUAGES: dict[str, str] = {
    "en": "",
    "es": "es",
    "pt": "pt",
    "de": "de",
    "it": "it",
    "nl": "nl",
    "fr": "fr",
}

# ── Playwright 配置 ──────────────────────────────────────────
PAGE_LOAD_TIMEOUT = 90_000   # 页面加载超时（毫秒）；使用 domcontentloaded，一般远不到此值
WAIT_AFTER_LOAD   = 5_000    # DOM 就绪后额外等待时间（毫秒），让 JS 框架完成初次渲染
VIEWPORT_WIDTH    = 1280
VIEWPORT_HEIGHT   = 900
HEADLESS          = False     # False = 显示浏览器窗口（调试用）；True

# ── A站响应式截图断点 ─────────────────────────────────────────
# 每项 {"label": 显示名称, "width": 视口宽度(px), "height": 视口高度(px)}
# 设为空列表 [] 可关闭此功能
 #   {"label": "小屏 1000px", "width": 1000, "height": 900},
 #   {"label": "大屏 1920px", "width": 1920, "height": 900},
RESPONSIVE_VIEWPORTS: list[dict] = []

# ── 比对阈值 ─────────────────────────────────────────────────
# 截图像素差异超过此百分比则标记为"存在显著差异"
IMAGE_DIFF_THRESHOLD = 5.0

# HTTP 可访问性检查超时（秒）
HTTP_CHECK_TIMEOUT = 10

# ── 输出配置 ─────────────────────────────────────────────────
REPORT_PATH = "report.html"
