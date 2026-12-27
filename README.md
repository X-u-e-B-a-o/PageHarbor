<p align="center"><img src="pageharbor/ui/mark.svg" width="74" alt="PageHarbor"></p>
<h1 align="center">PageHarbor</h1>
<p align="center">把公开网页保存为离线文档和图库。</p>
<p align="center">Archive public web pages and image galleries as local HTML and Markdown.</p>
<p align="center"><a href="https://github.com/X-u-e-B-a-o/PageHarbor/releases/latest">下载 Mac 版</a> · <a href="#从源码运行">从源码运行</a> · <a href="LICENSE">MIT License</a></p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dark.png">
  <img src="docs/preview.png" alt="PageHarbor 桌面界面，支持粘贴网页地址、选择页数和保存内容">
</picture>

## 快速开始

1. 在 [Releases](https://github.com/X-u-e-B-a-o/PageHarbor/releases/latest) 下载文件名以 `macOS-arm64.zip` 结尾的压缩包。解压后打开 `PageHarbor.app`，适用于 Apple 芯片 Mac，无需另外安装 Python。
2. 在 **网页地址** 粘贴你有权保存的公开网址，也可以拖入链接或点 **粘贴**。可以用 [Quotes to Scrape](https://quotes.toscrape.com/) 试抓 2 页，选择 **仅正文**。
3. **抓取页数** 包含起始页，填 1 只处理当前页。设置多页时，默认优先查找“下一页”，随后按发现顺序访问同一主机的其他链接。只想保存连续章节时，改选 **只跟随“下一页”**。
4. 确认保存位置，点击 **开始归档**。完成后点击 **打开文档** 阅读，或点击 **显示文件夹** 查看文件。需要 PDF 时，可用浏览器的打印功能存为 PDF。

预编译版使用本地临时签名，未经 Apple 公证。若系统阻止打开，可以审阅源码后按下方步骤运行。已在 Apple 芯片的 macOS 26.2 上试用。

## 日常操作

- **最近归档** 从当前保存位置列出最近的 30 个归档。输入标题或域名查找，点标题可离线打开，点文件夹图标可定位原文件。程序按需读取本地文件，不另建浏览记录数据库。
- **深浅色** 启动时跟随系统，点击工具栏的月亮或太阳可切换当前窗口的外观。
- **快捷键** 在 Mac 上按 `⌘L` 选中网址栏，按 `⌘↵` 开始归档。在 Windows 和 Linux 上用 `Ctrl` 替代 `⌘`。
- **粘贴** 只在点击时读取剪贴板，不在后台监视剪贴板，也不会自动发起网络请求。

## 怎么选择保存模式

| 模式 | 适合的内容 | 保存方式 |
| --- | --- | --- |
| 智能归档 | 教程、文章、带图列表 | 保留正文、表格、链接和插图。图片密集的页面自动排成图库 |
| 仅正文 | 笔记、参考资料 | 提取文字和链接，省去图片下载 |
| 仅图片 | 画廊、相册、图片直链 | 识别常见懒加载地址、缩略图大图链接、srcset 和部分背景图，生成可点击的图库 |

图片以网站提供的候选地址为准，优先尝试较大的版本。支持常见 JPEG、PNG、WebP、GIF、AVIF 和 BMP 图片。相同内容的图片只保存一份。自动模式会过滤小图标。视频和音频不会写入归档。

## 保存的文件

默认位置是 `~/Downloads/PageHarbor`。每个任务创建独立的“域名_日期_时间”文件夹。

```text
example.org_20261227_153000/
├── index.html       离线阅读入口，含目录、页内跳转和来源链接
├── archive.md       可编辑的 Markdown 文档
├── images/          本地图片，有图片时才创建
└── manifest.json    来源网址、保存时间、图片信息、跳过原因
```

HTML 和 Markdown 通过相对路径引用图片。移动时请保留整个文件夹。未保存的外部链接和原文链接仍需要联网。归档包含来源网址及查询参数，分享前请检查是否有私人信息。

## 访问规则和局限

- 只处理你有权访问和保存的公开内容。请遵守网站条款、版权和隐私要求。程序无法替你判断所有使用许可。
- 支持默认端口的 HTTP 和 HTTPS 公网地址。页面跟随范围限于起始跳转后的主机及其 www 别名。图片可来自独立图床。每个来源都会检查 `robots.txt`，每个主机的请求至少间隔 1 秒。规则不可确认时跳过，收到 HTTP 429 后停止向该来源请求。
- 尊重 `noarchive`、`nofollow`、`noimageindex` 等指令。缺少 `robots.txt`（404 或 410）时仍会检查网页声明。[RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html) 说明了抓取规则的用途。
- 程序识别到验证页或部分需要脚本加载的空页面时会暂停。点击 **打开网页**，在独立窗口中手动完成验证，待原网址显示正文后返回主窗口，点击 **读取当前页并继续**。不自动解题，不向抓取程序复制浏览器 Cookie。后续页面或受保护的图片可能仍不可用。请勿在验证窗口输入账号密码。
- 不尝试登录、绕过付费墙或规避站点限制。主抓取器不执行网页脚本。无限滚动、画布、复杂单页应用及要求专用浏览器的网站可能提取不全。归档侧重可阅读内容，不保留原站的交互功能。
- 页数是尝试访问的上限，范围为 1–100。链接耗尽、重复或被拒绝时，实际保存数可能更少。每页最多处理 500 个图片候选，每次任务最多 500 张独立图片、1,200 次 HTTP 请求和 512 MiB 响应数据。单页上限 5 MiB，单图上限 20 MiB。
- 归档内容保存在你的设备上，程序没有云端账户或遥测服务。停止任务时会整理已取得的内容，请等结果页出现后再关闭窗口。

## 从源码运行

需要 Python 3.11 或更高版本。推荐使用 Python 3.12。桌面窗口由 pywebview 提供，Windows 需要 WebView2，Linux 需自行配置 GTK/WebKit 或 Qt 后端。其他系统未做实机测试。

在 macOS 终端中依次执行以下命令。每行上方标明用途。

```bash
# 下载项目并进入根目录
git clone https://github.com/X-u-e-B-a-o/PageHarbor.git
cd PageHarbor

# 创建独立环境并安装运行依赖
python3 -m venv .venv
.venv/bin/python -m pip install .

# 打开桌面窗口
.venv/bin/python -m pageharbor
```

在 Windows PowerShell 的项目根目录执行以下命令。

```powershell
# 创建本地 Python 环境
py -3.12 -m venv .venv

# 安装依赖并启动
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m pageharbor
```

## 开发与测试

```bash
# 在项目根目录，以可编辑方式安装开发与打包依赖
.venv/bin/python -m pip install -e '.[dev,build]'

# 运行离线测试，使用模拟网站响应
.venv/bin/python -m unittest discover -s tests -v

# 仅在 macOS 上使用本机架构生成应用和发布包，输出到 dist/
.venv/bin/python scripts/build_macos.py
```

| 文件 | 主要职责 |
| --- | --- |
| `pageharbor/network.py` | 公网地址检查、站点规则、限速、重定向与响应大小 |
| `pageharbor/extract.py` | 正文提取、图片候选、分页识别和 HTML 清理 |
| `pageharbor/crawl.py` | 任务调度、同站链接、暂停、停止与去重 |
| `pageharbor/archive.py` | 本地图片、阅读页面、Markdown 和来源清单 |
| `pageharbor/library.py` | 读取与定位当前保存目录中的本地归档 |
| `pageharbor/desktop.py` 和 `pageharbor/ui/` | 桌面窗口、中文交互和阅读样式 |

## 参与改进

欢迎提交 Issue 或 Pull Request。反馈网站兼容性问题时，请提供可公开测试的网址、所选模式、预期结果和实际现象。请移除 Cookie、令牌及其他私人信息。

[MIT 许可证](LICENSE) 适用于项目代码。网页和图片的使用权由原作者及相应许可决定。
