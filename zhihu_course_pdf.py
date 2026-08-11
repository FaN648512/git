# -*- coding: utf-8 -*-
"""
知乎知学堂「课程小节资料」PDF 批量下载器
========================================

目标页面示例：
    https://www.zhihu.com/education/training/course-detail/2040450177237001998

实现思路（不靠脆弱的 DOM 选择器，直接走页面自身的数据接口）：

1. 用 Playwright 打开真实 Chromium，持久化用户目录 -> 只需扫码登录一次，之后复用。
2. 登录后停留在课程页（同源），用页面内 fetch 调用知乎自己的接口，
   Cookie / Referer / 风控头全部由浏览器天然携带，避免手工签名。
3. 目录接口一次拿到全部信息：
       GET /api/education/training/{courseId}/video_page/catalog
           ?include=1&limit=50&offset=0&order_by=global_idx
   返回每个小节的：
       section_status   3=已开播（可看回放）  1=未开播
       meta.media       "直播课 · 回放" / "直播课 · 09-12 20:00开播"
       file_list[]      小节资料：file_name / file_size / file_id / file_type
       can_download_section_file  是否允许下载（未购课为 false）
4. 交叉校验回放状态（可选）：
       GET /api/education/training/{courseId}/detail_page/catalog/chapter_list
       GET /api/education/training/{courseId}/detail_page/catalog/section_list
           -> live_stream_resource.has_replay
5. 取真实下载直链：
       GET /api/education/file/{fileId}   ->  data.file_url
6. 按 PDF 后缀筛选并下载，文件名带小节序号，支持断点续跑（已存在则跳过）。

用法：
    python zhihu_course_pdf.py --list                     # 只看目录，不下载
    python zhihu_course_pdf.py --dry-run                  # 跑通全链路但不落盘
    python zhihu_course_pdf.py                            # 正式下载
    python zhihu_course_pdf.py --url <课程链接> --out D:/资料

注意：仅用于下载你自己已购买 / 已获授权课程的资料，请勿传播。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sys.exit(
        "未安装 playwright。请先执行：\n"
        "    pip install playwright\n"
        "    python -m playwright install chromium"
    )


# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

DEFAULT_COURSE_URL = (
    "https://www.zhihu.com/education/training/course-detail/2040450177237001998"
)
ORIGIN = "https://www.zhihu.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
# 小节状态：3 = 已开播（有回放）
SECTION_STATUS_REPLAY = 3
WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #

def log(msg: str = "", *, prefix: str = "") -> None:
    print(f"{prefix}{msg}", flush=True)


def parse_course_id(url_or_id: str) -> str:
    """从课程链接里抠出 courseId；如果本来就是纯数字 ID 则原样返回。"""
    s = url_or_id.strip()
    if s.isdigit():
        return s
    m = re.search(r"/(?:course-detail|training-video|training)/(\d{6,})", s)
    if m:
        return m.group(1)
    m = re.search(r"(\d{15,})", s)
    if m:
        return m.group(1)
    raise SystemExit(f"无法从 {url_or_id!r} 中解析出课程 ID，请用 --course-id 手动指定。")


def sanitize(name: str, maxlen: int = 110) -> str:
    """把标题清洗成 Windows / macOS 都能落盘的文件名。"""
    name = re.sub(r"[\\/:*?\"<>|\r\n\t]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    name = re.sub(r"_{2,}", "_", name)
    if name.split(".")[0].upper() in WIN_RESERVED:
        name = "_" + name
    if len(name) > maxlen:
        stem, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 6:
            name = stem[: maxlen - len(ext) - 1] + "." + ext
        else:
            name = name[:maxlen]
    return name or "untitled"


def human_size(n: Optional[int]) -> str:
    if not n:
        return "-"
    units = ["B", "KB", "MB", "GB"]
    f = float(n)
    for u in units:
        if f < 1024 or u == units[-1]:
            return f"{f:.1f}{u}" if u != "B" else f"{int(f)}B"
        f /= 1024
    return f"{f:.1f}GB"


# --------------------------------------------------------------------------- #
# 数据模型
# --------------------------------------------------------------------------- #

@dataclass
class FileItem:
    file_name: str
    file_id: str
    file_size: int = 0
    file_type: int = 0

    @property
    def is_pdf(self) -> bool:
        return self.file_name.lower().strip().endswith(".pdf")


@dataclass
class Section:
    index: int                 # 全局序号，从 0 开始
    section_id: str
    title: str
    section_type: str          # live_stream / video / article ...
    section_status: int        # 直播小节：3=已开播有回放，1=未开播
    media_text: str            # "直播课 · 回放"
    can_download: bool
    files: List[FileItem] = field(default_factory=list)
    has_replay: Optional[bool] = None   # 由 section_list 接口交叉校验得到

    @property
    def is_live(self) -> bool:
        return self.section_type == "live_stream"

    @property
    def played(self) -> bool:
        """是否「已开播过且有回放」。非直播小节（点播/图文）视为始终可用。"""
        if not self.is_live:
            return True
        if self.has_replay is not None:
            return bool(self.has_replay)
        if self.section_status == SECTION_STATUS_REPLAY:
            return True
        return "回放" in (self.media_text or "")

    @property
    def pdfs(self) -> List[FileItem]:
        return [f for f in self.files if f.is_pdf]


# --------------------------------------------------------------------------- #
# 主体
# --------------------------------------------------------------------------- #

class ZhihuCoursePDF:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.course_id = args.course_id or parse_course_id(args.url)
        self.course_url = (
            f"{ORIGIN}/education/training/course-detail/{self.course_id}"
        )
        self.out_dir = Path(args.out).expanduser().resolve()
        self.debug_dir = self.out_dir / "_debug"
        self.course_title = f"course-{self.course_id}"
        self.stats = {"pdf_total": 0, "downloaded": 0, "skipped": 0, "failed": 0}
        self.manifest: List[Dict[str, Any]] = []
        self._page = None
        self._ctx = None

    # ---------------- 浏览器 / 登录 ---------------- #

    def _launch(self, pw):
        profile = Path(self.args.profile).expanduser().resolve()
        profile.mkdir(parents=True, exist_ok=True)
        log(f"[浏览器] 用户数据目录：{profile}")
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            headless=self.args.headless,
            channel=self.args.channel or None,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-default-browser-check",
                "--no-first-run",
            ],
            user_agent=UA,
            viewport={"width": 1440, "height": 900},
            locale="zh-CN",
            accept_downloads=True,
        )
        ctx.set_default_timeout(self.args.timeout * 1000)
        # 轻量反检测：抹掉 navigator.webdriver
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            "window.chrome=window.chrome||{runtime:{}};"
        )
        self._ctx = ctx
        return ctx

    def _logged_in(self) -> bool:
        return any(c["name"] == "z_c0" for c in self._ctx.cookies(ORIGIN))

    def ensure_login(self) -> None:
        page = self._page
        if self.args.no_login:
            log("[登录] --no-login：跳过登录（只能看到公开信息，file_id 会为空）")
            return
        if self._logged_in():
            me = self.api("/api/v4/me", silent=True)
            name = (me or {}).get("name") if isinstance(me, dict) else None
            log(f"[登录] 已是登录状态{f'：{name}' if name else ''}")
            return

        if self.args.headless:
            raise SystemExit(
                "尚未登录，但当前是无头模式。请先去掉 --headless 运行一次完成扫码登录。"
            )

        log("")
        log("=" * 62)
        log("  需要登录：浏览器已打开知乎登录页，请用【购买该课程的账号】扫码/短信登录")
        log("  登录成功后本程序会自动继续，无需手动操作命令行")
        log("=" * 62)
        page.goto(f"{ORIGIN}/signin?next=%2F", wait_until="domcontentloaded")

        deadline = time.time() + self.args.login_timeout
        while time.time() < deadline:
            if self._logged_in():
                log("[登录] 检测到登录成功 ✔")
                time.sleep(1.5)
                return
            time.sleep(2)
        raise SystemExit(f"等待登录超时（{self.args.login_timeout}s），请重试。")

    # ---------------- 接口调用（在页面内 fetch，天然带 Cookie / Referer） ---------------- #

    def api(self, path: str, params: Optional[dict] = None,
            *, silent: bool = False) -> Any:
        url = path if path.startswith("http") else ORIGIN + path
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)

        script = """
        async (u) => {
          try {
            const r = await fetch(u, {
              credentials: 'include',
              headers: {'x-requested-with': 'fetch', 'accept': 'application/json, text/plain, */*'}
            });
            const t = await r.text();
            try { return {status: r.status, json: JSON.parse(t)}; }
            catch (e) { return {status: r.status, raw: t.slice(0, 400)}; }
          } catch (e) { return {status: -1, error: String(e)}; }
        }
        """
        last_err = None
        for attempt in range(1, self.args.retry + 1):
            res = self._page.evaluate(script, url)
            if res.get("status") == 200 and "json" in res:
                return res["json"]
            last_err = res
            if attempt < self.args.retry:
                time.sleep(1.2 * attempt)
        if not silent:
            log(f"  [接口失败] {url}\n            {json.dumps(last_err, ensure_ascii=False)[:300]}")
        return None

    # ---------------- 抓目录 ---------------- #

    def fetch_course_title(self) -> None:
        d = self.api(f"/api/education/training/{self.course_id}/detail_page", silent=True)
        if isinstance(d, dict):
            title = ((d.get("course") or {}).get("title")
                     or (d.get("sku") or {}).get("name"))
            if title:
                self.course_title = title

    def fetch_catalog(self) -> List[Section]:
        """分页拉全部小节，每条已自带 file_list。"""
        sections: List[Section] = []
        offset, limit = 0, 50
        raw_all: List[dict] = []

        while True:
            data = self.api(
                f"/api/education/training/{self.course_id}/video_page/catalog",
                {"include": 1, "limit": limit, "offset": offset,
                 "order_by": "global_idx"},
            )
            if not data:
                break
            body = data.get("data", data) if isinstance(data, dict) else {}
            items = body.get("data") or []
            paging = body.get("paging") or {}
            raw_all.extend(items)

            for it in items:
                files = [
                    FileItem(
                        file_name=(f.get("file_name") or "").strip(),
                        file_id=(f.get("file_id") or "").strip(),
                        file_size=int(f.get("file_size") or 0),
                        file_type=int(f.get("file_type") or 0),
                    )
                    for f in (it.get("file_list") or [])
                ]
                sections.append(Section(
                    index=int((it.get("index") or {}).get("global", len(sections))),
                    section_id=str(it.get("id") or ""),
                    title=(it.get("title") or "未命名小节").strip(),
                    section_type=it.get("section_type") or "",
                    section_status=int(it.get("section_status") or 0),
                    media_text=((it.get("meta") or {}).get("media") or ""),
                    can_download=bool(it.get("can_download_section_file")),
                    files=files,
                ))

            total = int(paging.get("totals") or 0)
            offset += limit
            if paging.get("is_end") or not items or (total and offset >= total):
                break
            time.sleep(0.3)

        if self.args.debug and raw_all:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            (self.debug_dir / "catalog_raw.json").write_text(
                json.dumps(raw_all, ensure_ascii=False, indent=2), encoding="utf-8")
            log(f"[调试] 原始目录已存 -> {self.debug_dir / 'catalog_raw.json'}")

        sections.sort(key=lambda s: s.index)
        return sections

    def cross_check_replay(self, sections: List[Section]) -> None:
        """用 detail_page 目录接口的 has_replay 字段交叉校验回放状态。"""
        chapters = self.api(
            f"/api/education/training/{self.course_id}/detail_page/catalog/chapter_list",
            silent=True)
        types = self.api(
            f"/api/education/training/{self.course_id}/detail_page/catalog/section_type",
            silent=True)
        if not isinstance(chapters, list) or not isinstance(types, list):
            return

        replay_map: Dict[str, bool] = {}
        for ch in chapters:
            for ty in types:
                offset = 0
                while True:
                    res = self.api(
                        f"/api/education/training/{self.course_id}"
                        f"/detail_page/catalog/section_list",
                        {"chapter_id": ch.get("id"),
                         "section_type": ty.get("value"),
                         "offset": offset, "limit": 50},
                        silent=True)
                    lst = (res or {}).get("section_list") or []
                    for s in lst:
                        lsr = s.get("live_stream_resource") or {}
                        if "has_replay" in lsr:
                            replay_map[str(s.get("id"))] = bool(lsr.get("has_replay"))
                    if len(lst) < 50:
                        break
                    offset += 50
                    time.sleep(0.2)

        hit = 0
        for sec in sections:
            if sec.section_id in replay_map:
                sec.has_replay = replay_map[sec.section_id]
                hit += 1
        if hit:
            log(f"[校验] 已用 has_replay 字段校准 {hit} 个小节的回放状态")

    # ---------------- 下载 ---------------- #

    def resolve_file_url(self, file_id: str) -> Optional[str]:
        res = self.api(f"/api/education/file/{file_id}")
        if not isinstance(res, dict):
            return None
        if res.get("errcode") not in (0, None):
            log(f"  [接口返回错误] {res.get('errmsg')}")
            return None
        data = res.get("data") or res
        return data.get("file_url") or data.get("url")

    def download(self, url: str, dest: Path) -> bool:
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            resp = self._ctx.request.get(url, timeout=self.args.timeout * 1000)
            if resp.status != 200:
                log(f"  [下载失败] HTTP {resp.status}")
                return False
            body = resp.body()
            if len(body) < 1024:
                log(f"  [下载失败] 内容过小（{len(body)} 字节），可能是错误页")
                return False
            tmp.write_bytes(body)
            tmp.replace(dest)
            return True
        except Exception as e:  # noqa: BLE001
            log(f"  [下载异常] {type(e).__name__}: {e}")
            return False
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    # ---------------- 主流程 ---------------- #

    def run(self) -> None:
        with sync_playwright() as pw:
            ctx = self._launch(pw)
            self._page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                self._page.goto(self.course_url, wait_until="domcontentloaded")
                self.ensure_login()
                # 登录后回到课程页，保证后续 fetch 是同源 + 正确 Referer
                self._page.goto(self.course_url, wait_until="domcontentloaded")
                self._page.wait_for_timeout(1200)

                self.fetch_course_title()
                log(f"\n[课程] {self.course_title}  (id={self.course_id})")

                sections = self.fetch_catalog()
                if not sections:
                    raise SystemExit("没有取到任何小节，可能是课程 ID 有误或接口已变更（可加 --debug 排查）。")
                log(f"[目录] 共 {len(sections)} 个小节")

                if not self.args.no_cross_check:
                    self.cross_check_replay(sections)

                self.report(sections)
                if self.args.list_only:
                    return

                targets = self.pick_targets(sections)
                if not targets:
                    log("\n没有符合条件的 PDF 可下载。")
                    return
                self.download_all(targets)
                self.write_manifest()
                self.summary()
            finally:
                if not self.args.keep_open:
                    try:
                        ctx.close()
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    log("\n[提示] --keep-open 已开启，浏览器保持打开，按 Ctrl+C 结束。")
                    try:
                        while True:
                            time.sleep(1)
                    except KeyboardInterrupt:
                        ctx.close()

    def report(self, sections: List[Section]) -> None:
        log("")
        log(f"{'序号':<5}{'回放':<6}{'资料':<6}小节标题")
        log("-" * 78)
        for s in sections:
            flag = "√" if s.played else "×"
            npdf = len(s.pdfs)
            mark = f"{npdf}个" if npdf else ("-" if not s.files else f"{len(s.files)}非PDF")
            log(f"{s.index + 1:<5}{flag:<6}{mark:<6}{s.title[:44]}   {s.media_text}")
        played = [s for s in sections if s.played]
        pdfs = sum(len(s.pdfs) for s in played)
        log("-" * 78)
        log(f"已开播（含回放）小节：{len(played)} / {len(sections)}；其中 PDF 资料 {pdfs} 份")
        no_id = sum(1 for s in played for f in s.pdfs if not f.file_id)
        if no_id:
            log(f"[警告] 有 {no_id} 份 PDF 拿不到 file_id —— 通常表示当前账号未购买/无该课程权限。")

    def pick_targets(self, sections: List[Section]) -> List[tuple]:
        targets = []
        for s in sections:
            if not self.args.include_unplayed and not s.played:
                continue
            if self.args.from_index and s.index + 1 < self.args.from_index:
                continue
            if self.args.to_index and s.index + 1 > self.args.to_index:
                continue
            files = s.files if self.args.all_files else s.pdfs
            for f in files:
                targets.append((s, f))
        self.stats["pdf_total"] = len(targets)
        return targets

    def download_all(self, targets: List[tuple]) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        log(f"\n[输出] {self.out_dir}")
        log(f"[任务] 待处理 {len(targets)} 个文件\n")

        used: set[str] = set()
        for i, (sec, f) in enumerate(targets, 1):
            base = sanitize(f"{sec.index + 1:02d}_{sec.title}_{f.file_name}")
            if not base.lower().endswith(".pdf") and f.is_pdf:
                base += ".pdf"
            stem, dot, ext = base.rpartition(".")
            k, cand = 2, base
            while cand.lower() in used:
                cand = f"{stem}({k}).{ext}" if dot else f"{base}({k})"
                k += 1
            used.add(cand.lower())
            dest = self.out_dir / cand

            head = f"[{i}/{len(targets)}] 第{sec.index + 1}节 · {f.file_name}  ({human_size(f.file_size)})"
            log(head)

            rec = {
                "小节序号": sec.index + 1,
                "小节标题": sec.title,
                "小节ID": sec.section_id,
                "回放状态": "有回放" if sec.played else "未开播",
                "文件名": f.file_name,
                "文件大小": f.file_size,
                "保存文件": cand,
                "结果": "",
            }

            if dest.exists() and not self.args.overwrite:
                log("  已存在，跳过")
                self.stats["skipped"] += 1
                rec["结果"] = "已存在跳过"
                self.manifest.append(rec)
                continue

            if not f.file_id:
                log("  无 file_id（未购买或无权限），跳过")
                self.stats["failed"] += 1
                rec["结果"] = "无权限/无file_id"
                self.manifest.append(rec)
                continue

            if not sec.can_download:
                log("  该小节标记为不可下载资料，仍尝试请求…")

            if self.args.dry_run:
                url = self.resolve_file_url(f.file_id)
                log(f"  [演练] 直链：{(url or '获取失败')[:110]}")
                rec["结果"] = "演练-已取直链" if url else "演练-取直链失败"
                rec["直链"] = url or ""
                self.manifest.append(rec)
                time.sleep(self.args.delay)
                continue

            url = self.resolve_file_url(f.file_id)
            if not url:
                log("  取下载直链失败")
                self.stats["failed"] += 1
                rec["结果"] = "取直链失败"
                self.manifest.append(rec)
                continue

            ok = self.download(url, dest)
            if ok:
                log(f"  ✔ 已保存 -> {cand}  ({human_size(dest.stat().st_size)})")
                self.stats["downloaded"] += 1
                rec["结果"] = "成功"
            else:
                self.stats["failed"] += 1
                rec["结果"] = "下载失败"
            self.manifest.append(rec)
            time.sleep(self.args.delay)

    def write_manifest(self) -> None:
        if not self.manifest:
            return
        import csv
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / "_下载清单.json").write_text(
            json.dumps({"course": self.course_title,
                        "course_id": self.course_id,
                        "items": self.manifest},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        keys = list(self.manifest[0].keys())
        with (self.out_dir / "_下载清单.csv").open("w", newline="", encoding="utf-8-sig") as fp:
            w = csv.DictWriter(fp, fieldnames=keys)
            w.writeheader()
            for r in self.manifest:
                w.writerow(r)

    def summary(self) -> None:
        s = self.stats
        log("")
        log("=" * 62)
        log(f"  完成：成功 {s['downloaded']} / 跳过 {s['skipped']} / 失败 {s['failed']}"
            f" / 共 {s['pdf_total']}")
        log(f"  目录：{self.out_dir}")
        log("=" * 62)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="知乎知学堂课程「小节资料」PDF 批量下载器",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    p.add_argument("--url", default=DEFAULT_COURSE_URL, help="课程详情页链接")
    p.add_argument("--course-id", default=None, help="直接指定课程 ID（优先于 --url）")
    p.add_argument("--out", default="./downloads", help="保存目录，默认 ./downloads")
    p.add_argument("--profile", default="./.zhihu_profile",
                   help="浏览器用户数据目录（保存登录态），默认 ./.zhihu_profile")

    p.add_argument("--list", dest="list_only", action="store_true",
                   help="只打印目录和资料清单，不下载")
    p.add_argument("--dry-run", action="store_true",
                   help="走通全流程并解析下载直链，但不落盘")
    p.add_argument("--all-files", action="store_true",
                   help="下载所有类型资料，不只是 PDF")
    p.add_argument("--include-unplayed", action="store_true",
                   help="连未开播小节的资料一起下（默认只下有回放的）")
    p.add_argument("--overwrite", action="store_true", help="已存在的文件也重新下载")
    p.add_argument("--from-index", type=int, default=0, help="起始小节序号（从 1 开始，含）")
    p.add_argument("--to-index", type=int, default=0, help="结束小节序号（含）")

    p.add_argument("--headless", action="store_true",
                   help="无头模式（必须已登录过一次）")
    p.add_argument("--no-login", action="store_true",
                   help="跳过登录，仅预览公开目录（配合 --list 用）")
    p.add_argument("--channel", default="", help="用本机浏览器，如 chrome / msedge")
    p.add_argument("--keep-open", action="store_true", help="跑完不关浏览器")
    p.add_argument("--login-timeout", type=int, default=300, help="等待扫码登录秒数")
    p.add_argument("--timeout", type=int, default=60, help="单次请求超时秒数")
    p.add_argument("--retry", type=int, default=3, help="接口失败重试次数")
    p.add_argument("--delay", type=float, default=1.0, help="每个文件之间的间隔秒数")
    p.add_argument("--no-cross-check", action="store_true",
                   help="跳过 has_replay 交叉校验（更快）")
    p.add_argument("--debug", action="store_true", help="导出原始接口 JSON 便于排查")
    return p


def main() -> None:
    args = build_parser().parse_args()
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    ZhihuCoursePDF(args).run()


if __name__ == "__main__":
    main()
