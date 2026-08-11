# 知乎知学堂课程「小节资料」PDF 批量下载器

自动识别课程中**每一节已开播过（有回放）的课**，进入其「小节资料」区域，筛选出所有 PDF 并下载到本地指定目录。

目标课程（默认）：
`https://www.zhihu.com/education/training/course-detail/2040450177237001998`

---

## 一、它是怎么工作的

页面是纯前端渲染的 SPA，DOM 选择器很容易失效。所以本工具**不去点按钮、不解析 HTML**，而是直接调用页面自己在用的数据接口（已从前端 bundle 中逆向确认）：

| 用途 | 接口 |
| --- | --- |
| 课程信息 | `GET /api/education/training/{courseId}/detail_page` |
| **小节目录（含资料列表）** | `GET /api/education/training/{courseId}/video_page/catalog?include=1&limit=50&offset=N&order_by=global_idx` |
| 回放状态交叉校验 | `.../detail_page/catalog/chapter_list` + `.../section_list` → `live_stream_resource.has_replay` |
| **取下载直链** | `GET /api/education/file/{fileId}` → `data.file_url` |

目录接口一次就返回了判断和下载所需的全部字段：

```jsonc
{
  "title": "【需求分析】接到需求，如何以Agent的视角进行分析和结构设计",
  "section_type": "live_stream",
  "section_status": 3,                    // 3 = 已开播（有回放），1 = 未开播
  "meta": { "media": "直播课 · 回放" },
  "can_download_section_file": true,
  "file_list": [
    { "file_name": "xxx.pdf", "file_size": 9702726, "file_id": "…", "file_type": 2 }
  ]
}
```

**「有回放」的判定规则**（三重保险）：
1. 优先用 `has_replay`（来自目录接口的交叉校验）；
2. 否则看 `section_status == 3`；
3. 否则看 `meta.media` 里是否含「回放」。
非直播类小节（点播视频 / 图文）不存在「开播」概念，默认视为可用。

**登录**：用 Playwright 拉起真实 Chromium，持久化用户目录。首次运行扫码登录一次，登录态就保存在 `.zhihu_profile/`，之后可直接 `--headless` 静默跑。所有接口请求都在页面内用 `fetch` 发出，Cookie、Referer、风控头由浏览器天然携带，不需要手工伪造签名。

---

## 二、安装（零基础照抄即可）

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 装浏览器内核（只需一次，约 150MB）
python -m playwright install chromium
```

> 本机已有可用环境：
> `C:\Users\Administrator\.workbuddy\binaries\python\envs\default\Scripts\python.exe`
> 该环境已装好 playwright 与 chromium，可直接用它跑，无需重复安装。

---

## 三、使用

### 第一步：先看看目录（不下载，不需要登录）

```bash
python zhihu_course_pdf.py --no-login --list
```

会打印出每节的回放状态和资料数量，例如：

```
序号   回放    资料    小节标题
1    √     1个    【需求分析】 接到需求，如何以Agent的视角进行分析和结构设计   直播课 · 回放
...
24   ×     -     通过企业服务：智能标书系统…                                直播课 · 08-10 20:00开播
------------------------------------------------------------------------------
已开播（含回放）小节：23 / 42；其中 PDF 资料 21 份
```

### 第二步：正式下载（会弹浏览器让你扫码登录）

```bash
python zhihu_course_pdf.py --out "D:/知乎课程资料"
```

浏览器弹出后，用**购买了该课程的知乎账号**扫码登录，程序检测到登录成功会自动继续。

### 之后再跑：已登录，可静默运行

```bash
python zhihu_course_pdf.py --headless --out "D:/知乎课程资料"
```

已下载的文件会自动跳过，支持随时中断、随时续跑。

---

## 四、全部参数

| 参数 | 说明 |
| --- | --- |
| `--url` | 课程详情页链接（默认已填好目标课程） |
| `--course-id` | 直接指定课程 ID，优先级高于 `--url` |
| `--out` | 保存目录，默认 `./downloads` |
| `--profile` | 浏览器用户数据目录（存登录态），默认 `./.zhihu_profile` |
| `--list` | 只打印目录清单，不下载 |
| `--dry-run` | 走通全流程并解析出下载直链，但不落盘 |
| `--no-login` | 跳过登录，仅预览公开目录（配合 `--list`） |
| `--all-files` | 下载所有类型资料，不限 PDF |
| `--include-unplayed` | 连未开播小节的资料一起下（默认只下有回放的） |
| `--overwrite` | 已存在的文件也重新下载 |
| `--from-index` / `--to-index` | 只处理某段小节，序号从 1 开始，含两端 |
| `--headless` | 无头模式（必须已登录过一次） |
| `--channel` | 用本机浏览器，如 `chrome` / `msedge` |
| `--keep-open` | 跑完不关浏览器，方便观察 |
| `--login-timeout` | 等待扫码登录秒数，默认 300 |
| `--retry` | 接口失败重试次数，默认 3 |
| `--delay` | 每个文件之间间隔秒数，默认 1.0 |
| `--no-cross-check` | 跳过 `has_replay` 交叉校验，更快 |
| `--debug` | 导出原始接口 JSON 到 `_debug/` 便于排查 |

---

## 五、产物

```
downloads/
├── 01_【需求分析】 接到需求，如何以Agent的视角进行分析和结构设计_【需求分析】接到需求….pdf
├── 03_【demo搭建】用vibe coding的方式，构建产品Demo_….pdf
├── …
├── _下载清单.csv     # Excel 可直接打开，含小节序号/标题/回放状态/文件名/结果
└── _下载清单.json
```

文件名格式：`{小节序号两位}_{小节标题}_{原始文件名}.pdf`，已做 Windows 非法字符清洗与重名去重。

---

## 六、常见问题

**Q：提示「无 file_id（未购买或无权限）」**
A：接口只对有课程权限的账号返回 `file_id`。请确认登录的是购课账号；如果刚登录，删掉 `.zhihu_profile` 重新登录一次。

**Q：一份 PDF 都没识别到**
A：加 `--debug` 跑一次，去 `_debug/catalog_raw.json` 看接口原始返回，确认 `file_list` 是否为空。若知乎改了接口结构，改 `fetch_catalog()` 里的字段映射即可。

**Q：登录后仍被判为未登录**
A：程序以 Cookie 中的 `z_c0` 作为登录标志。若知乎调整了 Cookie 名，改 `_logged_in()` 里的判断。

**Q：下载很慢 / 被限速**
A：调大 `--delay`，例如 `--delay 3`。

---

## 七、合规提示

本工具仅用于下载**你自己已购买或已获授权**课程的配套资料，方便离线学习。请勿用于批量抓取、二次分发或任何侵犯版权的用途。
