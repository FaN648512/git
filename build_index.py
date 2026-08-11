#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成本地离线「知识库」索引页。

扫描 downloads/ 下真实存在的 PDF（size>0），并结合下载清单
（_下载清单.json）里的章节信息，生成一个【可搜索的 index.html】
和一份【索引.csv】。

特点：
- 纯静态，双击 index.html 即可在浏览器离线浏览，无需服务器。
- 暗色 / 亮色随系统自动切换。
- 顶部搜索框按「小节标题 + 文件名」实时过滤。
- 点击「打开」直接调起本地 PDF（相对路径）。

用法：
    python build_index.py                      # 默认处理 ./downloads
    python build_index.py --out "D:/知乎课程资料"
"""

import argparse
import csv
import json
import os
import re
import sys
from datetime import datetime


def human_size(n: int) -> str:
    f = float(n)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if f < 1024 or unit == "TB":
            return (f"{f:.0f}{unit}" if unit == "B" else f"{f:.1f}{unit}")
        f /= 1024
    return f"{f:.1f}PB"


def esc(s) -> str:
    return (str(s).replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def load_manifest(path: str):
    """读取下载清单，返回 {course, by_file:{保存文件/文件名: item}}"""
    if not path or not os.path.exists(path):
        return {"course": "", "by_file": {}}
    try:
        d = json.load(open(path, encoding="utf-8"))
        by_file = {}
        for it in d.get("items", []):
            for k in ("保存文件", "文件名"):
                if it.get(k):
                    by_file[it[k]] = it
        return {"course": d.get("course", ""), "by_file": by_file}
    except Exception as e:
        print(f"[警告] 读取清单失败：{e}", file=sys.stderr)
        return {"course": "", "by_file": {}}


def scan_pdfs(out_dir: str):
    """只取真实存在的、体积 > 0 的 PDF（排除清单类 csv/json）"""
    res = []
    for fn in os.listdir(out_dir):
        fp = os.path.join(out_dir, fn)
        if fn.lower().endswith(".pdf") and os.path.isfile(fp) and os.path.getsize(fp) > 0:
            res.append(fn)
    return sorted(res)


def build_records(out_dir, man):
    pdfs = scan_pdfs(out_dir)
    by_file = man.get("by_file", {})
    records = []
    for fn in pdfs:
        info = by_file.get(fn, {})
        size = os.path.getsize(os.path.join(out_dir, fn))
        idx = info.get("小节序号")
        if idx is None:
            m = re.match(r"^(\d{2})_", fn)
            idx = int(m.group(1)) if m else 999
        title = info.get("小节标题") or re.sub(r"^\d{2}_", "", fn)[:-4]
        orig = info.get("文件名") or fn
        records.append({"idx": idx, "title": title,
                        "orig": orig, "file": fn, "size": size})
    records.sort(key=lambda r: (r["idx"], r["file"]))
    return records


def write_csv(path, records):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["小节序号", "小节标题", "原始文件名", "本地文件", "大小", "打开路径"])
        for r in records:
            w.writerow([r["idx"], r["title"], r["orig"],
                        r["file"], human_size(r["size"]), r["file"]])
    print(f"[CSV ] 已生成 {path}（{len(records)} 条）")


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__COURSE__ · 资料知识库</title>
<style>
:root{--bg:#ffffff;--fg:#1f2328;--mut:#6b7280;--card:#f7f8fa;--bd:#e5e7eb;--accent:#2563eb;--accent2:#1d4ed8}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--fg:#e6edf3;--mut:#8b949e;--card:#161b22;--bd:#30363d;--accent:#58a6ff;--accent2:#79c0ff}}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--fg);padding:24px;line-height:1.6}
.wrap{max-width:920px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--mut);font-size:13px;margin-bottom:16px}
.bar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:14px}
#q{flex:1;min-width:220px;padding:10px 12px;border:1px solid var(--bd);border-radius:10px;background:var(--card);color:var(--fg);font-size:15px}
.stats{color:var(--mut);font-size:13px;white-space:nowrap}
ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.item{display:flex;align-items:center;gap:12px;padding:12px 14px;background:var(--card);border:1px solid var(--bd);border-radius:12px}
.idx{font-variant-numeric:tabular-nums;font-weight:700;color:var(--accent);min-width:28px;text-align:center}
.meta{flex:1;min-width:0}
.title{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fname{color:var(--mut);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.open{text-decoration:none;color:#fff;background:var(--accent);padding:7px 14px;border-radius:9px;font-size:13px;white-space:nowrap}
.open:hover{background:var(--accent2)}
.empty{color:var(--mut);text-align:center;padding:40px}
footer{margin-top:24px;color:var(--mut);font-size:12px;text-align:center}
</style>
</head>
<body>
<div class="wrap">
  <h1>__COURSE__ · 资料知识库</h1>
  <div class="sub">本地离线索引 · 双击本文件即可浏览 · 生成时间 __GEN__</div>
  <div class="bar">
    <input id="q" placeholder="搜索小节标题或文件名…" autofocus>
    <span class="stats">共 __COUNT__ 份 / __SECTIONS__ 节</span>
  </div>
  <ul id="list">
__ROWS__
  </ul>
  <div id="empty" class="empty" style="display:none">没有匹配的结果</div>
  <footer>由 zhihu-course-pdf 工具生成 · 纯静态，可离线使用</footer>
</div>
<script>
const q=document.getElementById('q'),list=document.getElementById('list'),empty=document.getElementById('empty');
q.addEventListener('input',()=>{const t=q.value.trim().toLowerCase();let n=0;list.querySelectorAll('.item').forEach(el=>{const hit=el.dataset.k.toLowerCase().includes(t);el.style.display=hit?'':'none';if(hit)n++;});empty.style.display=n?'none':'block';});
</script>
</body>
</html>
"""


def write_html(path, course, records):
    rows = []
    for r in records:
        rows.append(
            '<li class="item" data-k="' + esc(r["title"]) + " " + esc(r["orig"]) + '">\n'
            '  <span class="idx">' + f'{r["idx"]:02d}' + '</span>\n'
            '  <div class="meta">\n'
            '    <div class="title">' + esc(r["title"]) + '</div>\n'
            '    <div class="fname">' + esc(r["orig"]) + " · " + human_size(r["size"]) + '</div>\n'
            '  </div>\n'
            '  <a class="open" href="' + esc(r["file"]) + '" target="_blank">打开</a>\n'
            '</li>'
        )
    sections = len(set(r["idx"] for r in records))
    html = (HTML
            .replace("__COURSE__", esc(course or "课程资料"))
            .replace("__GEN__", datetime.now().strftime("%Y-%m-%d %H:%M"))
            .replace("__COUNT__", str(len(records)))
            .replace("__SECTIONS__", str(sections))
            .replace("__ROWS__", "\n".join(rows)))
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[HTML] 已生成 {path}（{len(records)} 份）")


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="生成本地离线 PDF 知识库索引")
    ap.add_argument("--out", default=os.path.join(here, "downloads"),
                    help="PDF 所在目录，默认 ./downloads")
    ap.add_argument("--manifest", default=None,
                    help="下载清单 json，默认 out/_下载清单.json")
    ap.add_argument("--html", default="index.html", help="生成的网页名")
    ap.add_argument("--csv", default="索引.csv", help="生成的表格名")
    args = ap.parse_args()

    out = os.path.abspath(args.out)
    if not os.path.isdir(out):
        print(f"[错误] 目录不存在：{out}")
        sys.exit(1)
    manifest_path = args.manifest or os.path.join(out, "_下载清单.json")
    man = load_manifest(manifest_path)
    records = build_records(out, man)

    if not records:
        print("[提示] 没找到任何已下载的 PDF。请先运行 zhihu_course_pdf.py 下载，"
              "再执行本脚本生成索引。")
        return

    write_csv(os.path.join(out, args.csv), records)
    write_html(os.path.join(out, args.html), man.get("course", ""), records)
    print("[完成] 打开", os.path.join(out, args.html), "即可浏览。")


if __name__ == "__main__":
    main()
