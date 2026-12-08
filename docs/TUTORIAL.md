# 新手教程：抖音带券混剪流水线

## 1. 准备

- 一台电脑（Windows / Mac / Linux 都行），装好 ffmpeg：
  - Windows：去 ffmpeg.org 下个 release，解压后把 `bin` 加到 PATH；
    不会加 PATH 就把 `ffmpeg.exe` 和 `ffprobe.exe` 拷到本工具目录里。
  - Mac：`brew install ffmpeg`
  - Linux：`sudo apt install ffmpeg`
- Python 3.10 以上，装 requests：`pip install -r requirements.txt`
- 检查：`ffmpeg -version` 能出版本号，`python3 mashup.py --help` 能出帮助。

## 2. 找素材链接

1. 在抖音 / 快手 / 小红书 App 里找到想用的视频。
2. 点分享 → 复制链接。
3. 小红书链接里带一串 `xsec_token`，不用删，直接贴。
4. 一次多贴几条（建议 3~5 条，每条 10 秒以上），素材越多拼出来越不重复。

## 3. 网页版：贴链接，点生成

```bash
python3 web_ui.py
```

打开 `http://localhost:8000`：

1. 链接框里贴链接，每行一条。
2. 目标时长默认 18 秒（抖音带券 14~20 秒都行，想短点改 14~16）。
3. 碎片默认 2 秒，不用改。
4. 顺序默认“按顺序”，想每次不一样选“随机”。
5. 开头视频不传也行，默认用第一个素材的前 2 秒当开头；
   有固定开场白就传一个 mp4 当开头。
6. 点“开始生成”，等一会，页面出现下载链接，点开就是成品。

成品在 `output/final_xxxx.mp4`，1080x1920 竖屏，直接发抖音。

## 4. 命令行版

```bash
# 链接写进 urls.txt，每行一条
python3 mashup.py --urls urls.txt --output output/final.mp4

# 本地视频直接混剪（已经下好的素材）
python3 mashup.py --files 素材1.mp4 素材2.mp4 --target 20 --order shuffle

# 指定开头视频
python3 mashup.py --files 素材1.mp4 素材2.mp4 --intro 开头.mp4

# 只要下载，不要混剪
python3 download.py --urls urls.txt --out downloads/
```

## 5. 出问题怎么办

| 现象 | 怎么办 |
| --- | --- |
| 某条链接下载失败，页面列出来了 | 那条链接可能删了/私密了/接口临时挂了；换条链接，或等会再试；其他成功的照常出片 |
| 所有链接都失败 | 先看报错：是接口报错还是 403；接口报错等一会再试；403 换个时间再试 |
| 视频号链接失败 | 视频号接口不支持，先用微信小程序 kg百宝箱下到手机，再用 `--files` 传本地文件 |
| 成品里同一画面重复 | 素材总时长不够，工具循环复用了；多贴几条链接，或把目标时长改短（14 秒） |
| 提示找不到 ffmpeg | ffmpeg 没装好或不在 PATH，见第 1 节 |
| 生成到一半卡住 | 看终端报错；某片切失败会自动跳过该片，不会整单报废 |

## 6. 小提醒

- 混剪素材注意版权和平台规则：只用自己有权的素材，或已获授权的；
  搬运别人视频直接发有被判搬运、限流的风险。
- 带券视频发之前，先在抖音里预览一遍，确认开头 2 秒和商品口播对得上。
- 同一个开头别所有视频都用同一个，抖音会判重复；可以准备 2~3 个开头轮着用。
