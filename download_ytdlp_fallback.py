"""yt-dlp 备选下载（默认关闭）。

只在用户博客的 short_videos 聚合接口失败、且调用方显式传了
--fallback-ytdlp 时才用。不要把它当主路线。
"""
import subprocess
from pathlib import Path


def download_ytdlp(url, dest, cookies=None):
    """yt-dlp 通用下载，返回实际落盘路径。"""
    if dest.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm"):
        out_tmpl = str(dest.with_suffix("")) + ".%(ext)s"
    else:
        out_tmpl = str(dest) + ".%(ext)s"
    cmd = ["yt-dlp", "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
           "--merge-output-format", "mp4", "--no-playlist",
           "--no-warnings", "-o", out_tmpl]
    if cookies:
        cmd += ["--cookies", str(cookies)]
    cmd.append(url)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    parent = Path(out_tmpl).parent
    stem = Path(out_tmpl).name.split(".%")[0]
    hits = [h for h in sorted(parent.glob(stem + ".*"))
            if h.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if proc.returncode != 0 and not hits:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise ValueError("yt-dlp 失败：" + (" | ".join(tail[-3:]) or "未知错误"))
    if not hits:
        raise ValueError("yt-dlp 退出了但没生成视频文件")
    return hits[0]
