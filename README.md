# 抖音带券混剪流水线

贴视频链接 → 去水印下载 → 切 2 秒碎片 → 固定 2 秒开头 + 拼接 → 14~20 秒竖屏成品。

给抖音视频带券项目用的自动工具：找好素材链接贴进来，点一下生成，
成品就是能直接发抖音的 1080x1920 竖屏 mp4。

## 怎么跑

```bash
pip install -r requirements.txt   # 只要 requests；yt-dlp 是备选，不装也行
python3 web_ui.py                 # 打开 http://localhost:8000
```

或命令行：

```bash
# 链接文件每行一条
python3 mashup.py --urls urls.txt --output output/final.mp4
# 本地视频直接混剪
python3 mashup.py --files a.mp4 b.mp4 c.mp4 --target 18 --order shuffle
# 只下载不混剪
python3 download.py --urls urls.txt --out downloads/
```

## 流水线干了什么

1. **下载**：调用户博客上的 short_videos 聚合接口
   `https://blog.deeptop.top/short_videos/api/sv.php?url=链接` 拿无水印直链，
   免登录、免安装。抖音、快手、小红书、B 站、微博、今日头条都能用。
   下载失败的链接会逐条报出来，不悄悄跳过。
2. **切碎片**：每个源视频按 2 秒切（可配 0.5~5 秒），每片重编码统一成
   1080x1920、30fps、H.264 + AAC。
3. **固定开头**：开头固定 2 秒，默认取第一个源视频的前 2 秒；
   也可以上传/指定一个开头视频。
4. **拼接**：按顺序或随机拼碎片，凑满目标时长（默认 18 秒，可配 14~20 秒）。
   素材不够就循环复用，并在报告里写明复用了几轮。
5. **输出**：`output/final.mp4`（1080x1920）+ 同名 `.report.json`
   （用了哪些源、哪些碎片、失败情况）。

## 各平台去水印结论（2026-12-08 实测）

| 平台 | 能不能下 | 怎么下的 | 要不要登录/cookie |
| --- | --- | --- | --- |
| 抖音 | ✅ 能 | 博客 short_videos 聚合接口，原画直链 | 不用 |
| 快手 | ✅ 能 | 同上 | 不用 |
| 小红书 | ✅ 能 | 同上，优先取 originVideoKey 原片 | 不用 |
| 视频号 | ❌ 接口不支持 | 见下 | — |
| B 站 / 微博 / 今日头条 | ✅ 能 | 同上 | 不用 |

**视频号最难，如实说**：short_videos 项目本身不支持视频号（支持列表里没有），
聚合接口也解析不了。变通办法：先用微信小程序 `kg百宝箱` 把视频下到手机，
再走“本地文件”通道（网页上传开头视频旁边的思路，或命令行 `--files`）。
视频号直链有强防盗链和登录态要求，不建议硬绕。

**三个坑（用户教程里的，已在代码里处理）**：
- 小红书原片：本部署的返回 JSON 里没有 `originVideoKey` / `masterUrl`
  字段（那是小红书原始接口内部字段，部署已抽象掉），`data.url` 本身
  就是原片无水印直链，代码里仍优先找 `originVideoKey`、找不到就用 `data.url`；
  另注意：小红书用不带参数的 `explore/<id>` plain 链接最稳，
  带 `xsec_token` 的 `discovery/item` 链接过期后会 404；
- 下载直链时 Referer 按平台给对，不然 CDN 返 403；
- 小红书原片经常是 HEVC（H.265），下载后自动转码成 H.264 再切再拼。

## 实测记录（2026-12-08，本地跑通）

- 抖音 `https://www.douyin.com/video/7524551635189878050`：解析成功，
  原画直链 H.264，196.8 秒、720x1280、25 MB。
- 快手 `https://v.kuaishou.com/KuPc5nPF`：解析成功，30.3 秒、720x960、4.9 MB
  （首版有个小 bug：快手返回的作者是字符串不是对象，已修）。
- 小红书 `https://www.xiaohongshu.com/explore/68df76d5000000000400513e`：
  解析成功，原片 HEVC 55.9 秒、1080x1920、69 MB，自动转 H.264 后 44 MB。
- 端到端成品：`output/final_real.mp4`，18.02 秒、1080x1920、H.264、3.5 MB，
  用了 8 个 2 秒碎片（抖音 98 片 + 小红书 27 片里取的），无复用。
  全程约 7 分钟（主要是长视频切 125 片逐片重编码；短素材会快很多）。
- 详细测试记录（含失败链接和报错原文）：
  `~/workspace/douyin-mashup-test/TEST_REPORT.md`

## 链接怎么拿（各平台）

- **抖音**：打开视频 → 分享 → 复制链接（`https://v.douyin.com/xxx/`）。
- **快手**：打开视频 → 分享 → 复制链接。
- **小红书**：打开笔记 → 分享 → 复制链接（链接自带 `xsec_token`，直接贴就行）。
- **视频号**：暂不支持直接贴链接，先用小程序下载再传本地文件。

## 下载失败怎么办

- 提示“解析接口报错”：链接可能删了、私密了，或博客接口临时挂了；
  换条链接试试，或等一会再试。
- 提示“直链下载失败（403）”：CDN 防盗链，换个时间再试，或换条链接。
- 提示“视频号不在支持列表”：按上面视频号办法走本地文件。
- 接口整体挂了：命令行加 `--fallback-ytdlp` 可用 yt-dlp 备选
  （需 `pip install yt-dlp`；抖音/快手备选也常失效，不保证）。

## 文件

| 文件 | 干嘛的 |
| --- | --- |
| `download.py` | 去水印下载（调博客聚合接口 + HEVC 转码） |
| `mashup.py` | 切碎片 + 固定开头 + 拼接（命令行入口） |
| `web_ui.py` | 网页界面（贴链接、点生成、下载成品） |
| `download_ytdlp_fallback.py` | yt-dlp 备选（默认关闭） |
| `docs/TUTORIAL.md` | 新手教程 |

依赖：ffmpeg / ffprobe（必须），Python 3.10+，requests。
致谢：去水印解析用用户自部署的开源项目
[jiuhunwl/short_videos](https://github.com/jiuhunwl/short_videos)（MIT）。
