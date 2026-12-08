#!/usr/bin/env python3
"""Write job summary: read output/final*.report.json and append to $GITHUB_STEP_SUMMARY.

单独成文件，不用 workflow 里的 heredoc：之前 workflow 里 python3 << 'PY'
的结束标记 PY 缩进了，bash 认不出来，Write job summary 步骤直接报错，
连累 Upload 步骤被跳过，成品明明出了却拿不到。改成 python3 summary.py
就没这个坑，本地也能直接跑着验。
用法（Actions 里）：python3 summary.py
本地验：GITHUB_STEP_SUMMARY=/tmp/summary.md python3 summary.py
"""
import glob
import json
import os
import sys
from pathlib import Path


def main():
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    out = open(summary_path, "a", encoding="utf-8") if summary_path else sys.stdout
    try:
        reports = sorted(glob.glob("output/final*.report.json"))
        if not reports:
            print("没有生成 output/final*.report.json，混剪步骤失败。", file=out)
            return 1
        # 收到的链接逐条编号（urls.txt 是 workflow 写好的，一行一条）
        urls_file = Path("urls.txt")
        if urls_file.is_file():
            urls = [l.strip() for l in urls_file.read_text(encoding="utf-8").splitlines()
                    if l.strip()]
            print("收到的链接（逐条编号）：", file=out)
            for i, u in enumerate(urls, 1):
                print(f"{i}. {u}", file=out)
        for f in reports:
            r = json.load(open(f, encoding="utf-8"))
            o = r["output"]
            line = (f"成品：{o['file']}（{o['duration']}s，{o['resolution']}，"
                    f"{o['size_kb']} KB），{len(r['clips_used'])} 个碎片")
            if r.get("reused"):
                line += f"，复用了 {r['reused']} 轮"
            if "overlap_with_previous" in r:
                ov = r["overlap_with_previous"]
                line += f"，和前面条重合 {ov['shared_clips']}/{ov['total_clips']} 片"
            print(line, file=out)
            subs = r.get("subtitles") or {}
            print("去字幕：", subs.get("mode", "未记录"), file=out)
            for x in r.get("failed_downloads", []):
                if isinstance(x, dict):
                    print("失败链接：", x.get("url"), x.get("error"), file=out)
                else:
                    print("失败链接：", x, file=out)
        return 0
    finally:
        if summary_path:
            out.close()


if __name__ == "__main__":
    raise SystemExit(main())
