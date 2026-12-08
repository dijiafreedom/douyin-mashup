#!/usr/bin/env python3
"""douyin-mashup 混剪核心：视频 -> 2 秒碎片 -> 固定开头 + 碎片 -> 14~20 秒竖屏成品.

流水线：
  1. 每个源视频按 clip 秒切成碎片（默认 2 秒），每片单独重编码
     统一成 1080x1920、30fps、H.264 + AAC，方便无缝拼接；
     不足 1 片（尾巴 < 0.5 秒）直接丢掉。
  2. 开头固定 2 秒：默认取第一个源视频的前 2 秒；也可以 --intro
     指定一个开头视频文件（取它的前 clip 秒），或 --intro-file
     指定一段现成剪好的开头 mp4（整段直接用）。
  3. 按顺序（默认）或随机（--order shuffle）拼碎片，凑满目标时长
     （默认 18 秒，可配 14~20 秒）。素材不够时循环复用碎片，
     并在报告里写明复用了几片。
  4. 输出 1080x1920 mp4 + 一份剪辑报告 JSON（用了哪些源、哪些碎片、
     复用情况、失败情况）。

依赖：只有 ffmpeg / ffprobe（ai-video-auto 同款思路，
make_video.py 的 probe_duration / scale-pad 做法）。

用法：
    python3 mashup.py --files a.mp4 b.mp4 --output output/final.mp4
    python3 mashup.py --files a.mp4 b.mp4 --target 20 --clip 2 --order shuffle
    python3 mashup.py --files a.mp4 b.mp4 --intro intro.mp4 --output output/final.mp4
    python3 mashup.py --urls urls.txt --output output/final.mp4   # 先下载再混剪
    python3 mashup.py --files a.mp4 --target 14 --no-audio
"""
import argparse
import json
import math
import random
import subprocess
import sys
import tempfile
from pathlib import Path

W, H = 1080, 1920
FPS = 30
DEFAULT_CLIP = 2.0
DEFAULT_TARGET = 18.0
MIN_TARGET, MAX_TARGET = 14.0, 20.0


# ---------------------------------------------------------------- ffprobe / ffmpeg


def probe(path):
    """返回 (时长秒, 宽, 高)，失败返回 (None, None, None)。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "format=duration:stream=width,height",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30)
        d = json.loads(out.stdout or "{}")
        dur = float(d.get("format", {}).get("duration") or 0) or None
        streams = d.get("streams") or [{}]
        return dur, streams[0].get("width"), streams[0].get("height")
    except Exception:
        return None, None, None


def has_audio(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        return bool(out.stdout.strip())
    except Exception:
        return False


def cut_clip(src, start, duration, dest, with_audio=True):
    """从 src 的 start 处切 duration 秒，统一重编码成竖屏 1080x1920。

    scale+pad 保证任意横/竖源都填满竖屏（不拉伸变形，多余裁掉）；
    音频有就保留，没有就补一条静音 AAC，保证拼接不断。
    """
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,"
          f"crop={W}:{H},setsar=1,fps={FPS}")
    if with_audio and has_audio(src):
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}",
               "-i", str(src), "-t", f"{duration:.3f}",
               "-vf", vf, "-af", "aresample=44100",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
               "-shortest", str(dest)]
    else:
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}",
               "-i", str(src), "-t", f"{duration:.3f}",
               "-vf", vf, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
               "-shortest", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not Path(dest).exists():
        raise RuntimeError(f"切碎片失败 {src}@{start:.1f}s："
                           f"{(proc.stderr or '').strip().splitlines()[-1:]}")


def concat_clips(clips, dest):
    """concat demuxer 拼接（所有片已统一编码参数，直接流复制）。"""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        for c in clips:
            f.write(f"file '{Path(c).resolve()}'\n")
        list_file = f.name
    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", list_file, "-c", "copy", str(dest)],
            capture_output=True, text=True, timeout=300)
        if proc.returncode != 0 or not Path(dest).exists():
            raise RuntimeError(f"拼接失败：{(proc.stderr or '').strip().splitlines()[-1:]}")
    finally:
        Path(list_file).unlink(missing_ok=True)


# ---------------------------------------------------------------- 混剪


def build_mashup(files, output, clip_len=DEFAULT_CLIP, target=DEFAULT_TARGET,
                 order="sequential", intro=None, intro_file=None,
                 with_audio=True, seed=None, workdir=None):
    """核心流程。返回报告 dict。

    files: 源视频路径列表（按顺序）。
    intro: 开头视频文件（取前 clip_len 秒当开头）；不给就用 files[0] 的前 clip_len 秒。
    intro_file: 现成剪好的开头 mp4（整段直接拼在最前面，不再切）。
    """
    files = [str(f) for f in files if Path(f).is_file()]
    if not files:
        raise ValueError("没有可用的源视频文件")
    if not (MIN_TARGET <= target <= MAX_TARGET):
        raise ValueError(f"目标时长要在 {MIN_TARGET}~{MAX_TARGET} 秒之间")
    if clip_len < 0.5 or clip_len > 5:
        raise ValueError("碎片时长要在 0.5~5 秒之间")

    workdir = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="mashup-"))
    workdir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    report = {"sources": [], "intro": {}, "clips_used": [], "reused": 0,
              "target": target, "clip_len": clip_len, "order": order}

    # 1. 每个源视频切碎片
    all_clips = []  # (源文件, 起始秒, 碎片路径)
    for src in files:
        dur, w, h = probe(src)
        if not dur:
            print(f"  [跳过] 读不到时长：{src}")
            report["sources"].append({"file": src, "ok": False, "error": "读不到时长"})
            continue
        n = int(dur // clip_len)
        made = 0
        for i in range(n):
            dest = workdir / f"clip_{len(all_clips):03d}.mp4"
            try:
                cut_clip(src, i * clip_len, clip_len, dest, with_audio)
                all_clips.append((src, round(i * clip_len, 2), str(dest)))
                made += 1
            except Exception as e:  # noqa: BLE001 - 单片失败跳过该片
                print(f"  [跳过] 碎片失败 {src}@{i * clip_len:.1f}s：{e}")
        report["sources"].append({"file": src, "duration": round(dur, 2),
                                  "resolution": f"{w}x{h}" if w else "?",
                                  "clips": made, "ok": True})
        print(f"  {Path(src).name}：{dur:.1f}s -> {made} 片")
    if not all_clips:
        raise ValueError("所有源视频都没切出碎片")

    # 2. 开头：intro_file 整段用；否则取 intro 或 files[0] 的前 clip_len 秒
    timeline = []
    if intro_file and Path(intro_file).is_file():
        idur, _, _ = probe(intro_file)
        timeline.append(str(intro_file))
        report["intro"] = {"mode": "file", "file": str(intro_file),
                           "duration": round(idur or 0, 2)}
    else:
        intro_src = intro or files[0]
        idest = workdir / "intro.mp4"
        cut_clip(intro_src, 0, clip_len, idest, with_audio)
        timeline.append(str(idest))
        report["intro"] = {"mode": "first_clip", "file": str(intro_src),
                           "duration": clip_len}

    # 3. 拼碎片凑满目标时长（开头已占 clip_len 秒）
    #    开头那片本身就是 all_clips[0]（intro 默认就是 files[0] 前 2 秒），
    #    为避免开头重复出现两次，候选池跳过与开头同一源同一位置的片。
    pool = list(all_clips)
    intro_key = (str(intro or files[0]), 0.0)
    pool = [c for c in pool if (c[0], c[1]) != intro_key]
    if not pool:
        pool = list(all_clips)
    if order == "shuffle":
        rng.shuffle(pool)
    need = target - clip_len
    n_need = math.ceil(need / clip_len)
    picked, i = [], 0
    while len(picked) < n_need:
        if i >= len(pool):
            i = 0  # 素材不够就循环复用
            report["reused"] += 1
        picked.append(pool[i])
        i += 1
    for src, start, path in picked:
        timeline.append(path)
        report["clips_used"].append({"source": Path(src).name, "start": start})

    # 4. 拼接；多出 target 的尾巴截掉
    merged = workdir / "merged.mp4"
    concat_clips(timeline, merged)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(merged),
         "-t", f"{target:.3f}", "-c", "copy", str(output)],
        capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"截尾失败：{(proc.stderr or '').strip()}")
    dur, w, h = probe(output)
    report["output"] = {"file": str(output), "duration": round(dur or 0, 2),
                        "resolution": f"{w}x{h}" if w else "?",
                        "size_kb": output.stat().st_size // 1024}
    return report


# ---------------------------------------------------------------- CLI


def main():
    ap = argparse.ArgumentParser(description="抖音带货混剪：碎片 + 固定开头 -> 14~20 秒竖屏视频")
    ap.add_argument("--files", nargs="+", help="本地源视频文件（一个或多个）")
    ap.add_argument("--urls", help="每行一条链接的文本文件（先下载再混剪）")
    ap.add_argument("--output", default="output/final.mp4", help="成品路径（默认 output/final.mp4）")
    ap.add_argument("--clip", type=float, default=DEFAULT_CLIP, help="碎片时长秒（默认 2）")
    ap.add_argument("--target", type=float, default=DEFAULT_TARGET,
                    help="目标时长秒，14~20（默认 18）")
    ap.add_argument("--order", choices=["sequential", "shuffle"],
                    default="sequential", help="碎片顺序：顺序 / 随机（默认顺序）")
    ap.add_argument("--intro", help="开头视频文件（取前 clip 秒；不给就用第一个源视频的前 2 秒）")
    ap.add_argument("--intro-file", help="现成剪好的开头 mp4（整段直接拼最前面）")
    ap.add_argument("--seed", type=int, default=None, help="随机种子（shuffle 时可复现）")
    ap.add_argument("--no-audio", action="store_true", help="去掉原声（静音版）")
    ap.add_argument("--cookies", help="下载时用的 cookie 文件（见 download.py）")
    args = ap.parse_args()

    files = list(args.files or [])
    failed_downloads = []
    if args.urls:
        from download import download_all
        urls = [l.strip() for l in Path(args.urls).read_text(encoding="utf-8").splitlines()
                if l.strip() and not l.strip().startswith("#")]
        print(f"下载 {len(urls)} 条链接…")
        ok_list, fail_list = download_all(urls, "downloads", cookies=args.cookies)
        files += [r["file"] for r in ok_list]
        failed_downloads = fail_list
        if fail_list:
            print(f"\n⚠ {len(fail_list)} 条链接下载失败（已记录在报告里，不悄悄跳过）：")
            for f in fail_list:
                print(f"  - {f['url']}\n    {f['error']}")
    if not files:
        ap.error("没有源视频：给 --files 或 --urls")
    if args.target < MIN_TARGET or args.target > MAX_TARGET:
        ap.error(f"--target 要在 {MIN_TARGET}~{MAX_TARGET} 之间")

    print(f"混剪 {len(files)} 个源视频：碎片 {args.clip}s / 目标 {args.target}s / {args.order}")
    report = build_mashup(files, args.output, clip_len=args.clip,
                          target=args.target, order=args.order,
                          intro=args.intro, intro_file=args.intro_file,
                          with_audio=not args.no_audio, seed=args.seed)
    report["failed_downloads"] = [
        {"url": f["url"], "platform": f["platform"], "error": f["error"]}
        for f in failed_downloads]
    out = report["output"]
    print(f"\n✓ 成品：{out['file']}（{out['duration']}s，{out['resolution']}，"
          f"{out['size_kb']} KB），共 {len(report['clips_used'])} 个碎片"
          f"{'，复用了 ' + str(report['reused']) + ' 轮' if report['reused'] else ''}")
    rep_path = Path(args.output).with_suffix(".report.json")
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  报告：{rep_path}")
    if failed_downloads:
        sys.exit(2)  # 成品出了，但有链接没下下来，退出码 2 提醒


if __name__ == "__main__":
    main()
