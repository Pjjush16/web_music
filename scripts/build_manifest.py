#!/usr/bin/env python3
"""
扫描 audio/，生成符合播放器静态清单协议的 manifest.json。
若音频同目录存在封面或歌词，写入 cover / lyrics 字段。

人工覆盖表 audio_overrides.json 优先级最高：写了的标题、分类、封面、歌词
一律照办，不再让启发式去猜（见 scripts/overrides.py）。
"""

import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

try:
    from mutagen import File as MutagenFile
except ImportError:
    print("缺少依赖：pip install mutagen", file=sys.stderr)
    sys.exit(1)

import overrides

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".webm"}
AUDIO_ROOT = Path("audio")
OUTPUT = Path("manifest.json")
DEFAULT_CATEGORY = "未分类"
CATEGORY_FILE = Path("scripts/categories.json")
GENRE_FILE = Path("scripts/genre_map.json")
STATE_FILE = Path("scrape_state.json")
COVER_EXTS = [".jpg", ".jpeg", ".png"]


def probe_ffprobe(path):
    """WebM/Opus 里 mutagen 读不了标签，用 ffprobe 兜底。"""
    info = {"title": "", "artist": "", "album": "", "duration": 0, "genres": []}
    try:
        import subprocess, json
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:format_tags=title,artist,album,genre", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=20,
        )
        fmt = (json.loads(r.stdout or "{}") or {}).get("format", {})
        tags = {str(k).lower(): v for k, v in (fmt.get("tags") or {}).items()}
        info["title"] = tags.get("title", "")
        info["artist"] = tags.get("artist", "")
        info["album"] = tags.get("album", "")
        info["duration"] = round(float(fmt.get("duration") or 0), 2)
        g = tags.get("genre", "")
        if g:
            info["genres"] = [x.strip().lower() for x in g.replace(";", ",").split(",") if x.strip()]
    except Exception:
        pass
    return info


def read_tags(path):
    info = {"title": "", "artist": "", "album": "", "duration": 0}
    try:
        audio = MutagenFile(str(path), easy=True)
    except Exception:
        audio = None

    if audio is not None:
        def pick(key):
            val = audio.tags.get(key) if audio.tags else None
            if isinstance(val, list):
                return str(val[0]).strip() if val else ""
            if isinstance(val, str):
                return val.strip()
            return ""

        info["title"] = pick("title")
        info["artist"] = pick("artist")
        info["album"] = pick("album")
        g = pick("genre")
        if g:
            info["genres"] = [x.strip().lower() for x in g.replace(";", ",").split(",") if x.strip()]
        try:
            info["duration"] = round(float(audio.info.length), 2)
        except Exception:
            pass

    if not info["title"] or not info["duration"]:
        fb = probe_ffprobe(path)
        info["title"] = info["title"] or fb["title"]
        info["artist"] = info["artist"] or fb["artist"]
        info["album"] = info["album"] or fb["album"]
        info["duration"] = info["duration"] or fb["duration"]
    return info


def load_categories():
    """人工分类表：key 可以是相对路径，也可以是去掉扩展名的文件名。"""
    if not CATEGORY_FILE.exists():
        return {}
    try:
        data = json.loads(CATEGORY_FILE.read_text(encoding="utf-8"))
        return {str(k): str(v).strip() for k, v in data.items() if str(v).strip()}
    except Exception as e:
        print(f"分类表解析失败，忽略：{e}", file=sys.stderr)
        return {}


def load_scrape_state():
    """刮削结果里带着每首歌从数据源拿到的流派，用它补 manifest。"""
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")) or {}
    except Exception as e:
        print(f"刮削状态解析失败，忽略：{e}", file=sys.stderr)
        return {}


def load_genre_map():
    """流派 → 分类的映射表（只写有把握的，拿不准就留给人工分类）。"""
    if not GENRE_FILE.exists():
        return {}
    try:
        data = json.loads(GENRE_FILE.read_text(encoding="utf-8"))
        return {str(k).strip().lower(): str(v).strip() for k, v in data.items() if str(v).strip()}
    except Exception as e:
        print(f"流派映射表解析失败，忽略：{e}", file=sys.stderr)
        return {}


def category_from_genres(genres, gmap):
    """按流派猜分类，命中第一个映射就返回；全都没把握则返回空串。"""
    for g in genres or []:
        gl = str(g).strip().lower()
        if gl in gmap:
            return gmap[gl]
        for key, cat in gmap.items():
            if key and key in gl:
                return cat
    return ""


def parse_filename(stem):
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        return a.strip(), t.strip()
    return "", stem.strip()


def make_id(rel_path):
    return hashlib.md5(rel_path.encode("utf-8")).hexdigest()[:12]


# 同一首歌存在多种格式时只收一份。
# 无损优先：flac/wav 是源文件质量的底线，不能被同名的 m4a 挤掉。
FORMAT_PRIORITY = [".flac", ".wav", ".m4a", ".mp3", ".opus", ".ogg", ".aac", ".wma", ".webm"]


def iter_audio_files(root):
    """按「同名同目录只算一首」去重，优先 m4a。

    之前是每个文件都收一首，同名的 .webm 和 .m4a 会变成两首重复曲目。
    """
    groups = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            p = Path(dirpath) / name
            if p.suffix.lower() in AUDIO_EXTS:
                groups.setdefault((dirpath, p.stem), []).append(p)
    for (dirpath, stem), paths in sorted(groups.items()):
        if len(paths) > 1:
            paths.sort(key=lambda q: FORMAT_PRIORITY.index(q.suffix.lower())
                       if q.suffix.lower() in FORMAT_PRIORITY else 99)
            print(f"注意：{stem} 有 {len(paths)} 种格式，只收录 {paths[0].name}", flush=True)
        yield paths[0]


def find_sidecar(path, exts):
    for ext in exts:
        p = path.with_suffix(ext)
        if p.exists():
            return p
    return None


def build():
    if not AUDIO_ROOT.exists():
        write_manifest([])
        return

    # 旧清单里的元数据兜底：WebM 里的标签解析不到时沿用上一次的正确值
    old_map = {}
    if OUTPUT.exists():
        try:
            for t in json.loads(OUTPUT.read_text(encoding="utf-8")).get("tracks", []):
                old_map[t.get("src", "")] = t
        except Exception:
            old_map = {}

    cat_map = load_categories()
    genre_map = load_genre_map()
    state = load_scrape_state()
    try:
        ov_table = overrides.load()
        problems = overrides.validate_paths(ov_table)
    except overrides.OverrideError as e:
        print(f"audio_overrides.json 有错：{e}", file=sys.stderr)
        sys.exit(2)
    if problems:
        print("audio_overrides.json 指向的文件不存在：\n  " + "\n  ".join(problems), file=sys.stderr)
        sys.exit(2)

    tracks = []
    for path in iter_audio_files(AUDIO_ROOT):
        rel_path = path.relative_to(AUDIO_ROOT)
        rel_repo = path.as_posix()
        parts = rel_path.parts
        src_q = quote(rel_repo, safe="/")
        prev = old_map.get(src_q) or {}
        ov = overrides.for_path(ov_table, path)
        tags = read_tags(path)
        fa, ft = parse_filename(path.stem)
        genres = (tags.get("genres")
                  or [g for g in ((state.get(rel_repo) or {}).get("genres") or []) if g]
                  or [g for g in (prev.get("genres") or []) if g])
        # 优先级：人工覆盖表 > 人工分类表（相对路径 → 文件名） > 数据源流派映射 > 目录名 > 未分类
        category = (ov.get("category", "").strip()
                    or cat_map.get(rel_repo) or cat_map.get(path.stem)
                    or cat_map.get(path.name)
                    or category_from_genres(genres, genre_map)
                    or (parts[0] if len(parts) > 1 else DEFAULT_CATEGORY))
        track = {
            "id": make_id(rel_repo),
            "title": (ov.get("title", "").strip()
                      or tags["title"] or prev.get("title") or ft),
            "artist": (ov.get("artist", "").strip()
                       or tags["artist"] or prev.get("artist") or fa),
            "album": (ov.get("album", "").strip()
                      or tags["album"] or prev.get("album") or ""),
            "category": category,
            "genres": genres,
            "desc": "",
            "duration": int(tags["duration"] or prev.get("duration") or 0),
            "src": src_q,
        }

        pinned_cover = overrides.local_cover_path(ov.get("cover"))
        cover = pinned_cover if (pinned_cover and pinned_cover.exists()) else find_sidecar(path, COVER_EXTS)
        if cover:
            track["cover"] = quote(cover.as_posix(), safe="/")
        elif ov.get("cover"):
            print(f"注意：{path.stem} 的 cover 还没落地（{ov['cover']}），先跑 scrape.py", file=sys.stderr)

        lyr_spec = ov.get("lyrics")
        if lyr_spec is False:
            pass                                     # 明确没有歌词：连已有 .lrc 也不收
        elif isinstance(lyr_spec, str) and lyr_spec.strip():
            lp = Path(lyr_spec)
            if lp.exists():
                track["lyrics"] = quote(lp.as_posix(), safe="/")
            else:
                print(f"注意：{path.stem} 的 lyrics 指向的文件不存在（{lyr_spec}）", file=sys.stderr)
        else:
            lrc = find_sidecar(path, [".lrc"])
            if lrc:
                track["lyrics"] = quote(lrc.as_posix(), safe="/")

        tracks.append(track)

    tracks.sort(key=lambda t: (t["category"], t["title"]))
    write_manifest(tracks)


def write_manifest(tracks):
    content = json.dumps({"tracks": tracks}, ensure_ascii=False, indent=2) + "\n"
    if OUTPUT.exists():
        try:
            if OUTPUT.read_text(encoding="utf-8") == content:
                print(f"{OUTPUT} 无变化，共 {len(tracks)} 首")
                return
        except Exception:
            pass
    OUTPUT.write_text(content, encoding="utf-8")
    print(f"已写入 {OUTPUT}，共 {len(tracks)} 首")


if __name__ == "__main__":
    build()
