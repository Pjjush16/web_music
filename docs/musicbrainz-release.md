# 把《情绪回收站》补进 MusicBrainz（附 AcoustID 指纹提交）

## 为什么自动刮削永远刮不到它

`scrape.py` 的三层识别，对这首歌全部落空，且不是配置问题：

| 层 | 结果 | 含义 |
|---|---|---|
| MusicBrainz 搜索 | `count=0`（连 503 都退避到成功才确认） | 库里真的没有这条录音，也没有这个歌手 |
| AcoustID 指纹 | `count=0` | 这个指纹在 AcoustID 库里没人提交过 |
| iTunes | 0 条 | 国内发行，国际库里没有 |
| LRCLIB | 无 | 纯音乐，本来就没有歌词 |

所以它只能靠标签里的标题/歌手 + 同目录封面图，分类落到 `scripts/categories.json`。
想要以后全自动（包括换台设备、换库也能认出来），唯一的路是把它补进
MusicBrainz，再把指纹挂上去。

## 已提取好的指纹

用 `fpcalc 1.5.1`（chromaprint 1.5.1）实测：

| 源 | 时长 | 指纹长度 |
|---|---|---|
| `audio/情绪回收站 - 失落花园_.m4a`（线上播放的这个，AAC 96k） | 121.01 s | 3643 字符 |
| 原始上传的 320 kbps MP3（git 历史 `e52c400`） | 121.05 s | 3640 字符 |

两者略有差异是转码解码造成的，同一首。提交用线上那个即可（别人指纹的也是它）。

## 顺序（重要）

MusicBrainz 的写操作只支持 OAuth 登录，没有可以塞进 CI 的 token，这一步**必须在你
自己的登录态下完成**。AcoustID 那边才是我能自动化提交的部分。

1. **建 release**（你，浏览器，1 分钟）：用下面的预填链接，核对后提交
2. **传封面**（你）：release 建好后在该 release 页 → Cover Art → Add cover art
3. **拿 recording MBID**（你）：release 页 Tracklist 里点歌曲名，URL 里的 UUID 就是
4. **提交指纹**（我，一条命令）：`Submit AcoustID` workflow，`mbid` 填第 3 步那个 UUID

第 4 步做完，AcoustID 就把这个指纹和录音绑上了，之后 `scrape.py` 的第三层兜底
（`identify_acoustid`）在任何机器上都能认出来，封面也能从 Cover Art Archive 拿到。

## 第 1 步：预填链接

https://musicbrainz.org/release/add?name=%E6%83%85%E7%BB%AA%E5%9B%9E%E6%94%B6%E7%AB%99&artist_credit.names.0.artist.name=%E5%A4%B1%E8%90%BD%E8%8A%B1%E5%9B%AD_&type=Album&status=official&country=CN&language=zho&script=Hans&mediums.0.format=Digital%20Media&mediums.0.track.0.name=%E6%83%85%E7%BB%AA%E5%9B%9E%E6%94%B6%E7%AB%99&mediums.0.track.0.artist_credit.names.0.artist.name=%E5%A4%B1%E8%90%BD%E8%8A%B1%E5%9B%AD_&mediums.0.track.0.length=121000

预填只是省打字，**打开后请逐项核对**（尤其是歌手名，见下面「不确定项」）。

## 字段取值

| 字段 | 值 | 确定度 |
|---|---|---|
| Release 标题 | `情绪回收站` | 来自标签；发行方专辑名可能带副标题，以你看到的为准 |
| 歌手 | `失落花园_` | **待确认**：标签和文件名里都带尾下划线，看着像发布时打的标记而不是名字的一部分 |
| 类型 / 状态 | Album / Official | 单曲集，按 Album 报最省事；若平台标的是 Single 就改 |
| 国家 / 语言 / 文字 | CN / zho / Hans | 国内发行 |
| 介质 | Digital Media | 没有实体碟 |
| 曲目 | 1 首，名为 `情绪回收站`，长度 `121000` ms | 由文件实测 |
| 日期 | 空 | 没拿到发行日期，MB 允许留空 |
| 条码 / 厂牌 / 目录号 | 空 | 同上 |
| 封面 | `audio/情绪回收站 - 失落花园_.jpg`（600×600 渐进式 JPEG） | 官方专辑图，图上「酷狗音乐·星曜计划」是发行方压的 |

## 第 4 步：提交指纹

```bash
# 本地
ACOUSTID_APP_KEY=... ACOUSTID_USER_KEY=... \
python3 scripts/submit_acoustid.py \
  --file "audio/情绪回收站 - 失落花园_.m4a" \
  --mbid <recording-uuid> \
  --title 情绪回收站 --artist 失落花园_ --album 情绪回收站
```

或者走 Actions → **Submit AcoustID** → Run workflow，填 `file` 和 `mbid`
（key 从 Secrets 取，和刮削共用同一对）。加 `dry_run` 只算指纹不发请求。

`--dry-run` 可以先在本机验证：

```bash
python3 scripts/submit_acoustid.py --file "audio/情绪回收站 - 失落花园_.m4a" --mbid x --dry-run
```

## 为什么提交一定要带 MBID

AcoustID 允许不带 MBID 的提交，但服务端是按 `track → mbid` 映射来组装 lookup
结果的（`acoustid/api/v2/__init__.py`: `track_mbid_map`）。不带 MBID 的提交在
lookup 里返回不了任何 recording，对我们的刮削器等于零收益。所以顺序不能反。

## 其它几首

同一套流程可以补给任何一首。目前 `水手`/`起风了` 已经由 MusicBrainz 自动匹配到，
`Higher`/`Nevada` 也有 MB 记录（`Nevada` 还被匹配成了 slowed + reverb 版本，见
README 里的标题守卫待办）。
