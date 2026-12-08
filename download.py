#!/usr/bin/env python3
"""douyin-mashup 下载模块：贴链接 -> 用户自己的去水印接口 -> 无水印视频.

去水印只用用户自己的路子（不要再用 yt-dlp / Douyin_TikTok_Download_API 去解析）：
用户在博客上部署了开源项目 jiuhunwl/short_videos（MIT），
在线工具 https://blog.deeptop.top/short_videos/ ，
聚合解析接口：
    https://blog.deeptop.top/short_videos/api/sv.php?url=视频链接
返回统一 JSON：{code, msg, data: {type, title, desc, author, cover,
url, quality, duration, size, video_backup, ...}}，免登录、免安装。

支持的平台（接口自带，实测结论见 README）：抖音、快手、小红书、
哔哩哔哩、微博、今日头条等。视频号不在该项目支持列表里，
实测也不支持，失败会明确报错，见下方。

用户教程里的三个坑，已处理：
1. 小红书优先取 originVideoKey（原片，无水印高清），不要取 masterUrl；
2. 下载直链时 Referer 要按平台给对，不然 CDN 返 403；
3. 小红书原片经常是 HEVC（H.265），下载后先转码成 H.264 再切再拼。

失败处理：每条链接单独记状态，下载失败的链接会写进结果报告，
绝不悄悄跳过。

用法（单独测试下载）：
    python3 download.py "https://v.douyin.com/xxxx/" --out downloads/
    python3 download.py --urls urls.txt --out downloads/
    python3 download.py "https://www.xiaohongshu.com/..." --api https://blog.deeptop.top/short_videos/api/sv.php
    # 接口挂了才用的备选（默认关闭）：--fallback-ytdlp
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import requests

DEFAULT_API = "https://blog.deeptop.top/short_videos/api/sv.php"
TIMEOUT = 30

UA_PC = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# 直链下载时的 Referer，必须按平台给对，否则 CDN 返 403
REFERER = {
    "douyin": "https://www.douyin.com/",
    "kuaishou": "https://www.kuaishou.com/",
    "xiaohongshu": "https://www.xiaohongshu.com/",
    "bilibili": "https://www.bilibili.com/",
    "weibo": "https://weibo.com/",
    "toutiao": "https://www.toutiao.com/",
    "tiktok": "https://www.tiktok.com/",
}


# ---------------------------------------------------------------- 平台识别


def detect_platform(url):
    """链接 -> 平台名：douyin / kuaishou / xiaohongshu / shipinhao / bilibili / weibo / tiktok / unknown。"""
    u = url.strip().lower()
    if "douyin.com" in u or "iesdouyin.com" in u:
        return "douyin"
    if "kuaishou.com" in u or "kuaishou.cn" in u or "kwai.com" in u:
        return "kuaishou"
    if "xiaohongshu.com" in u or "xhslink.com" in u:
        return "xiaohongshu"
    if "weixin.qq.com" in u or "finder.video.qq.com" in u or "channels.weixin.qq.com" in u:
        return "shipinhao"
    if "bilibili.com" in u or "b23.tv" in u:
        return "bilibili"
    if "weibo.com" in u or "weibo.cn" in u:
        return "weibo"
    if "toutiao.com" in u:
        return "toutiao"
    if "tiktok.com" in u:
        return "tiktok"
    return "unknown"


PLATFORM_CN = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
    "shipinhao": "视频号",
    "bilibili": "哔哩哔哩",
    "weibo": "微博",
    "toutiao": "今日头条",
    "tiktok": "TikTok",
    "unknown": "未知平台",
}


# ---------------------------------------------------------------- 解析接口


def parse_link(url, api_base=DEFAULT_API):
    """调用户博客上的聚合解析接口，返回 data dict。

    失败抛 ValueError，msg 里是接口原话。
    """
    r = requests.get(api_base, params={"url": url.strip()},
                     headers={"User-Agent": UA_PC}, timeout=TIMEOUT)
    r.raise_for_status()
    try:
        payload = r.json()
    except Exception:
        raise ValueError(f"解析接口没返回 JSON（HTTP {r.status_code}）：{r.text[:200]}")
    if payload.get("code") != 200:
        raise ValueError(f"解析接口报错 code={payload.get('code')}：{payload.get('msg')}")
    data = payload.get("data") or {}
    if not isinstance(data, dict) or not data:
        raise ValueError("解析接口返回了空数据")
    return data


def _find_key(obj, wanted):
    """递归在 JSON 里找指定 key（大小写不敏感），返回第一个命中的值。"""
    wanted = {w.lower() for w in wanted}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in wanted and isinstance(v, str) and v.startswith("http"):
                return v
            hit = _find_key(v, wanted)
            if hit:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = _find_key(v, wanted)
            if hit:
                return hit
    return None


def pick_video_urls(data, platform):
    """从解析结果里挑无水印直链（按优先级排好的候选列表）。

    小红书：优先 originVideoKey（原片，无水印高清），不要 masterUrl。
    抖音：data.url 已是原画直链；video_backup 是备选。
    其他：data.url 为主，video_backup 备选。
    """
    candidates = []
    if platform == "xiaohongshu":
        origin = _find_key(data, ["originVideoKey", "origin_video_key", "originUrl"])
        if origin:
            candidates.append(origin)
    main = data.get("url")
    if isinstance(main, str) and main.startswith("http"):
        candidates.append(main)
    for u in data.get("video_backup") or []:
        if isinstance(u, str) and u.startswith("http"):
            candidates.append(u)
    # 去重保序
    seen, out = set(), []
    for u in candidates:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


# ---------------------------------------------------------------- 下载直链


def _save_stream(url, dest, referer):
    """流式下载一个直链到 dest，返回字节数；失败抛错。"""
    headers = {"User-Agent": UA_PC}
    if referer:
        headers["Referer"] = referer
    with requests.get(url, headers=headers, timeout=TIMEOUT, stream=True) as r:
        r.raise_for_status()
        size = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if chunk:
                    f.write(chunk)
                    size += len(chunk)
    if size < 10_000:
        raise ValueError(f"下载文件过小（{size} 字节），可能不是视频")
    return size


def probe_codec(path):
    """返回视频编码名（如 h264 / hevc），失败返回 None。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        return (out.stdout or "").strip().lower() or None
    except Exception:
        return None


def ensure_h264(path):
    """HEVC 原片转码成 H.264（小红书原片常见），否则原样返回。

    返回最终文件路径。转码失败抛错。
    """
    codec = probe_codec(path)
    if codec != "hevc":
        return path
    out = Path(str(path).replace(".mp4", "_h264.mp4"))
    print(f"  [转码] HEVC 原片 -> H.264：{Path(path).name}")
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(path),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "copy", str(out)],
        capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"HEVC 转 H.264 失败：{(proc.stderr or '').strip().splitlines()[-1:]}")
    Path(path).unlink(missing_ok=True)
    return out


def download_one(url, out_dir, index, api_base=DEFAULT_API, fallback_ytdlp=False,
                 cookies=None):
    """下载一条链接。返回 dict：url / platform / ok / file / error / meta。

    失败不抛错，只记 error，调用方汇总上报。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    platform = detect_platform(url)
    dest = out_dir / f"{platform}_{index:02d}.mp4"
    meta = {}
    try:
        if platform == "shipinhao":
            raise ValueError(
                "视频号不在去水印接口的支持列表里（接口只支持抖音/快手/小红书/"
                "B站/微博/今日头条等）。先用微信小程序 kg百宝箱把视频下到手机，"
                "再走 mashup.py --files 传本地文件。")
        data = parse_link(url, api_base)
        if data.get("type") not in (None, "video"):
            raise ValueError(f"这条不是视频内容（type={data.get('type')}），无法混剪")
        _author = data.get("author") or ""
        if isinstance(_author, dict):
            _author = _author.get("name", "")
        meta = {"title": data.get("title") or data.get("desc") or "",
                "author": _author,
                "duration": data.get("duration"),
                "quality": data.get("quality")}
        urls = pick_video_urls(data, platform)
        if not urls:
            raise ValueError("解析成功但没拿到视频直链")
        referer = REFERER.get(platform, "https://www.douyin.com/")
        last_err = None
        for u in urls[:3]:
            try:
                _save_stream(u, dest, referer)
                break
            except Exception as e:  # noqa: BLE001 - 换下一个备选直链再试
                last_err = e
        else:
            raise ValueError(f"直链下载都失败（可能 Referer/防盗链）：{last_err}")
        dest = ensure_h264(dest)
        size = Path(dest).stat().st_size
        return {"url": url, "platform": platform, "ok": True,
                "file": str(dest), "size": size, "error": "", "meta": meta}
    except Exception as e:  # noqa: BLE001 - 单条失败只记录
        if fallback_ytdlp and platform != "shipinhao":
            try:
                from download_ytdlp_fallback import download_ytdlp
                dest = download_ytdlp(url, dest, cookies)
                size = Path(dest).stat().st_size
                return {"url": url, "platform": platform, "ok": True,
                        "file": str(dest), "size": size, "error": "",
                        "meta": {**meta, "via": "yt-dlp 备选"}}
            except Exception as e2:  # noqa: BLE001
                return {"url": url, "platform": platform, "ok": False,
                        "file": "", "size": 0,
                        "error": f"{e}；yt-dlp 备选也失败：{e2}", "meta": meta}
        return {"url": url, "platform": platform, "ok": False,
                "file": "", "size": 0, "error": str(e), "meta": meta}


def download_all(urls, out_dir, api_base=DEFAULT_API, fallback_ytdlp=False,
                 cookies=None):
    """批量下载，返回 (成功列表, 失败列表)，每个元素都是 download_one 的 dict。"""
    ok_list, fail_list = [], []
    for i, url in enumerate(urls, start=1):
        url = url.strip()
        if not url:
            continue
        print(f"[{i}/{len(urls)}] {PLATFORM_CN[detect_platform(url)]} {url[:80]}")
        res = download_one(url, out_dir, i, api_base, fallback_ytdlp, cookies)
        if res["ok"]:
            title = res["meta"].get("title", "")[:20]
            print(f"  ✓ {res['file']}（{res['size'] // 1024} KB）{title}")
            ok_list.append(res)
        else:
            print(f"  ✗ 失败：{res['error']}")
            fail_list.append(res)
    return ok_list, fail_list


# ---------------------------------------------------------------- CLI


def main():
    import argparse
    ap = argparse.ArgumentParser(description="去水印下载视频链接（走用户博客的 short_videos 聚合接口）")
    ap.add_argument("url", nargs="?", help="单个视频链接（可直接贴分享文本）")
    ap.add_argument("--urls", help="每行一条链接的文本文件")
    ap.add_argument("--out", default="downloads", help="下载目录（默认 downloads/）")
    ap.add_argument("--api", default=DEFAULT_API, help="聚合解析接口地址")
    ap.add_argument("--fallback-ytdlp", action="store_true",
                    help="接口失败时才用 yt-dlp 备选（默认关闭）")
    ap.add_argument("--cookies", help="yt-dlp 备选用 cookie 文件")
    args = ap.parse_args()

    urls = []
    if args.urls:
        # 按任意空白切分：链接可以一行一个，也可以用空格隔开贴在一行
        import re as _re
        urls = [t for t in _re.split(r"\s+", Path(args.urls).read_text(encoding="utf-8"))
                if t.strip() and t.strip().startswith("http") and not t.strip().startswith("#")]
    if args.url:
        urls.append(args.url)
    if not urls:
        ap.error("给一个链接或 --urls 文件")

    ok_list, fail_list = download_all(urls, args.out, args.api,
                                      args.fallback_ytdlp, args.cookies)
    print(f"\n成功 {len(ok_list)} 条，失败 {len(fail_list)} 条")
    if fail_list:
        print("失败的链接：")
        for f in fail_list:
            print(f"  - {f['url']}\n    {PLATFORM_CN[f['platform']]}：{f['error']}")
        sys.exit(1)


if __name__ == "__main__":
    main()
