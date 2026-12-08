# 新手教程：抖音带券混剪流水线

## 1. 准备

- 一台电脑（Windows / Mac / Linux 都行），装好 ffmpeg：
  - Windows：去 ffmpeg.org 下个 release，解压后把 `bin` 加到 PATH；
    不会加 PATH 就把 `ffmpeg.exe` 和 `ffprobe.exe` 拷到本工具目录里。
  - Mac：`brew install ffmpeg`
  - Linux：`sudo apt install ffmpeg`
- Python 3.10 以上，装依赖：`pip install -r requirements.txt`（requests、Pillow、numpy）
- 检查：`ffmpeg -version` 能出版本号，`python3 mashup.py --help` 能出帮助。

## 2. 找素材链接

1. 在抖音 / 快手 / 小红书 App 里找到想用的视频。
2. 点分享 → 复制链接。
3. 小红书链接里带一串 `xsec_token`，不用删，直接贴。
4. 一次多贴几条（建议 3~5 条，每条 10 秒以上），素材越多拼出来越不重复。

## 3. 手机用法：GitHub Actions 跑，不用电脑

电脑不在手边时，直接用手机让 GitHub 跑：

1. 手机打开 GitHub App（或浏览器上 github.com），进仓库
   `dijiafreedom/douyin-mashup`。
2. 点 **Actions** → **Mashup video** → **Run workflow**。
3. 填表：
   - **links**：贴视频链接，一行一个（抖音/快手/小红书；视频号不支持）。
   - **target**：目标时长，默认 18，14~20 都行。
   - **intro_mode**：开头模式，默认 `first`（第一个视频前 2 秒）；
     有固定开头就选 `link`，再在 **intro_url** 里贴开头视频链接。
   - **order**：选片模式，默认 `smart`（AI 接龙+交叉淡化）。
   - **keep_audio**：默认不勾（无原声）；想留原声再勾。
4. 点 **Run workflow**，等 3~5 分钟。
5. 回到这次运行的页面，往下翻到 **Artifacts**，下载
   `mashup-<编号>`，里面就是成品 mp4 + 报告 json。

注意两点：视频号链接跑不了（那条会失败，其他链接照常出片）；
artifact 只保留 **7 天**，跑完记得及时下载，过期就得重跑。
一次运行约 3~5 分钟，公开仓库不花钱。

## 4. 网页版：贴链接，点生成

```bash
python3 web_ui.py
```

打开 `http://localhost:8000`：

1. 链接框里贴链接，每行一条。
2. 目标时长默认 18 秒（抖音带券 14~20 秒都行，想短点改 14~16）。
3. 碎片默认 2 秒，不用改。
4. 选片默认“AI 接龙”：按画面相似度接片，交界处 0.3 秒交叉淡化，
   不会一眼看出是同一条视频顺切的；想按顺序硬切再选“按顺序硬切”。
5. 成品默认没有原声；想留原声勾上“保留原声”。
6. 开头视频不传也行，默认用第一个素材的前 2 秒当开头；
   有固定开场白就传一个 mp4 当开头。
6. 点“开始生成”，等一会，页面出现下载链接，点开就是成品。

成品在 `output/final_xxxx.mp4`，1080x1920 竖屏，直接发抖音。

## 5. 命令行版

```bash
# 链接写进 urls.txt，每行一条
python3 mashup.py --urls urls.txt --output output/final.mp4

# 本地视频直接混剪（已经下好的素材，默认 AI 接龙 + 交叉淡化，无原声）
python3 mashup.py --files 素材1.mp4 素材2.mp4 --target 20

# 想留原声，或按顺序硬切（老行为）
python3 mashup.py --files 素材1.mp4 素材2.mp4 --keep-audio --order sequential

# 指定开头视频
python3 mashup.py --files 素材1.mp4 素材2.mp4 --intro 开头.mp4

# 只要下载，不要混剪
python3 download.py --urls urls.txt --out downloads/
```

## 6. 出问题怎么办

| 现象 | 怎么办 |
| --- | --- |
| 某条链接下载失败，页面列出来了 | 那条链接可能删了/私密了/接口临时挂了；换条链接，或等会再试；其他成功的照常出片 |
| 所有链接都失败 | 先看报错：是接口报错还是 403；接口报错等一会再试；403 换个时间再试 |
| 视频号链接失败 | 视频号接口不支持，先用微信小程序 kg百宝箱下到手机，再用 `--files` 传本地文件 |
| 成品里同一画面重复 | 素材总时长不够，工具循环复用了；多贴几条链接，或把目标时长改短（14 秒） |
| 交界处还是感觉跳 | AI 接龙只看颜色亮度，不懂剧情口播；画面风格差太大的素材拼一起难免跳，换几条画面接近的素材再试 |
| 成品没有声音 | 默认就是无原声（声音无所谓）；想留原声勾“保留原声”或加 `--keep-audio` |
| 提示找不到 ffmpeg | ffmpeg 没装好或不在 PATH，见第 1 节 |
| 生成到一半卡住 | 看终端报错；某片切失败会自动跳过该片，不会整单报废 |
| GitHub Actions 跑完没产物 | 点进那次运行看 mashup 作业的日志：红字那步就是原因；artifact 超过 7 天会被删，过期只能重跑 |

## 7. 小提醒

- 混剪素材注意版权和平台规则：只用自己有权的素材，或已获授权的；
  搬运别人视频直接发有被判搬运、限流的风险。
- 带券视频发之前，先在抖音里预览一遍，确认开头 2 秒和商品口播对得上。
- 同一个开头别所有视频都用同一个，抖音会判重复；可以准备 2~3 个开头轮着用。
