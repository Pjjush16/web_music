# web_music

**一个不用服务器的个人音乐播放器。** 一个 `index.html` 就是全部前端，曲库是一份 `manifest.json`，音频和封面躺在仓库里，GitHub Pages 负责分发。没有框架、没有构建步骤、没有后端。

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](./LICENSE)
[![Hosted on GitHub Pages](https://img.shields.io/badge/hosted-GitHub%20Pages-222)](https://music.yaonet.de5.net)
[![No framework](https://img.shields.io/badge/deps-0-brightgreen)](./index.html)

线上地址：<https://music.yaonet.de5.net>

---

## 它是什么

把音频文件丢进 `audio/` 目录，推一下。GitHub Actions 会自动补全元数据、封面和歌词，生成清单，然后提交回来。Pages 下一次构建，歌就出现在播放器里了。

播放器本身读取 `manifest.json` 渲染曲库，清单地址也可以在设置里改成任意 URL（需要目标服务器允许跨域）。

## 功能

**浏览与播放**

- 3D 封面轮播，可拖动、可点击两侧封面切歌，滚轮/方向键翻页
- 桌面端双栏布局：左侧大轮播加曲目信息，右侧完整曲目列表；窄屏自动收回单列
- 背景氛围光跟随当前封面取色，切换到冷色歌曲时整页色调跟着变
- 分类筛选（华语 / 电子 / 粤语…），选择会记住
- 随机一首：当前分类内随机，且不会连点两次同一首

**全屏 Now Playing**

- 黑胶唱片旋转、封面、标题信息、进度条
- 实时频谱：Web Audio 分析 + Canvas 逐帧绘制，播放器暂停时用合成波形占位
- 歌词视图：LRC 逐行高亮，当前句居中跟随，上下按距离渐隐

**一些不起眼但有用的**

- 播放进度持久化，刷新页面回到上次那首歌的那个位置
- 主题（浅色/深色）、分类、清单地址都存在 localStorage
- 自适应降载：帧率持续不达标时自动切到轻量模式（限 dpr、简化背景）
- 快捷键：`空格` 播放/暂停、`S` 随机、`←` `→` 上一首/下一首、`Esc` 关闭全屏

## 曲库是怎么来的

```
audio/                  放音频，文件名建议「歌手 - 歌名.m4a」（AAC 96k）
                        丢进别的格式也行：CI 会先跑 scripts/normalize_audio.py
                        有损格式统一转 AAC 96k + faststart；FLAC/WAV/ALAC 这类
                        无损原样保留、不转码，同名多格式只留质量最高的一份
                        audio_overrides.json 里可以人工钉住封面、分类、歌词
   │  git push
   ▼
GitHub Actions          .github/workflows/scrape.yml 监听 audio/** 与 scripts/**
   │
   ├─ scrape.py         补全元数据、封面、歌词，落成同目录的 .jpg / .lrc
   ├─ build_manifest.py 扫描 audio/，生成 manifest.json
   │
   ▼
自动提交                内容没变就跳过，不产生空提交
   │
   ▼
GitHub Pages            播放器读取 manifest.json
```

### scrape.py：把裸音频补成完整条目

按 Kodi 那类音乐刮削器的思路，识别做三层兜底，前一层命中就不走后面：

1. **标签里的 MusicBrainz Recording ID** —— 精确查询，最可靠
2. **MusicBrainz 文本搜索** —— 用 artist + title 搜，要求匹配分 ≥ 85
3. **AcoustID 音频指纹** —— 前两层都失败、且配置了 `ACOUSTID_API_KEY` 时才触发，识别出结果后再用 artist + title 回查 MusicBrainz

AcoustID 需要两个 key，注意别混：

| Secret | 请求参数 | 是什么 | 从哪拿 |
| --- | --- | --- | --- |
| `ACOUSTID_APP_KEY` | `client` | 应用级 key，代表这个刮削器 | <https://acoustid.org/new-application> 注册应用 |
| `ACOUSTID_USER_KEY` | `user` | 账号级 key，代表你这个人 | <https://acoustid.org/account/api-key> |

两个值不能相同、也不能对调：把用户 key 填进 `client` 会直接被服务端判 `code=4 invalid API key`
（历史上就是这么错的）。旧名字 `ACOUSTID_API_KEY` 仍然兼容，按应用 key 处理，但日志会提醒改名。

服务端从 **2027-01-01** 起强制要求 lookup 带 `user`（公告见 <https://blog.acoustid.org/posts/2026-11-19-user-api-keys-required-for-lookups/>）。
只填 `ACOUSTID_API_KEY` 在截止日前仍可用，跨年后会被拒。key 不对时日志会直接写
`AcoustID 拒绝请求: code=4 message='invalid API key'`，不会再有那种看不出原因的 `status: error`。

拿到 MBID 之后：

- **封面**：人工覆盖表指定的封面 → 同目录已有封面 → 音频内嵌封面 → Cover Art Archive（基于 release MBID）→ iTunes 搜索兜底，最终落成同目录的 `<文件名>.jpg`
- **歌词**：LRCLIB 查询，落成 `<文件名>.lrc`
- **标签回写**：只补空缺的 title / artist / album，不覆盖已有值

每个文件处理完记在 `scrape_state.json` 里，重复运行不会反复请求外部接口。各接口之间有固定间隔（MusicBrainz 1.1 秒、Cover Art 0.5 秒等），遵守对方的速率要求。

### 增量：只刮新增和改动过的文件

`scrape_state.json` 里给每首歌记了三样东西：文件内容指纹（sha1）、覆盖表里对应条目的指纹、
上次结论。三者都没变就直接跳过，一个外部请求都不发：

```
[2/5] audio/起风了 - 周深.m4a
  [skip] 文件与覆盖表都没变，沿用上次结果
```

要重刮：

```bash
python scripts/scrape.py --force              # 全库重刮
python scripts/scrape.py --only 情绪回收站     # 只刮路径里含这个片段的
```

CI 上对应 `workflow_dispatch` 的 `force` 复选（也认 `FORCE_SCRAPE=1` 环境变量）。

注意两个刻意的取舍：

- 用 sha1 而不是 mtime/size：CI 每次都是全新 checkout，mtime 全是"刚刚"，比了永远不等
- 签名在**成功走完**之后才写。中途 `no_title` 或异常不会留下"已完成"标记，下次还会重试

副作用是：上次没找到歌词的歌，之后不会再自动去 LRCLIB 重问（跳过就等于认了"没有"）。
真想要就 `--force` 一个。

### build_manifest.py：生成清单

扫描 `audio/`，用 mutagen 读标签；`.m4a`/`.webm` 里 mutagen 读不到的东西（时长、部分标签）用 `ffprobe` 兜底。

顺带处理两件容易出错的事：

- 文件名形如 `歌手 - 歌名.m4a` 时，标签缺失就从这个格式反推
- 所有路径都做 URL 编码——中文和空格文件名直接写进 JSON 会取不到

分类按这个优先级决定：

1. `audio_overrides.json` 里人工指定的 `category`
2. `scripts/categories.json` 里人工指定的（相对路径 / 文件名 / 裸文件名都能匹配）
3. `scripts/genre_map.json` 把英文流派映射成中文分类（`house` → 电子、`mandopop` → 华语…）
4. 音频所在的子目录名
5. 都没有就是「未分类」

清单最后按「分类 + 标题」排序，内容没变化时脚本不会重写文件，避免产生空提交。

## 手动指定封面与分类

冷门曲目、纯音乐、独立发行这三类是最容易被刮错的：MusicBrainz 没记录、iTunes 搜不到、
LRCLIB 上是别人的同名词，结果就是封面空着、分类掉进「未分类」、每轮 CI 都白查一遍歌词。
这些不该靠"再猜一次"解决，所以有一张人工覆盖表 `audio_overrides.json`：

```json
{
  "歌手 - 歌名": {
    "title": "歌名",
    "artist": "歌手",
    "album": "专辑",
    "category": "纯音乐",
    "cover": "audio/歌手 - 歌名.jpg",
    "lyrics": false,
    "note": "为什么这么填，写给人看"
  }
}
```

规则只有三条，记住就不会错：

1. **键是文件名去掉扩展名**，和 `<文件名>.jpg` / `<文件名>.lrc` 是同一套命名，别带上 `audio/` 前缀
2. **写了就算数**：`scrape.py` 与 `build_manifest.py` 都先读这张表，写了的字段不再去网上猜；写了 `title` 或 `artist` 时连 MusicBrainz 都不查，避免人工结果被自动结果盖回去
3. **拼错会报错**：未知字段（比如把 `category` 写成 `categroy`）、类型不对、`cover` 指向的文件不存在，CI 直接红，不会静默失效

字段含义：

| 字段 | 作用 |
| --- | --- |
| `title` / `artist` / `album` | 覆盖标签值与文件名反推值 |
| `category` | 分类，优先级高于 `categories.json` 和流派映射 |
| `cover` | 仓库内相对路径，或 http(s) 图片地址（由 `scrape.py` 下载落地成 `<文件名>.jpg`） |
| `lyrics` | `false` = 这首歌没有歌词，不再查询、也不写进清单；或填一个 `.lrc` 路径 |
| `note` | 备注，只给人看，不参与生成 |

封面本身的约定：丢在 `audio/` 里、和音频同名（`.jpg`/`.jpeg`/`.png`），`scrape.py` 会把它统一压成
600px 的渐进式 JPEG（弱网下先出整张糊影，不会只画出上半截）。已有封面不会被自动流程覆盖。

## 补进 MusicBrainz / AcoustID

自动识别对国内首发、国际库没有的歌必然落空（MusicBrainz `count=0`、iTunes 0 条）。
想把它们补进去，见 [`docs/musicbrainz-release.md`](docs/musicbrainz-release.md)：
MB 建条目（预填链接 + 字段表 + 封面）→ 拿 recording MBID → `scripts/submit_acoustid.py`
把指纹挂上去。MB 的写操作只支持 OAuth，那一步必须人工登录；指纹提交可以走
**Submit AcoustID** workflow。

## 无损音频怎么处理

`normalize_audio.py` 只对**有损**格式做归一（mp3 / aac / ogg / opus / webm / wma → AAC 96k m4a）。
FLAC、WAV、AIFF 以及 ALAC 编码的 m4a 一律原样保留——无损转 96k 有损是不可逆的，不能叫"规范化"。

- 浏览器原生支持 FLAC（Chrome 56+ / Firefox 51+ / Safari 11+），播放器直接播，不需要解码器
- 同名同时存在无损和 m4a 时，`FORMAT_PRIORITY` 让清单选无损那份，并删掉 m4a 副本
- 播放器的分块缓存按扩展名补 MIME（`audio/flac` 等），避免 Pages 回 `application/octet-stream` 时拼出的 Blob 解不了码

## 目录结构

```
web_music/
├── index.html                # 整个播放器（HTML + CSS + JS 单文件）
├── manifest.json             # 曲库清单，构建产物
├── audio/                    # 音频 + 同名封面(.jpg) + 同名歌词(.lrc)
├── scripts/
│   ├── scrape.py             # 元数据 / 封面 / 歌词刮削
│   ├── build_manifest.py     # 生成 manifest.json
│   ├── overrides.py           # audio_overrides.json 的加载与校验
│   ├── categories.json       # 人工分类表（当前为空）
│   └── genre_map.json        # 英文流派 → 中文分类映射
├── audio_overrides.json      # 人工覆盖表：钉住封面 / 分类 / 歌词
├── scrape_state.json         # 刮削缓存，避免重复请求
├── .github/workflows/
│   └── scrape.yml            # 推送音频后自动跑上面两个脚本
├── CNAME                     # 自定义域名
└── LICENSE                   # AGPL-3.0
```

## 本地运行

```bash
python3 -m http.server 8899
# 打开 http://127.0.0.1:8899
```

必须走 HTTP，别直接双击 `index.html`。播放器要 `fetch` 清单、音频要支持拖动进度，`file://` 协议下都会被浏览器拦掉。

## 加歌

```bash
cp "某首歌.m4a" "audio/歌手 - 歌名.m4a"
git add audio && git commit -m "add: 某首歌" && git push
```

推送后 Actions 自动跑（`scrape.yml` 监听 `audio/**`、`scripts/**` 和它自己的改动），几分钟后提交回来，Pages 重新部署。

想本地先刮一遍：

```bash
pip install requests mutagen pyacoustid pillow
export ACOUSTID_API_KEY=...      # 可选，不配就只走前两层识别
python scripts/scrape.py
python scripts/build_manifest.py
```

封面和歌词想手动指定也行——脚本会优先使用已存在的同名 `.jpg` / `.lrc`，不会覆盖。

## manifest.json 格式

```json
{
  "tracks": [
    {
      "id": "151a0d6244c8",
      "title": "水手",
      "artist": "郑智化",
      "album": "让我拥抱你入梦 让风吹 水手（黑胶版）",
      "category": "华语",
      "genres": ["mandopop"],
      "desc": "",
      "duration": 292,
      "src": "audio/%E6%B0%B4%E6%89%8B%20-%20%E9%83%91%E6%99%BA%E5%8C%96.m4a",
      "cover": "audio/%E6%B0%B4%E6%89%8B%20-%20%E9%83%91%E6%99%BA%E5%8C%96.jpg",
      "lyrics": "audio/%E6%B0%B4%E6%89%8B%20-%20%E9%83%91%E6%99%BA%E5%8C%96.lrc"
    }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `id` | 由音频相对路径哈希得到，路径不变 id 就不变（播放进度记忆靠它） |
| `title` / `artist` / `album` | 标签优先，缺失时从文件名反推 |
| `category` | 分类，决定顶部筛选按钮 |
| `genres` | 原始流派标签，保留英文，用于展示 |
| `duration` | 秒，整数 |
| `src` | 音频地址，相对路径，已 URL 编码 |
| `cover` / `lyrics` | 可选，同目录有对应文件才出现 |

页面里不写死任何歌曲信息，换一份清单就能变成一个完全不同的播放器。

## 部署

仓库已经配好静态托管：`CNAME` 指向 `music.yaonet.de5.net`，Pages 从 `main` 分支根目录发布。

自己部署的话：仓库设置里开 Pages → 选 main 分支 / root，然后把 `CNAME` 改成你的域名（或删掉它用 `*.github.io`）。

## 性能与兼容性（实测记录）

几个踩过坑的地方，写下来免得以后重复踩：

- **全屏背景不要用 `backdrop-filter`**。它对背后整屏实时采样做大半径模糊，主线程每帧都在重算，实测全屏只剩 6 fps。改成「封面图自身 `filter: blur()` + 取色渐变叠加」，模糊只光栅化一次，回到 50+ fps，视觉几乎一样。
- **`filter` 层上加 `will-change` 会更慢**。不加时浏览器会缓存模糊结果，标了 `will-change: filter` 或 `translateZ(0)` 反而被当成「随时会变」，每帧重算——实测 50 fps → 17 fps。
- **全屏频谱的 dpr 上限设成 1.5**。它只有 130px 高，2 倍 dpr 纯粹在烧填充像素。
- **歌词容器的 `transform` 会改变 `offsetTop` 基准**。加了合成层之后容器成了子元素的 `offsetParent`，`offsetTop` 不再包含顶部 `30vh` 留白，按它算的滚动目标每句都会少滚一段。现在统一用 `getBoundingClientRect` 换算成内容坐标。
- **音频统一 `.m4a`(AAC-LC)，WebM 已退役**。WebM/Opus 体积小约 20%，但 iOS 17.4 之前完全不能播（旧版只在 WebRTC 里支持 VP8），而且这类文件默认不带 Cues 索引，浏览器无法把字节偏移映射到时间、拖动只能二分估算。`.m4a` 用 `-movflags +faststart` 把 moov 放到文件头，全平台可播，样本表能精确映射字节↔时间。转码命令：`ffmpeg -i in.webm -vn -c:a aac -b:a 96k -ac 2 -movflags +faststart out.m4a`。

## 许可

AGPL-3.0，见 [LICENSE](./LICENSE)。曲库里的音频版权归各自权利人所有，仓库仅作个人使用，不提供任何形式的再分发授权。
