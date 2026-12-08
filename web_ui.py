#!/usr/bin/env python3
"""douyin-mashup 网页界面：贴链接 -> 点生成 -> 下载成品.

只用 Python 标准库（http.server），不用装 Flask。
启动：python3 web_ui.py ，打开 http://localhost:8000

页面功能：
- 链接框：一次贴多条（每行一条），抖音/快手/小红书/视频号都行
- 选项：目标时长（14~20 秒，默认 18）、碎片时长（默认 2 秒）、
  AI 接龙（默认，按画面相似度接片 + 0.3 秒交叉淡化）/ 顺序硬切、
  开头视频（可选上传一个 mp4，不传就用第一个源视频前 2 秒）；
  默认输出无原声，勾选“保留原声”才留原声
- 点“生成”后后台跑流水线，页面轮询进度；完成显示成品下载链接、
  时长/分辨率/碎片数；下载失败的链接逐条列出来。
"""
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "output"
DL_DIR = ROOT / "downloads"
JOBS = {}

PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>抖音带券混剪</title>
<style>
*{box-sizing:border-box} body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#111;color:#eee;padding:16px;max-width:640px;margin:0 auto}
h1{font-size:20px;margin:8px 0 4px} p.sub{color:#999;font-size:13px;margin:0 0 16px}
label{display:block;font-size:14px;margin:14px 0 6px;color:#ccc}
textarea,input[type=number],select{width:100%;background:#222;border:1px solid #444;color:#eee;border-radius:8px;padding:10px;font-size:15px}
textarea{height:120px;resize:vertical}
.row{display:flex;gap:10px}.row>div{flex:1}
button{width:100%;background:#fe2c55;color:#fff;border:0;border-radius:10px;padding:14px;font-size:17px;margin-top:20px;cursor:pointer}
button:disabled{background:#555}
#status{margin-top:16px;font-size:14px;line-height:1.7;white-space:pre-wrap;word-break:break-all}
#status .ok{color:#4ade80}#status .bad{color:#f87171}
a.dl{display:block;background:#222;border:1px solid #444;border-radius:8px;padding:12px;margin-top:10px;color:#7dd3fc;text-decoration:none}
small{color:#888}
</style></head><body>
<h1>🎬 抖音带券混剪</h1>
<p class="sub">贴视频链接 → 去水印下载 → 切 2 秒碎片 → 固定开头 + 拼接 → 14~20 秒竖屏成品</p>
<form id="f">
<label>视频链接（每行一条，抖音 / 快手 / 小红书 / 视频号）</label>
<textarea name="urls" id="urls" placeholder="https://v.douyin.com/xxxx/&#10;https://www.xiaohongshu.com/explore/xxx"></textarea>
<div id="chips" style="margin-top:8px;display:flex;flex-direction:column;gap:6px"></div>
<small>粘贴后下面会逐条显示成卡片：每条一个框，带编号和平台，数一下卡片数就知道贴了几条，不会糊成一团；空格、逗号、分号隔开也认。</small>
<div class="row">
<div><label>目标时长（秒）</label><input type="number" name="target" value="18" min="14" max="20" step="1"></div>
<div><label>碎片时长（秒）</label><input type="number" name="clip" value="2" min="0.5" max="5" step="0.5"></div>
<div><label>选片方式</label><select name="order"><option value="smart" selected>AI 接龙（推荐）</option><option value="sequential">按顺序硬切</option></select></div>
</div>
<div class="row">
<div><label>一次出几条成片</label><input type="number" name="count" value="1" min="1" max="10" step="1"></div>
</div>
<small>一次出多条：同一批素材，特征只提一次，每条用不同组合拼（前面条用过的碎片后面扣分），出 final_1、final_2……；素材越多组合越多，条条越不一样。一次出 3 条大概比单条多花一倍时间。</small>
<label>去字幕（拼的时候就去，不用事后修）</label>
<select name="remove_subtitles">
<option value="crop" selected>裁掉底部字幕（推荐，字幕彻底没了）</option>
<option value="blur">底部字幕打码（画面全保留，留一条模糊带）</option>
<option value="none">不处理，保留原字幕</option>
</select>
<small>默认裁掉底部 13%（口播字幕一般在那）；字幕很高就改下面比例。注意：产品/价格如果正好在底部，会被一起裁掉，那种就选打码。</small>
<div class="row">
<div><label>字幕区高度占比</label><input type="number" name="subtitle_ratio" value="0.13" min="0.05" max="0.3" step="0.01"></div>
</div>
<label><input type="checkbox" name="keep_audio" value="1" style="width:auto"> 保留原声（默认不保留，成品无音轨）</label>
<label>开头视频（可选，不传就用第一个源视频的前 2 秒）</label>
<input type="file" name="intro" accept="video/*">
<button type="submit" id="go">开始生成</button>
</form>
<div id="status"></div>
<script>
const f=document.getElementById('f'),st=document.getElementById('status'),go=document.getElementById('go');
const urlsEl=document.getElementById('urls'),chipsEl=document.getElementById('chips');
function plat(u){if(u.includes('douyin'))return '抖音';if(u.includes('kuaishou'))return '快手';if(u.includes('xiaohongshu'))return '小红书';if(u.includes('weixin')||u.includes('channels'))return '视频号';return '未知平台';}
function renderChips(){
  const parts=(urlsEl.value||'').split(/[\\s,;，；|]+/).filter(s=>s.trim());
  if(!parts.length){chipsEl.innerHTML='';return;}
  chipsEl.innerHTML='<div style="color:#999;font-size:13px">已识别 '+parts.length+' 条：</div>'+parts.map((u,i)=>{
    const ok=u.startsWith('http');
    return '<div style="background:#222;border:1px solid '+(ok?'#444':'#f87171')+';border-radius:8px;padding:8px 10px;font-size:13px;word-break:break-all"><b style="color:#fe2c55">'+(i+1)+' · '+plat(u)+'</b><br>'+u+(ok?'':'<br><span style="color:#f87171">这条不是链接，检查一下</span>')+'</div>';
  }).join('');
}
urlsEl.addEventListener('input',renderChips); urlsEl.addEventListener('paste',()=>setTimeout(renderChips,50));
f.addEventListener('submit',async e=>{
  e.preventDefault(); go.disabled=true; go.textContent='生成中…';
  st.innerHTML='正在下载链接…';
  const fd=new FormData(f);
  const r=await fetch('/generate',{method:'POST',body:fd});
  const d=await r.json();
  if(!d.job){st.innerHTML='<span class="bad">启动失败：'+(d.error||'未知')+'</span>';go.disabled=false;go.textContent='开始生成';return;}
  const poll=setInterval(async()=>{
    const j=await (await fetch('/status?id='+d.job)).json();
    st.innerHTML=j.log||'处理中…';
    if(j.done){clearInterval(poll);go.disabled=false;go.textContent='开始生成';
      const outs=j.outputs&&j.outputs.length?j.outputs:(j.output?[{name:j.output,duration:j.duration,resolution:j.resolution,clips:j.clips}]:[]);
      outs.forEach(o=>{st.innerHTML+=`\\n<a class="dl" href="/output/${o.name}">⬇ 下载成品 ${o.name}（${o.duration}s · ${o.resolution} · ${o.clips} 个碎片）</a>`;});
      if(j.failed&&j.failed.length){st.innerHTML+='\\n<span class="bad">下载失败的链接：\\n'+j.failed.map(x=>'• '+x.url+'\\n  '+x.error).join('\\n')+'</span>';}
    }
  },1500);
});
</script></body></html>
"""


def run_job(job_id, urls, target, clip, order, keep_audio, intro_path,
            subtitle_mode="crop", subtitle_ratio=0.13, count=1):
    """后台跑：下载 -> 混剪 -> 写状态。"""
    log = []
    JOBS[job_id] = {"done": False, "log": "", "output": None, "outputs": [],
                    "failed": []}

    def say(msg):
        log.append(msg)
        JOBS[job_id]["log"] = "\n".join(log)

    try:
        from download import download_all
        from mashup import build_batch
        say(f"收到 {len(urls)} 条链接，开始下载…")
        ok_list, fail_list = download_all(urls, DL_DIR)
        JOBS[job_id]["failed"] = [
            {"url": f["url"], "error": f["error"]} for f in fail_list]
        if fail_list:
            say(f"⚠ {len(fail_list)} 条下载失败（见下方），继续用成功的混剪")
        files = [r["file"] for r in ok_list]
        if not files:
            say("✗ 没有下载成功的视频，无法混剪")
            JOBS[job_id]["done"] = True
            return
        say(f"下载成功 {len(files)} 条，开始切碎片、拼接（一次出 {count} 条）…")
        out_name = f"final_{job_id[:8]}.mp4"
        reports = build_batch(files, OUT_DIR / out_name, count=count,
                              clip_len=clip, target=target, order=order,
                              keep_audio=keep_audio, intro=intro_path,
                              subtitle_mode=subtitle_mode,
                              subtitle_ratio=subtitle_ratio)
        outs = []
        for i, report in enumerate(reports, 1):
            o = report["output"]
            name = Path(o["file"]).name
            outs.append({"name": name, "duration": o["duration"],
                         "resolution": o["resolution"],
                         "clips": len(report["clips_used"])})
            say(f"✓ 成品 {i}：{name}（{o['duration']}s · {o['resolution']} · "
                f"{o['size_kb']} KB · {len(report['clips_used'])} 个碎片"
                + ("（复用了 %d 轮）" % report["reused"] if report["reused"] else "")
                + (f"，和前面条重合 {report['overlap_with_previous']['shared_clips']}/"
                   f"{report['overlap_with_previous']['total_clips']} 片"
                   if "overlap_with_previous" in report else "") + "）")
        JOBS[job_id].update({"outputs": outs, "output": outs[0]["name"],
                             "duration": outs[0]["duration"],
                             "resolution": outs[0]["resolution"],
                             "clips": outs[0]["clips"]})
    except Exception as e:  # noqa: BLE001 - 报错写进状态页，不炸服务
        say(f"✗ 失败：{e}")
    JOBS[job_id]["done"] = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path)
        if p.path in ("/", "/index.html"):
            self._send(200, PAGE)
        elif p.path == "/status":
            job_id = parse_qs(p.query).get("id", [""])[0]
            self._send(200, json.dumps(JOBS.get(job_id, {"done": True, "log": "任务不存在"}),
                                       ensure_ascii=False),
                       "application/json")
        elif p.path.startswith("/output/"):
            f = OUT_DIR / Path(p.path[8:]).name
            if f.is_file():
                self._send(200, f.read_bytes(), "video/mp4")
            else:
                self._send(404, "not found", "text/plain")
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self):
        if urlparse(self.path).path != "/generate":
            self._send(404, "not found", "text/plain")
            return
        import cgi
        form = cgi.FieldStorage(self.rfile, self.headers,
                                environ={"REQUEST_METHOD": "POST",
                                         "CONTENT_TYPE": self.headers.get("Content-Type")})
        import re as _re
        # 手机上贴进来的链接经常糊成一行：按空白/逗号/分号/竖线都切分
        urls = [t.strip() for t in _re.split(r"[\s,;，；|]+", form.getvalue("urls") or "")
                if t.strip().startswith("http")]
        if not urls:
            self._send(200, json.dumps({"error": "先贴至少一条视频链接"},
                                       ensure_ascii=False), "application/json")
            return
        try:
            target = float(form.getvalue("target") or 18)
            clip = float(form.getvalue("clip") or 2)
            subtitle_ratio = float(form.getvalue("subtitle_ratio") or 0.13)
            count = int(form.getvalue("count") or 1)
        except ValueError:
            self._send(200, json.dumps({"error": "时长填数字"},
                                       ensure_ascii=False), "application/json")
            return
        count = max(1, min(10, count))
        order = form.getvalue("order") or "smart"
        subtitle_mode = form.getvalue("remove_subtitles") or "crop"
        if subtitle_mode not in ("crop", "blur", "none"):
            subtitle_mode = "crop"
        keep_audio = bool(form.getvalue("keep_audio"))
        intro_path = None
        item = form["intro"] if "intro" in form else None
        if item is not None and getattr(item, "filename", None):
            intro_path = str(DL_DIR / f"intro_{uuid.uuid4().hex[:8]}.mp4")
            DL_DIR.mkdir(parents=True, exist_ok=True)
            with open(intro_path, "wb") as f:
                f.write(item.file.read())
        job_id = uuid.uuid4().hex
        threading.Thread(target=run_job, args=(job_id, urls, target, clip,
                                               order, keep_audio, intro_path,
                                               subtitle_mode, subtitle_ratio, count),
                         daemon=True).start()
        self._send(200, json.dumps({"job": job_id}, ensure_ascii=False),
                   "application/json")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    DL_DIR.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"抖音带券混剪已启动：http://{args.host}:{args.port} （Ctrl+C 退出）")
    print("贴链接 -> 点生成 -> 下载成品 mp4")
    srv.serve_forever()
