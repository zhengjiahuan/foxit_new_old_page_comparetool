# 页面比对工具

自动比对 **A站（新项目/Staging）** 与 **B站（旧项目/Production）** 同路径页面的内容一致性。

| 站点 | 地址 | 说明 |
|------|------|------|
| A站（被测） | `https://www-test2.foxitsoftware.com` | 新前后端分离项目 |
| B站（参考） | `https://www.foxit.com` | 旧 HTML 项目，以此为准 |

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. 运行比对

```bash
# 全量运行（所有路径 × 所有语言）
python main.py

# 只跑单条路径
python main.py --path /pdf-editor/mobile/

# 只跑指定语言
python main.py --lang en,es,de

# 组合使用
python main.py --path /pdf-editor/mobile/ --lang en,es --output result.html

#对于地址不同的时候，举例以下地址
python main.py --path "/support/security-bulletins-oem/::/support/security-bulletins-oem.html" --lang en --output en-security-bulletins-oem-version1.html

# 调试模式（显示浏览器窗口）
python main.py --lang en --no-headless
```

### 3. 查看报告

运行结束后打开生成的 `report.html`（默认路径），用浏览器查看。

---

## 配置说明（config.py）

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `TEST_SITE` | `https://www-test2.foxitsoftware.com` | A站地址，切换环境时修改 |
| `REF_SITE` | `https://www.foxit.com` | B站参考地址，一般不改 |
| `COMPARE_PATHS` | `["/pdf-editor/mobile/"]` | 待比对路径列表，可添加多条 |
| `LANGUAGES` | `en/es/pt/de/it/nl/fr` | 多语言前缀映射，按需增减 |
| `PAGE_LOAD_TIMEOUT` | `60000`ms | 页面加载超时 |
| `WAIT_AFTER_LOAD` | `3000`ms | load 事件后额外等待时间，供 JS 框架完成渲染 |
| `VIEWPORT_WIDTH` | `1280` | 浏览器视口宽度（px） |
| `VIEWPORT_HEIGHT` | `900` | 浏览器视口高度（px） |
| `HEADLESS` | `True` | `True`=后台运行，`False`=显示浏览器窗口 |
| `IMAGE_DIFF_THRESHOLD` | `5.0` | 截图差异告警阈值（%） |
| `HTTP_CHECK_TIMEOUT` | `10`s | 视频 URL 可访问性检查超时 |

---

## 比对维度详解

### 检测范围

工具只对 `<main>` 内的**正文区域**进行比对，以下内容**不参与检测**：

- `<main>` 内的 `<header>`（页内固定导航栏）
- 页面级 `<header>`、`<footer>`、`<nav>`
- CSS / JS 资源、页面性能

### 文本

- 提取 `<main>` 正文全部可见文本，归一化空白后逐行比对。
- 区分两种差异类型：
  - **内容差异**：某行在 B站有，A站无（红/绿高亮显示）
  - **顺序差异**：内容完全相同但排列顺序不一致（橙色 ↕ 标记）

### 链接（`<main>` 正文内所有 `<a href>`）

| 类型 | 规则 |
|------|------|
| 站内链 | 只比较**路径**，域名不计；但 A站站内链若含 B站域名则报错 |
| 外链 | 完整 URL 需完全一致 |

### 视频

支持多种嵌入方式的自动识别：

| 方式 | 说明 |
|------|------|
| `<iframe src>` | 标准嵌入（YouTube / Vimeo 等） |
| `<video>` / `<source>` | 原生视频元素，含 `currentSrc`（JS 动态加载） |
| Wistia async embed | `class="wistia_async_[id]"` 形式的 div 容器 |
| `data-*` 属性 | `data-video-id`、`data-wistia-id`、`data-vimeo-id`、`data-youtube-id` 等 |
| URL 特征扫描 | 自动识别 Brightcove、Vidyard、Vimeo、YouTube 嵌入链接 |

比对逻辑：提取 YouTube / Vimeo 视频 ID 进行精确匹配；并对 A站视频 URL 执行 HTTP 可访问性检查。

> ⚠️ YouTube embed URL 返回 200 不保证视频可正常播放（私有/删除视频同样返回 200），建议人工复核。

### 格式化文本（加粗 / 高亮）

- 检测 `<strong>`、`<b>`、`<mark>` 语义标签及 CSS 计算样式。
- B站有而 A站无 → **错误**；A站有而 B站无 → **警告**。

### 截图视觉比对

- 对 `<main>` 正文区域截图，通过 Pillow **像素差**判断视觉外观是否一致。
- 图片 URL **不作比较**（A/B站可托管在不同 CDN）。
- 报告中并排展示两站截图，供人工核查。

---

## 页面加载策略

每个页面提取前依次执行以下步骤，确保内容完整、截图准确：

1. `goto` + `wait_until="load"` 等待资源加载完毕
2. 额外等待 `WAIT_AFTER_LOAD` 毫秒，供 JS 框架完成初次渲染
3. **自动处理 Cookie 弹窗**：优先识别 OneTrust（Foxit 使用）、Cookiebot，再尝试通用文本匹配，点击拒绝按钮后继续
4. **全页滚动触发懒加载**：以视口高度为步长逐步向下滚动，动态跟踪页面增高，等待所有 `<img>` 的 `complete` 属性为 `true`
5. 滚回顶部并稳定后，开始提取内容与截图

---

## 常见问题

**Q: 运行报 `未找到 <main> 元素`？**  
A: 该页面没有 `<main>` 标签，请检查页面 HTML 结构，或在 `extractor.py` 中修改定位选择器。

**Q: 截图比对总是显示差异？**  
A: 可能原因：动态广告、轮播动画、A/B Test 内容。可适当调高 `IMAGE_DIFF_THRESHOLD`，或人工比对并排截图。

**Q: 报告说没找到视频，但页面明明有视频？**  
A: 部分播放器（如 Wistia）是懒加载的，工具已支持通过 `data-*` 属性和 class 特征扫描。若仍未检测到，请打开浏览器开发者工具查看视频容器的实际 HTML 属性，并在 `extractor.py` 的 `dataAttrMap` 中补充对应属性名。

**Q: 如何添加新语言？**  
A: 在 `config.py` 的 `LANGUAGES` 字典中添加，例如 `"ja": "ja"`。

**Q: 如何一次比对多条路径？**  
A: 在 `config.py` 的 `COMPARE_PATHS` 列表中添加，或运行时用逗号分隔：`--path /p1/,/p2/`。

**Q: 运行时间很长怎么办？**  
A: 每个页面会经历完整加载 + 滚动 + 提取，单页约需 15～30 秒。可通过 `--path` / `--lang` 缩小范围，或适当降低 `WAIT_AFTER_LOAD`。

---

## 文件结构

```
new_old_page_comparetool/
├── config.py        ← 修改这里切换环境/路径/语言/阈值
├── extractor.py     ← Playwright 页面提取（含 Cookie 处理、懒加载滚动）
├── comparator.py    ← 文本/链接/视频/格式化/截图比对逻辑
├── reporter.py      ← 生成 HTML 报告
├── main.py          ← 入口，CLI 参数解析与主流程
├── requirements.txt
└── report.html      ← 运行后生成
```
