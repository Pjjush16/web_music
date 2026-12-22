#!/usr/bin/env python3
"""
人工覆盖表 audio_overrides.json 的加载与校验。

为什么要这个文件：
  自动刮削只能"猜"——MusicBrainz / iTunes / LRCLIB 没有记录的冷门曲目，
  封面会空、分类会掉进「未分类」，纯音乐还会被反复去查一遍歌词。
  猜错了也没有地方说"就按这样来"。这个表就是那个"说"的地方：
  以文件名为键（和 <stem>.jpg / <stem>.lrc 同一套命名），写一次，永久生效，
  scrape.py 与 build_manifest.py 都优先读它，CI 里改的就是最终结果。

字段（全部可选）：
  title / artist / album  覆盖标签里的值（也覆盖从文件名解析出来的值）
  category                分类，最高优先级，压过 categories.json 与流派映射
  cover                   封面：仓库内相对路径，或 http(s) 图片地址
                          （地址由 scrape.py 下载落成 <stem>.jpg，之后走本地文件）
  lyrics                  false = 这首歌没有歌词，别再查、也别写进清单
                          字符串 = 指定某个 .lrc 路径
  note                    备注，只给人看，不参与生成

任何未知字段、类型不对、路径不存在都会直接报错让 CI 红掉——
宁可构建失败，也不要静默地"看起来生效了其实没生效"。
"""

import json
from pathlib import Path

OVERRIDE_FILE = Path("audio_overrides.json")

# 键是去掉扩展名的文件名，例如 "情绪回收站 - 失落花园_"
ALLOWED_FIELDS = {"title", "artist", "album", "category", "cover", "lyrics", "note"}
STRING_FIELDS = ("title", "artist", "album", "category", "cover", "note")


class OverrideError(Exception):
    pass


def load(path=OVERRIDE_FILE):
    """返回 {stem: {字段...}}；文件不存在就当没有覆盖。"""
    if not Path(path).exists():
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        raise OverrideError(f"{path} 不是合法 JSON：{e}") from e
    if not isinstance(raw, dict):
        raise OverrideError(f"{path} 顶层必须是对象")

    out = {}
    for stem, entry in raw.items():
        if stem.startswith("_"):          # 下划线开头是说明性键，忽略
            continue
        if not isinstance(entry, dict):
            raise OverrideError(f"{path} 里 {stem!r} 的值必须是对象")
        for key, val in entry.items():
            if key not in ALLOWED_FIELDS:
                raise OverrideError(
                    f"{path} 里 {stem!r} 有未知字段 {key!r}；"
                    f"可用字段：{', '.join(sorted(ALLOWED_FIELDS))}"
                )
            if key in STRING_FIELDS and not isinstance(val, str):
                raise OverrideError(f"{path} 里 {stem!r}.{key} 必须是字符串")
            if key == "lyrics" and not isinstance(val, (bool, str)):
                raise OverrideError(f"{path} 里 {stem!r}.lyrics 只能是 false 或字符串路径")
        out[stem] = entry
    return out


def for_path(table, audio_path):
    """按音频文件名（不含扩展名）取覆盖项。"""
    return table.get(Path(audio_path).stem) or {}


def is_url(value):
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def local_cover_path(value):
    """把 cover 字段里的仓库相对路径变成 Path；不是路径则返回 None。"""
    if not value or is_url(value):
        return None
    return Path(value)


def validate_paths(table):
    """校验指向仓库文件的字段真的存在，供 CI 早期失败。"""
    problems = []
    for stem, entry in table.items():
        cover = entry.get("cover")
        p = local_cover_path(cover)
        if p and not p.exists():
            problems.append(f"{stem}: cover 指向的文件不存在 -> {p}")
        lyrics = entry.get("lyrics")
        if isinstance(lyrics, str) and lyrics.strip() and not Path(lyrics).exists():
            problems.append(f"{stem}: lyrics 指向的文件不存在 -> {lyrics}")
    return problems
