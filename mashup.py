#!/usr/bin/env python3
"""douyin-mashup 混剪核心：视频 -> 2 秒碎片 -> AI 接龙选片 + 交叉淡化 -> 14~20 秒竖屏成品.

流水线：
  1. 每个源视频按 clip 秒列出碎片（默认 2 秒），每片提画面特征；
     选中后才切那片、单独重编码统一成 1080x1920、30fps、H.264，
     方便无缝拼接；不足 1 片（尾巴 < 0.5 秒）直接丢掉。
     先提特征后切，196 秒长视频也不用全切 98 片，省时间。
  2. 开头固定 2 秒：默认取第一个源视频的前 2 秒；也可以 --intro
     指定一个开头视频文件（取它的前 clip 秒），或 --intro-file
     指定一段现成剪好的开头 mp4（整段直接用）。
  3. 选片（默认 --order smart，AI 辅助接龙）：每个 2 秒碎片提轻量
     特征（首尾帧 HSV 颜色直方图 + 亮度 + 运动量），贪心接龙——
     下一个碎片选和上一个碎片尾帧最“接得上”的（画面相似、亮度
     接近、运动量不跳变），同时保证每个源都出镜、同一个源不连续
     出超过 2 片。也可以 --order sequential（老行为，按顺序取片，
     硬切）。单条素材不够时循环复用碎片，报告里写明复用了几片；
     批量时先算池子上限：池子里的碎片不够出 count 条不重合的，就只
     出能不重合的条数，报告里写明少出了几条、还要再贴几条链接。
  4. 交界处加过渡（smart 才有）：相邻碎片 0.3 秒交叉淡化（xfade），
     代替硬切；默认输出没有原声音轨（用户说声音无所谓），
     --keep-audio 可保留原声。
  5. 输出 1080x1920 mp4 + 一份剪辑报告 JSON（用了哪些源、哪些碎片、
     每步为什么选这片、复用情况、失败情况）。

特征说明（诚实写进报告）：用的是轻量画面特征，不是理解语义的
剪辑师。CLIP 这类视觉 embedding 没装（要装 torch，太重），
实际用的是 HSV 直方图 + 亮度 + 运动量。接得上的是颜色亮度，
不是剧情和口播。

依赖：只有 ffmpeg / ffprobe + PIL + numpy（ai-video-auto 同款思路，
make_video.py 的 probe_duration / scale-pad 做法）。

用法：
    python3 mashup.py --files a.mp4 b.mp4 --output output/final.mp4
    python3 mashup.py --files a.mp4 b.mp4 --target 20 --clip 2
    python3 mashup.py --files a.mp4 b.mp4 --order sequential  # 老行为：按顺序取片，硬切
    python3 mashup.py --files a.mp4 b.mp4 --intro intro.mp4 --output output/final.mp4
    python3 mashup.py --files a.mp4 b.mp4 --keep-audio  # 保留原声
    python3 mashup.py --urls urls.txt --output output/final.mp4   # 先下载再混剪
    python3 mashup.py --files a.mp4 --target 14
"""
import argparse
import io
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
DEFAULT_FADE = 0.3
MAX_SAME_SOURCE_RUN = 2  # 同一个源连续出片上限
# 去字幕（烧录在画面里的硬字幕，抖音/快手/小红书带货口播字幕一般在底部）
# crop：裁掉底部字幕区再放大填满竖屏，字幕彻底没了，是默认做法；
#   代价是底部约 13% 画面也没了，产品/价格如果正好在底部会被一起裁掉。
# blur：底部字幕区打码模糊，画面构图全保留，但会留一条模糊带，看着不如裁掉干净。
# none：不处理，保留原字幕。
DEFAULT_SUBTITLE_MODE = "crop"
DEFAULT_SUBTITLE_RATIO = 0.13  # 字幕区占画面高度的比例（底部）
SUBTITLE_MODES = ("crop", "blur", "none")

FEATURE_DESC = ("lightweight: HSV histogram(8x4x4) + brightness + motion; "
                "CLIP not installed, no semantic understanding")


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


def subtitle_vf(mode="crop", ratio=DEFAULT_SUBTITLE_RATIO):
    """去字幕的视频滤镜前缀，接在后面统一 scale/crop 成 1080x1920 之前。

    crop：先裁掉底部 ratio 高度（字幕区），再放大填满。
    blur：把底部 ratio 高度打码（split 上半 + 下半模糊再拼回），构图全保留。
    none：不处理。
    高度用 trunc(.../2)*2 取偶数，避免 yuv420p 报错。
    """
    if mode not in SUBTITLE_MODES:
        raise ValueError(f"去字幕模式只能是 {SUBTITLE_MODES}")
    if mode == "none":
        return ""
    keep_h = f"trunc(ih*(1-{ratio})/2)*2"
    if mode == "crop":
        return f"crop=iw:{keep_h}:0:0,"
    # blur
    return (f"split[a][b];[a]crop=iw:{keep_h}:0:0[top];"
            f"[b]crop=iw:ih-{keep_h}:0:{keep_h},boxblur=20:5[bot];"
            f"[top][bot]vstack,")


def cut_clip(src, start, duration, dest, with_audio=True,
             subtitle_mode=DEFAULT_SUBTITLE_MODE,
             subtitle_ratio=DEFAULT_SUBTITLE_RATIO):
    """从 src 的 start 处切 duration 秒，统一重编码成竖屏 1080x1920。

    切片时就去字幕（默认 crop 裁掉底部字幕区）：每个 2 秒碎片、开头片
    都走同一套滤镜，所以成品里全程没字幕，不用事后单独修一遍。
    scale+pad 保证任意横/竖源都填满竖屏（不拉伸变形，多余裁掉）；
    默认不要原声（-an）；--keep-audio 时有音频就保留，没有就补一条
    静音 AAC，保证拼接不断。
    """
    vf = (subtitle_vf(subtitle_mode, subtitle_ratio) +
          f"scale={W}:{H}:force_original_aspect_ratio=increase,"
          f"crop={W}:{H},setsar=1,fps={FPS}")
    if with_audio and has_audio(src):
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}",
               "-i", str(src), "-t", f"{duration:.3f}",
               "-vf", vf, "-af", "aresample=44100",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
               "-shortest", str(dest)]
    elif with_audio:
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}",
               "-i", str(src), "-t", f"{duration:.3f}",
               "-vf", vf, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
               "-shortest", str(dest)]
    else:
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}",
               "-i", str(src), "-t", f"{duration:.3f}",
               "-vf", vf, "-an",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not Path(dest).exists():
        raise RuntimeError(f"切碎片失败 {src}@{start:.1f}s："
                           f"{(proc.stderr or '').strip().splitlines()[-1:]}")


def process_whole_file(src, dest, subtitle_mode=DEFAULT_SUBTITLE_MODE,
                       subtitle_ratio=DEFAULT_SUBTITLE_RATIO,
                       keep_audio=False):
    """整段处理一个现成文件（主要给 --intro-file 用）：去字幕 + 统一成
    1080x1920，不截时长。subtitle_mode=none 时直接流复制，不重编码。"""
    if subtitle_mode == "none":
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c", "copy", str(dest)],
            capture_output=True, text=True, timeout=300)
    else:
        vf = (subtitle_vf(subtitle_mode, subtitle_ratio) +
              f"scale={W}:{H}:force_original_aspect_ratio=increase,"
              f"crop={W}:{H},setsar=1,fps={FPS}")
        args = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p"]
        args += ["-c:a", "aac", "-b:a", "128k"] if keep_audio else ["-an"]
        args.append(str(dest))
        proc = subprocess.run(args, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not Path(dest).exists():
        raise RuntimeError(f"处理开头文件失败 {src}："
                           f"{(proc.stderr or '').strip().splitlines()[-1:]}")


def concat_clips(clips, dest):
    """concat demuxer 拼接（所有片已统一编码参数，直接流复制）。用于 sequential 硬切。"""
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


def xfade_concat(clips, dest, clip_len, fade, keep_audio=False):
    """xfade 交叉淡化拼接：相邻碎片重叠 fade 秒淡入淡出。

    n 片、每片 clip_len 秒、淡化 fade 秒，成品时长 = n*clip_len - (n-1)*fade。
    keep_audio 时音频也用 acrossfade 同样淡化；否则只拼视频。
    """
    n = len(clips)
    if n == 1:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(clips[0]),
             "-c", "copy", str(dest)],
            capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"单片输出失败：{(proc.stderr or '').strip()}")
        return
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for c in clips:
        cmd += ["-i", str(c)]
    step = clip_len - fade
    parts, vlabel = [], "0:v"
    for k in range(1, n):
        out = f"x{k}"
        parts.append(f"[{vlabel}][{k}:v]xfade=transition=fade:duration={fade}:"
                     f"offset={k * step:.3f}[{out}]")
        vlabel = out
    if keep_audio:
        alabel = "0:a"
        for k in range(1, n):
            out = f"a{k}"
            parts.append(f"[{alabel}][{k}:a]acrossfade=d={fade}[{out}]")
            alabel = out
        cmd += ["-filter_complex", ";".join(parts),
                "-map", f"[{vlabel}]", "-map", f"[{alabel}]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                str(dest)]
    else:
        cmd += ["-filter_complex", ";".join(parts),
                "-map", f"[{vlabel}]", "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not Path(dest).exists():
        raise RuntimeError(f"xfade 拼接失败：{(proc.stderr or '').strip().splitlines()[-3:]}")


# ---------------------------------------------------------------- 轻量画面特征


def _grab_frame(src, t, w=160, h=90):
    """取 src 在 t 秒处的一帧，返回 PIL 灰度图 + HSV 数组，失败返回 (None, None)。"""
    try:
        from PIL import Image
        import numpy as np
        out = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(src),
             "-frames:v", "1", "-vf", f"scale={w}:{h}",
             "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
            capture_output=True, timeout=30)
        if not out.stdout:
            return None, None
        img = Image.open(io.BytesIO(out.stdout)).convert("RGB")
        gray = np.asarray(img.convert("L"), dtype=float)
        hsv = np.asarray(img.convert("HSV"), dtype=float)
        return gray, hsv
    except Exception:
        return None, None


def clip_features(src, start, clip_len):
    """一个碎片的特征：首帧直方图/亮度、尾帧直方图/亮度、片内运动量。

    返回 None 表示取帧失败（该片仍可参与 sequential，不参与 smart 选片打分，
    打分时按平均分处理）。
    """
    import numpy as np
    g0, hsv0 = _grab_frame(src, start + 0.1)
    g1, hsv1 = _grab_frame(src, start + clip_len - 0.15)
    if g0 is None or g1 is None or hsv0 is None or hsv1 is None:
        return None

    def hist(hsv):
        h, _ = np.histogramdd(hsv.reshape(-1, 3), bins=(8, 4, 4),
                              range=((0, 256), (0, 256), (0, 256)))
        h = h.flatten().astype(float)
        return h / (h.sum() or 1)

    return {"start_hist": hist(hsv0), "start_bright": float(hsv0[..., 2].mean()),
            "end_hist": hist(hsv1), "end_bright": float(hsv1[..., 2].mean()),
            "motion": float(np.abs(g0 - g1).mean())}


def _hist_corr(a, b):
    import numpy as np
    if a.std() == 0 or b.std() == 0:
        return 1.0 if float(np.abs(a - b).max()) < 1e-9 else 0.0
    c = float(np.corrcoef(a, b)[0, 1])
    return max(-1.0, min(1.0, c))


def similarity(prev_feat, cand_feat):
    """上一个碎片尾帧 vs 候选碎片首帧：返回 (总分, 直方图相关, 亮度差)。

    总分 = 0.6 * 直方图相关归一 + 0.25 * 亮度接近 + 0.15 * 运动量接近。
    特征缺失时给 0.5 中性分。
    """
    if prev_feat is None or cand_feat is None:
        return 0.5, None, None
    corr = _hist_corr(prev_feat["end_hist"], cand_feat["start_hist"])
    hist_score = (corr + 1.0) / 2.0
    bright_diff = abs(prev_feat["end_bright"] - cand_feat["start_bright"])
    bright_score = 1.0 - min(1.0, bright_diff / 80.0)
    motion_diff = abs(prev_feat["motion"] - cand_feat["motion"])
    motion_score = 1.0 - min(1.0, motion_diff / 25.0)
    total = 0.6 * hist_score + 0.25 * bright_score + 0.15 * motion_score
    return total, round(corr, 3), round(bright_diff, 1)


# ---------------------------------------------------------------- 混剪


def prepare_shared(files, clip_len=DEFAULT_CLIP, workdir=None):
    """批量出片共用的一次性准备：列出所有碎片 + 提特征，只做一次。

    多条成片如果每条都重新提特征，10 条素材要提 3 遍，时间翻倍还
    超 Actions 时限。所以批量时先提一次特征、切过的碎片进缓存，
    后面每条成片只选片 + 拼，不管出几条，特征提取只跑一遍。
    返回 shared dict：all_clips / feats / cut_cache / workdir / sources。
    """
    files = [str(f) for f in files if Path(f).is_file()]
    if not files:
        raise ValueError("没有可用的源视频文件")
    workdir = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="mashup-"))
    workdir.mkdir(parents=True, exist_ok=True)
    shared = {"files": files, "workdir": workdir, "all_clips": [],
              "feats": {}, "cut_cache": {}, "sources": [],
              "intro_processed": None}
    for src in files:
        dur, w, h = probe(src)
        if not dur:
            print(f"  [跳过] 读不到时长：{src}")
            shared["sources"].append({"file": src, "ok": False, "error": "读不到时长"})
            continue
        n = int(dur // clip_len)
        for i in range(n):
            key = (src, round(i * clip_len, 2))
            shared["all_clips"].append(key)
            shared["feats"][key] = clip_features(src, i * clip_len, clip_len)
        shared["sources"].append({"file": src, "duration": round(dur, 2),
                                  "resolution": f"{w}x{h}" if w else "?",
                                  "clips": n, "ok": True})
        print(f"  {Path(src).name}：{dur:.1f}s -> {n} 片（已提特征）")
    if not shared["all_clips"]:
        raise ValueError("所有源视频都没切出碎片")
    return shared


def build_mashup(files, output, clip_len=DEFAULT_CLIP, target=DEFAULT_TARGET,
                 order="smart", fade=DEFAULT_FADE, keep_audio=False,
                 intro=None, intro_file=None, seed=None, workdir=None,
                 subtitle_mode=DEFAULT_SUBTITLE_MODE,
                 subtitle_ratio=DEFAULT_SUBTITLE_RATIO,
                 variant=0, shared=None, used_penalty=None):
    """核心流程：出一条成片。返回报告 dict。

    files: 源视频路径列表（按顺序）。
    intro: 开头视频文件（取前 clip_len 秒当开头）；不给就用 files[0] 的前 clip_len 秒。
    intro_file: 现成剪好的开头 mp4（整段直接拼在最前面，不再切，
      但同样先过一遍去字幕处理）。
    order: smart（AI 接龙 + xfade）或 sequential（按顺序取片，硬切）。
    fade: smart 时相邻碎片的交叉淡化秒数（默认 0.3）。
    keep_audio: False（默认）输出无音轨；True 保留原声。
    subtitle_mode: 去字幕模式，crop（默认，裁掉底部字幕区）/ blur（底部打码）
      / none（不处理）。subtitle_ratio：字幕区占画面高度比例，默认 0.13。
      切片时就去字幕，所有碎片 + 开头都走同一套滤镜，成品全程没字幕。
      注意：只去底部硬字幕；字幕在画面中间/顶部、或字幕区超过底部 13%
      的，裁不干净，改用 blur 或调大 subtitle_ratio。
    variant / shared / used_penalty：批量出片时用。shared 是 prepare_shared()
      做好的特征 + 切片缓存，多条成片共用，不重复提特征；used_penalty
      是前面几条成片用过的碎片计数，选片时给用过的扣分（每用过一次
      扣 0.18），所以后面几条会尽量用没用过的碎片，组合就不一样；
      variant 是第几条（0 起），seed 不同时每条的随机抖动也不同。
    """
    files = [str(f) for f in files if Path(f).is_file()]
    if not files:
        raise ValueError("没有可用的源视频文件")
    if not (MIN_TARGET <= target <= MAX_TARGET):
        raise ValueError(f"目标时长要在 {MIN_TARGET}~{MAX_TARGET} 秒之间")
    if clip_len < 0.5 or clip_len > 5:
        raise ValueError("碎片时长要在 0.5~5 秒之间")
    if order not in ("smart", "sequential"):
        raise ValueError("order 只能是 smart 或 sequential")
    if subtitle_mode not in SUBTITLE_MODES:
        raise ValueError(f"去字幕模式只能是 {SUBTITLE_MODES}")
    if not (0 < subtitle_ratio < 0.4):
        raise ValueError("字幕区比例要在 0~0.4 之间")
    if used_penalty is None:
        used_penalty = {}

    # 批量时特征只提一次：shared 没给就现做，给了就直接用
    if shared is None:
        shared = prepare_shared(files, clip_len, workdir)
    workdir = Path(shared["workdir"])
    all_clips = shared["all_clips"]
    feats = shared["feats"]
    cut_cache = shared["cut_cache"]
    files = shared["files"]
    # 每条成片的随机种子不同（seed 没给就按 variant 随机，保证条条不一样）
    eff_seed = (seed + variant * 7919) if seed is not None else None
    rng = random.Random(eff_seed)

    report = {"sources": shared["sources"], "intro": {}, "clips_used": [], "reused": 0,
              "target": target, "clip_len": clip_len, "order": order,
              "variant": variant,
              "features": FEATURE_DESC,
              "audio": "kept" if keep_audio else "muted (default, no audio track)",
              "subtitles": ({"mode": subtitle_mode, "zone": "bottom",
                             "height_ratio": subtitle_ratio,
                             "note": ("cropped bottom 13% then scaled to fill"
                                      if subtitle_mode == "crop" else
                                      "blurred bottom zone" if subtitle_mode == "blur"
                                      else "kept as-is")}
                            if subtitle_mode != "none" else
                            {"mode": "none", "note": "kept as-is"}),
              "transitions": ({"type": "xfade", "duration": fade}
                              if order == "smart" else {"type": "hard-cut"})}

    def get_clip(key):
        """选中后才切这片，带缓存（批量时多条成片共用同一缓存，
        同一片只切一次）；切失败抛错由调用方处理。"""
        if key in cut_cache:
            return cut_cache[key]
        src, start = key
        dest = workdir / f"clip_{len(cut_cache):03d}.mp4"
        cut_clip(src, start, clip_len, dest, keep_audio,
                 subtitle_mode, subtitle_ratio)
        cut_cache[key] = str(dest)
        return str(dest)

    # 2. 开头：intro_file 整段用；否则取 intro 或 files[0] 的前 clip_len 秒
    timeline = []
    if intro_file and Path(intro_file).is_file():
        idur, _, _ = probe(intro_file)
        # 现成开头也要去字幕：先处理一遍再拼，不直接用原文件；
        # 批量时只处理一次，后面几条直接复用
        if shared.get("intro_processed") and Path(shared["intro_processed"]).is_file():
            intro_processed = shared["intro_processed"]
        else:
            intro_processed = str(workdir / "intro_file_processed.mp4")
            process_whole_file(intro_file, intro_processed,
                               subtitle_mode, subtitle_ratio, keep_audio)
            shared["intro_processed"] = intro_processed
        timeline.append(str(intro_processed))
        intro_feat = clip_features(intro_file, 0, idur or clip_len)
        intro_key = None
        report["intro"] = {"mode": "file", "file": str(intro_file),
                           "duration": round(idur or 0, 2)}
    else:
        # 批量时开头也要轮换：每条用不同的源开头（第 1 条用源 1 的 0 秒，
        # 第 2 条用源 2 的 0 秒，第 3 条用源 1 的第 2 片……），
        # 否则几条成片开头永远是同一片（run #7 的 3 条就全是抖音 @2s）。
        # 显式 --intro 时按用户指定的来，不轮换。
        if intro:
            intro_src, intro_start = intro, 0.0
        else:
            n_src = len(files)
            intro_src = files[variant % n_src]
            intro_start = (variant // n_src) * clip_len
            if (str(intro_src), round(intro_start, 2)) not in all_clips:
                intro_src, intro_start = files[0], 0.0
        idest = workdir / f"intro_{variant}.mp4"
        cut_clip(intro_src, intro_start, clip_len, idest, keep_audio,
                 subtitle_mode, subtitle_ratio)
        timeline.append(str(idest))
        intro_key = (str(intro_src), round(intro_start, 2))
        intro_feat = feats.get(intro_key) or clip_features(intro_src, intro_start, clip_len)
        report["intro"] = {"mode": "first_clip", "file": str(intro_src),
                           "start": intro_start, "duration": clip_len}

    # 3. 选片
    #    开头那片本身就是 all_clips 里 (intro_src, 0) 这一片，候选池跳过它，
    #    避免开头重复出现两次。
    pool = list(all_clips)
    if intro_key:
        pool = [c for c in pool if c != intro_key]
    if not pool:
        pool = list(all_clips)

    if order == "smart":
        # 贪心接龙：每步选和上片尾帧最接得上的候选，同时保证每个源都出镜、
        # 同一源不连续超过 MAX_SAME_SOURCE_RUN 片。
        n_total = math.ceil((target - fade) / (clip_len - fade))
        n_need = max(1, n_total - 1)  # 开头已占 1 片
        picked = []  # (src, start, path, score, corr, bright_diff)
        used_keys = set()
        last_feat = intro_feat
        last_src = report["intro"]["file"]
        run = 1  # 当前源连续片数（开头算 1 片）
        covered = {report["intro"]["file"]}
        all_srcs = {c[0] for c in pool}
        while len(picked) < n_need:
            remaining_slots = n_need - len(picked)
            uncovered = all_srcs - covered
            cands = pool
            if uncovered and remaining_slots <= len(uncovered):
                # 剩下的位置刚够让没出镜的源各出 1 片，强制只从这些源里选
                cands = [c for c in pool if c[0] in uncovered]
            if not cands:
                cands = pool
            # 批量去重（硬规则）：前面几条用过的碎片，只要剩下没用过的
            # 还够填满剩余位置，就直接不考虑用过的——只靠以前的软扣分
            # （每用过一次扣 0.18）挡不住相似度高的片，run #7 的 3 条
            # 就是这么重合的。没用过的不够了才允许复用。
            unused = [c for c in cands if used_penalty.get(c, 0) == 0]
            if len(unused) >= remaining_slots:
                cands = unused
            # 同一源连续超上限的先排除（除非没别的可选）
            if run >= MAX_SAME_SOURCE_RUN:
                alt = [c for c in cands if c[0] != last_src]
                if alt:
                    cands = alt
            best, best_score = None, -1.0
            for c in cands:
                if c in used_keys and len(cands) > 1:
                    continue
                s, corr, bd = similarity(last_feat, feats.get(c))
                s += rng.random() * 0.01  # 平局时随手一抖，seed 可复现
                if c[0] == last_src:
                    s -= 0.12  # 同源连续小扣分，鼓励换源
                # 批量去重：前面几条成片用过的碎片扣分（每用过一次扣 0.18，
                # 最多扣 3 次），后面几条就尽量用没用过的碎片，组合才不一样
                s -= 0.18 * min(used_penalty.get(c, 0), 3)
                if s > best_score:
                    best, best_score = c, s
            if best is None:  # 候选池耗尽，允许复用
                pool = [c for c in all_clips
                        if intro_key is None or c != intro_key]
                report["reused"] += 1
                used_keys.clear()
                continue
            s, corr, bd = similarity(last_feat, feats.get(best))
            picked.append((best[0], best[1], round(s, 3), corr, bd))
            used_keys.add(best)
            last_feat = feats.get(best) or last_feat
            run = run + 1 if best[0] == last_src else 1
            last_src = best[0]
            covered.add(best[0])
        for src, start, s, corr, bd in picked:
            timeline.append(get_clip((src, start)))
            used_penalty[(src, start)] = used_penalty.get((src, start), 0) + 1
            report["clips_used"].append(
                {"source": Path(src).name, "start": start, "score": s,
                 "hist_corr": corr, "brightness_diff": bd,
                 "reason": (f"接上片尾帧：画面相似度 {corr}、亮度差 {bd}，"
                            f"综合分 {s}（满分 1.0）")})
    else:
        # sequential 老行为：按顺序取片，硬切；批量时每条从不同位置起，
        # 不然几条会一模一样
        need = target - clip_len
        n_need = math.ceil(need / clip_len)
        picked, i = [], (variant * n_need) % max(1, len(pool))
        while len(picked) < n_need:
            if i >= len(pool):
                i = 0
                report["reused"] += 1
            picked.append(pool[i])
            i += 1
        for src, start in picked:
            timeline.append(get_clip((src, start)))
            used_penalty[(src, start)] = used_penalty.get((src, start), 0) + 1
            report["clips_used"].append({"source": Path(src).name, "start": start})

    # 4. 拼接；多出 target 的尾巴截掉
    merged = workdir / "merged.mp4"
    if order == "smart":
        xfade_concat(timeline, merged, clip_len, fade, keep_audio)
    else:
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


def build_batch(files, output, count=1, **kwargs):
    """批量出片：同一批素材，一次出 count 条不同组合的成片。

    output 是成品路径模板：count=1 时就是它本身（output/final.mp4）；
    count>1 时在同目录下出 final_1.mp4、final_2.mp4……，报告同名 .report.json。
    特征只提一次、切过的碎片只切一次，所以出 3 条比单条重复跑 3 次
    快得多；每条之间用 used_penalty 去重 + 不同 seed，组合不一样。
    返回 reports 列表（每条一份报告）。count 超过组合数时碎片会复用，
    报告里 reused 会写明；素材太少还硬要很多条，条条会越来越像，
    建议 count <= 碎片总数 / 每条碎片数。
    """
    if count < 1 or count > 10:
        raise ValueError("批量条数要在 1~10 之间")
    if count == 1:
        return [build_mashup(files, output, **kwargs)]
    out_path = Path(output)
    stem, suffix = out_path.stem, out_path.suffix or ".mp4"
    shared = prepare_shared(files, kwargs.get("clip_len", DEFAULT_CLIP),
                            kwargs.get("workdir"))
    # 素材池上限（run #7 的教训）：池子里一共才 N 片碎片，每条成片要
    # M 片（开头 1 片 + 正文），不重合最多只能出 N//M 条。以前不管
    # 池子多小都硬出 count 条，结果条条是同一批片段换顺序。
    # 现在直接限产：只出能不重合的条数，少出的在报告和控制台里明说
    # 原因 + 要加多少链接才能出满。
    clip_len = kwargs.get("clip_len", DEFAULT_CLIP)
    target = kwargs.get("target", DEFAULT_TARGET)
    fade = kwargs.get("fade", DEFAULT_FADE)
    order = kwargs.get("order", "smart")
    if order == "smart":
        need_per_video = math.ceil((target - fade) / (clip_len - fade))
    else:
        need_per_video = math.ceil(target / clip_len)
    total_clips = len(shared["all_clips"])
    max_distinct = max(1, total_clips // need_per_video)
    pool_warning = None
    if count > max_distinct:
        pool_warning = {
            "requested_count": count, "delivered_count": max_distinct,
            "pool_clips": total_clips, "clips_per_video": need_per_video,
            "max_distinct_videos": max_distinct,
            "reason": (f"素材池只有 {total_clips} 片，每条要 {need_per_video} 片，"
                       f"不重合最多出 {max_distinct} 条；要出 {count} 条不重合的，"
                       f"至少再贴 {math.ceil((count * need_per_video - total_clips) / max(1, total_clips // max(1, len(shared['files']))))} 条能正常下载的链接"
                       f"（按每条约 {total_clips // max(1, len(shared['files']))} 片算）"),
        }
        print(f"\n⚠ 素材不够出 {count} 条不重合的：池子 {total_clips} 片，"
              f"每条要 {need_per_video} 片，最多 {max_distinct} 条不重合，"
              f"这次只出 {max_distinct} 条，多的那几条本来也只会是同一批"
              f"片段换顺序。想出满 {count} 条，再贴几条能正常下载的链接。")
        count = max_distinct
    used_penalty = {}
    reports = []
    for v in range(count):
        dest = out_path.parent / f"{stem}_{v + 1}{suffix}"
        print(f"\n-- 第 {v + 1}/{count} 条 --")
        rep = build_mashup(files, dest, variant=v, shared=shared,
                           used_penalty=used_penalty, **kwargs)
        if pool_warning:
            rep["pool_warning"] = pool_warning
        # 不同条之间重复了多少片（和前面所有条比），写进报告方便核对
        prev = set()
        for r in reports:
            prev |= {(c["source"], c["start"]) for c in r["clips_used"]}
        cur = {(c["source"], c["start"]) for c in rep["clips_used"]}
        rep["overlap_with_previous"] = {
            "shared_clips": len(cur & prev), "total_clips": len(cur)}
        reports.append(rep)
    return reports


# ---------------------------------------------------------------- CLI


def main():
    ap = argparse.ArgumentParser(description="抖音带货混剪：碎片 + AI 接龙 + 交叉淡化 -> 14~20 秒竖屏视频")
    ap.add_argument("--files", nargs="+", help="本地源视频文件（一个或多个）")
    ap.add_argument("--urls", help="每行一条链接的文本文件（先下载再混剪）")
    ap.add_argument("--output", default="output/final.mp4", help="成品路径（默认 output/final.mp4）")
    ap.add_argument("--clip", type=float, default=DEFAULT_CLIP, help="碎片时长秒（默认 2）")
    ap.add_argument("--target", type=float, default=DEFAULT_TARGET,
                    help="目标时长秒，14~20（默认 18）")
    ap.add_argument("--order", choices=["smart", "sequential"],
                    default="smart",
                    help="选片：smart=AI 接龙+交叉淡化（默认）/ sequential=按顺序取片硬切")
    ap.add_argument("--fade", type=float, default=DEFAULT_FADE,
                    help="smart 时相邻碎片交叉淡化秒数（默认 0.3）")
    ap.add_argument("--keep-audio", action="store_true",
                    help="保留原声（默认输出无音轨）")
    ap.add_argument("--remove-subtitles", choices=list(SUBTITLE_MODES),
                    default=DEFAULT_SUBTITLE_MODE,
                    help="拼的时候去字幕：crop=裁掉底部字幕区（默认，字幕彻底没了）/ "
                         "blur=底部字幕区打码 / none=不处理保留原字幕")
    ap.add_argument("--subtitle-ratio", type=float, default=DEFAULT_SUBTITLE_RATIO,
                    help="字幕区占画面高度比例（默认 0.13，即底部 13%%）；字幕很高就调大，"
                         "比如 0.18；字幕很矮就调小，比如 0.08")
    ap.add_argument("--intro", help="开头视频文件（取前 clip 秒；不给就用第一个源视频的前 2 秒）")
    ap.add_argument("--intro-file", help="现成剪好的开头 mp4（整段直接拼最前面）")
    ap.add_argument("--seed", type=int, default=None, help="随机种子（平局时可复现）")
    ap.add_argument("--count", type=int, default=1,
                    help="一次出几条成片（1~10，默认 1）：同一批素材，特征只提一次，"
                         "每条用不同组合拼，--output 是模板，count>1 时出 "
                         "final_1.mp4、final_2.mp4……")
    ap.add_argument("--cookies", help="下载时用的 cookie 文件（见 download.py）")
    args = ap.parse_args()

    files = list(args.files or [])
    failed_downloads = []
    if args.urls:
        from download import download_all
        # 按任意空白 / 逗号 / 分号 / 竖线切分：链接可以一行一个，也可以用空格、
        # 逗号隔开贴在一行（手机上 GitHub 输入框是单行，换行会被折成空格，
        # 所以分隔符越宽越好认）；paste.html 里粘贴后会逐条显示成卡片再复制
        import re as _re
        urls = [t for t in _re.split(r"[\s,;，；|]+", Path(args.urls).read_text(encoding="utf-8"))
                if t.strip() and t.strip().startswith("http") and not t.strip().startswith("#")]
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

    if args.count < 1 or args.count > 10:
        ap.error("--count 要在 1~10 之间")
    sub_note = (f" / 去字幕 {args.remove_subtitles}（底部 {args.subtitle_ratio:.0%}）"
                if args.remove_subtitles != "none" else " / 不去字幕")
    print(f"混剪 {len(files)} 个源视频：碎片 {args.clip}s / 目标 {args.target}s / {args.order}"
          f"{' / 保留原声' if args.keep_audio else ' / 无原声'}{sub_note}"
          f" / 一次出 {args.count} 条")
    reports = build_batch(files, args.output, count=args.count,
                          clip_len=args.clip,
                          target=args.target, order=args.order, fade=args.fade,
                          keep_audio=args.keep_audio,
                          intro=args.intro, intro_file=args.intro_file,
                          seed=args.seed,
                          subtitle_mode=args.remove_subtitles,
                          subtitle_ratio=args.subtitle_ratio)
    for report in reports:
        report["failed_downloads"] = [
            {"url": f["url"], "platform": f["platform"], "error": f["error"]}
            for f in failed_downloads]
        out = report["output"]
        print(f"\n✓ 成品：{out['file']}（{out['duration']}s，{out['resolution']}，"
              f"{out['size_kb']} KB），共 {len(report['clips_used'])} 个碎片"
              f"{'，复用了 ' + str(report['reused']) + ' 轮' if report['reused'] else ''}"
              + (f"，和前面条重合 {report['overlap_with_previous']['shared_clips']}/"
                 f"{report['overlap_with_previous']['total_clips']} 片"
                 if "overlap_with_previous" in report else ""))
        rep_path = Path(out["file"]).with_suffix(".report.json")
        rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  报告：{rep_path}")
    if failed_downloads:
        sys.exit(2)  # 成品出了，但有链接没下下来，退出码 2 提醒


if __name__ == "__main__":
    main()
