#!/usr/bin/env python3
"""
扫描 audio/，按 Kodi 音乐刮削思路补全元数据、封面和歌词。

识别三层兜底：
  1. 标签里的 MusicBrainz Recording ID 精确查询
  2. MusicBrainz 用 artist + title 文本搜索
  3. AcoustID 音频指纹识别（仅在 1、2 都失败且配置了 API Key 时触发），
     识别成功后再用 artist + title 搜一次 MusicBrainz

封面：Cover Art Archive（基于 release MBID）→ 内嵌封面 → iTunes
歌词：LRCLIB

产物写在音频同目录：
  <stem>.jpg   封面
  <stem>.lrc   歌词
补全的 title / artist / album 写回标签（只补空缺，不覆盖）。

人工覆盖优先：audio_overrides.json 里写了的字段一律照办，不再去网上猜
（详见 scripts/overrides.py 的表头说明）。
"""

import argparse
import hashlib
import json
import os
import re
import time
from pathlib import Path

import overrides

import requests
from mutagen import File as MutagenFile
from mutagen.flac import Picture
from mutagen.id3 import APIC

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".webm"}
AUDIO_ROOT = Path("audio")
STATE_FILE = Path("scrape_state.json")
COVER_EXTS = [".jpg", ".jpeg", ".png"]

MB_BASE = "https://musicbrainz.org/ws/2"
CAA_BASE = "https://coverartarchive.org"
LRCLIB_BASE = "https://lrclib.net/api"
ITUNES_BASE = "https://itunes.apple.com"

REQ_TIMEOUT = 20
USER_AGENT = "YAONET-AudioScraper/1.0 (https://github.com/yaonet/audio)"
MB_SLEEP = 1.1
CAA_SLEEP = 0.5
ITUNES_SLEEP = 0.6
LRCLIB_SLEEP = 0.3
ACOUSTID_SLEEP = 0.4
MB_MIN_SCORE = 85
ACOUSTID_MIN_SCORE = 0.5


def log(msg):
    print(msg, flush=True)


def file_sig(path):
    """文件内容指纹。用它判断"这首歌还是原来那首歌"。

    不用 mtime：CI 每次都是全新 checkout，所有文件 mtime 都是"刚刚"，
    比了也永远不相等。也不用 size：换一首同码率的歌大小可能撞上。
    """
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def override_sig(entry):
    """覆盖表里某首歌的指纹：改了覆盖表，这首歌就该重刮一次。"""
    if not entry:
        return ""
    return hashlib.sha1(
        json.dumps(entry, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state):
    content = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if STATE_FILE.exists():
        try:
            if STATE_FILE.read_text(encoding="utf-8") == content:
                return
        except Exception:
            pass
    STATE_FILE.write_text(content, encoding="utf-8")


# ---------- 标签读取 ----------

def read_tags(path):
    info = {
        "title": "", "artist": "", "album": "", "duration": 0,
        "genres": [], "mb_recording": "", "mb_release": "", "mb_artist": ""
    }

    try:
        easy = MutagenFile(str(path), easy=True)
    except Exception:
        easy = None
    if easy is not None:
        def pick(key):
            val = easy.tags.get(key) if easy.tags else None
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
            info["duration"] = round(float(easy.info.length), 2)
        except Exception:
            pass

    try:
        raw = MutagenFile(str(path))
    except Exception:
        raw = None
    if raw is None or raw.tags is None:
        return info

    # ID3
    try:
        for key, value in raw.tags.items():
            if not isinstance(key, str):
                continue
            kl = key.lower()
            if kl.startswith("txxx:musicbrainz track id"):
                info["mb_recording"] = str(value).strip()
            elif kl.startswith("txxx:musicbrainz album id"):
                info["mb_release"] = str(value).strip()
            elif kl.startswith("txxx:musicbrainz artist id"):
                info["mb_artist"] = str(value).strip()
            elif kl.startswith("ufid:http://musicbrainz.org"):
                info["mb_recording"] = info["mb_recording"] or str(value).strip()
    except Exception:
        pass

    # Vorbis Comment
    try:
        getter = getattr(raw.tags, "get", None)
        if callable(getter):
            g = raw.tags.get("genre")
            if g:
                if isinstance(g, list):
                    g = ";".join(str(x) for x in g)
                info["genres"] = [x.strip().lower() for x in str(g).replace(";", ",").split(",") if x.strip()]

            for key, attr in (
                ("musicbrainz_trackid", "mb_recording"),
                ("musicbrainz_albumid", "mb_release"),
                ("musicbrainz_artistid", "mb_artist"),
            ):
                val = raw.tags.get(key)
                if isinstance(val, list):
                    val = val[0] if val else ""
                if val:
                    info[attr] = str(val).strip()
    except Exception:
        pass

    # MP4
    try:
        for key, attr in (
            ("----:com.apple.iTunes:MusicBrainz Track Id", "mb_recording"),
            ("----:com.apple.iTunes:MusicBrainz Album Id", "mb_release"),
            ("----:com.apple.iTunes:MusicBrainz Artist Id", "mb_artist"),
        ):
            val = raw.tags.get(key)
            if isinstance(val, list):
                val = val[0] if val else b""
            if isinstance(val, bytes):
                val = val.decode("utf-8", "ignore")
            if val:
                info[attr] = str(val).strip()
    except Exception:
        pass

    return info


def parse_from_path(path):
    rel = path.relative_to(AUDIO_ROOT)
    parts = list(rel.parts)
    stem = Path(parts[-1]).stem
    dirs = parts[:-1]

    artist = ""
    album = ""
    if len(dirs) >= 2:
        artist, album = dirs[-2].strip(), dirs[-1].strip()
    elif len(dirs) == 1:
        album = dirs[0].strip()

    title = stem.strip()
    m = re.match(r"^(\d{1,3})\s*[-._ ]\s*(.+)$", stem)
    if m:
        rest = m.group(2).strip()
        if " - " in rest:
            a, t = rest.split(" - ", 1)
            artist = artist or a.strip()
            title = t.strip()
        else:
            title = rest
    elif " - " in stem:
        a, t = stem.split(" - ", 1)
        artist = artist or a.strip()
        title = t.strip()

    return {"title": title, "artist": artist, "album": album}


# ---------- MusicBrainz ----------

# MusicBrainz 的搜索服务经常整体过载，直接回 503 "The MusicBrainz web server is
# currently busy"。这不是"这首歌不存在"，必须退避重试，否则会把一次服务故障
# 误判成"刮不到"，然后拿空结果去走后面的兜底。
MB_RETRY_STATUS = {429, 500, 502, 503, 504}
MB_RETRIES = 3


def mb_get(path, params):
    params = dict(params)
    params["fmt"] = "json"
    delay = 2.0
    for attempt in range(1, MB_RETRIES + 1):
        try:
            r = requests.get(
                MB_BASE + path,
                params=params,
                timeout=REQ_TIMEOUT,
                headers={"User-Agent": USER_AGENT},
            )
            if r.status_code == 404:
                return None
            if r.status_code in MB_RETRY_STATUS:
                if attempt >= MB_RETRIES:
                    log(f"  [warn] MusicBrainz {r.status_code} 重试 {MB_RETRIES} 次仍不可用，"
                        f"本首跳过在线识别（不代表没有这首歌）")
                    return None
                wait = delay
                ra = r.headers.get("Retry-After") or ""
                if ra.isdigit():
                    wait = max(wait, min(float(ra), 15.0))
                log(f"  [warn] MusicBrainz {r.status_code}（服务端繁忙），{wait:.0f}s 后重试 "
                    f"{attempt}/{MB_RETRIES - 1}")
                time.sleep(wait)
                delay *= 2.5
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if attempt >= MB_RETRIES:
                log(f"  [warn] MusicBrainz 请求失败: {e}")
                return None
            log(f"  [warn] MusicBrainz 请求异常: {e}，{delay:.0f}s 后重试 {attempt}/{MB_RETRIES - 1}")
            time.sleep(delay)
            delay *= 2.5
        finally:
            time.sleep(MB_SLEEP)
    return None


def mb_lookup_recording(mbid):
    return mb_get(f"/recording/{mbid}", {"inc": "artist-credits+releases"})


def mb_search_recording(artist, title):
    if not title:
        return None
    if artist:
        query = f'artist:"{artist}" AND recording:"{title}"'
    else:
        query = f'recording:"{title}"'
    data = mb_get("/recording", {"query": query, "limit": 5})
    if data is None:
        log("  MusicBrainz 没有返回结果（请求层面失败，结论未知）")
        return None
    items = data.get("recordings") or []
    if not items:
        # count=0 是"库里真的没有"，和请求失败要分开，否则永远在瞎猜
        log(f"  MusicBrainz 库里无此记录（count={data.get('count', 0)}）")
        return None
    best = None
    best_score = 0
    for item in items:
        try:
            score = int(item.get("score", 0))
        except Exception:
            score = 0
        if score > best_score:
            best_score = score
            best = item
    if best and best_score >= MB_MIN_SCORE:
        return best
    return None


def pick_release(recording):
    if not recording:
        return ""
    for rel in recording.get("releases") or []:
        rid = rel.get("id") or ""
        if rid:
            return rid
    return ""


def extract_recording_info(recording):
    if not recording:
        return {}
    title = recording.get("title") or ""
    artist = ""
    credits = recording.get("artist-credit") or []
    if credits:
        parts = []
        for c in credits:
            if isinstance(c, dict):
                nm = c.get("name") or (c.get("artist") or {}).get("name") or ""
                if nm:
                    parts.append(nm)
        artist = " / ".join(parts)
    album = ""
    releases = recording.get("releases") or []
    if releases:
        album = releases[0].get("title") or ""
    genres = []
    for t in (recording.get("genres") or []):
        name = (t.get("name") if isinstance(t, dict) else t) or ""
        if str(name).strip():
            genres.append(str(name).strip().lower())
    for t in (recording.get("tags") or []):
        name = (t.get("name") if isinstance(t, dict) else t) or ""
        if str(name).strip() and str(name).strip().lower() not in genres:
            genres.append(str(name).strip().lower())
    return {
        "title": title,
        "artist": artist,
        "album": album,
        "genres": genres,
        "mb_recording": recording.get("id") or "",
        "mb_release": pick_release(recording),
    }


# ---------- AcoustID 指纹兜底 ----------

def identify_acoustid(path, api_key, user_key=""):
    """
    使用 AcoustID 音频指纹识别，仅作为最后一层兜底。
    返回 {title, artist, recording_id, score}，失败返回空 dict。

    这里刻意不用 acoustid.match()：它的 parse_lookup_result 在 status!=ok 时
    只抛一句 "status: error"，把服务端给的 error.code / error.message 丢掉了
    （invalid API key、超配额、指纹过短全是这一句），出了事根本没法查。
    所以自己拿指纹、自己发查询，错误原样记下来。
    """
    if not api_key:
        return {}
    try:
        import acoustid
    except ImportError:
        log("  [warn] pyacoustid 未安装，跳过指纹识别")
        return {}

    try:
        duration, fp = acoustid.fingerprint_file(str(path))
        # pyacoustid 的 lookup() 只塞 client，塞不进 user，所以自己组参数走它的
        # _api_request（它负责把请求体做 gzip，这一步不能省）。
        params = {
            "format": "json",
            "client": api_key,
            "duration": int(duration),
            "fingerprint": fp,
            "meta": "recordings",
        }
        if user_key:
            params["user"] = user_key
        data = acoustid._api_request(acoustid._get_lookup_url(), params, timeout=REQ_TIMEOUT)
    except Exception as e:
        log(f"  [warn] AcoustID 失败: {e}")
        return {}
    finally:
        time.sleep(ACOUSTID_SLEEP)

    if not isinstance(data, dict) or data.get("status") != "ok":
        err = (data or {}).get("error") or {}
        if isinstance(err, dict):
            code = err.get("code")
            log(f"  [warn] AcoustID 拒绝请求: code={code} message={err.get('message')!r}")
            if code == 4:
                log("         code=4 一般是 key 填错了：client 要应用 key，user 要账号 key，两者不能对调")
            elif code == 21:
                log("         code=21 是缺少用户 key：把 ACOUSTID_USER_KEY 配上（2027-01-01 起 lookup 强制要求）")
            elif code == 6:
                log("         code=6 是超出配额：等一会儿再跑，别连续重试")
        else:
            log(f"  [warn] AcoustID 拒绝请求: {err!r}")
        return {}

    best = None
    best_score = 0.0
    for result in data.get("results") or []:
        try:
            score = float(result.get("score") or 0)
        except (TypeError, ValueError):
            continue
        recs = result.get("recordings") or []
        if not recs or score <= best_score:
            continue
        rec = recs[0]
        artists = rec.get("artists") or []
        artist = "".join((a.get("name") or "") + (a.get("joinphrase") or "") for a in artists).strip()
        best_score = score
        best = {
            "title": (rec.get("title") or "").strip(),
            "artist": artist,
            "recording_id": rec.get("id") or "",
            "score": score,
        }

    if best and best_score >= ACOUSTID_MIN_SCORE:
        log(
            f"  AcoustID 匹配: score={best_score:.2f} "
            f"title={best['title']!r} artist={best['artist']!r}"
        )
        return best
    if data.get("results"):
        log(f"  AcoustID 无把握的匹配（最高分 {best_score:.2f}，阈值 {ACOUSTID_MIN_SCORE}）")
    else:
        log("  AcoustID 库里没有这个指纹（count=0）")
    return {}


# ---------- 封面 ----------

def find_existing_cover(path):
    for ext in COVER_EXTS:
        p = path.with_suffix(ext)
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


def extract_embedded_cover(path):
    try:
        audio = MutagenFile(str(path))
    except Exception:
        return None
    if audio is None or audio.tags is None:
        return None

    try:
        for tag in audio.tags.values():
            if isinstance(tag, APIC) and tag.data:
                return tag.data, tag.mime or "image/jpeg"
    except Exception:
        pass

    try:
        pics = getattr(audio, "pictures", None)
        if pics:
            pic = pics[0]
            if isinstance(pic, Picture) and pic.data:
                return pic.data, pic.mime or "image/jpeg"
    except Exception:
        pass

    try:
        covers = audio.tags.get("covr")
        if covers:
            return bytes(covers[0]), "image/jpeg"
    except Exception:
        pass

    return None


def fetch_cover_caa(release_mbid):
    if not release_mbid:
        return None
    url = f"{CAA_BASE}/release/{release_mbid}/front-500"
    try:
        r = requests.get(url, timeout=REQ_TIMEOUT, headers={"User-Agent": USER_AGENT})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        if r.content:
            return r.content, "image/jpeg"
    except Exception as e:
        log(f"  [warn] Cover Art Archive 失败: {e}")
    finally:
        time.sleep(CAA_SLEEP)
    return None


def fetch_itunes_song(artist, title):
    """问 iTunes 要这首歌的流派和封面地址，一次请求拿全，别重复查。"""
    if not title:
        return {}
    term = f"{artist} {title}".strip()
    try:
        r = requests.get(
            f"{ITUNES_BASE}/search",
            params={"term": term, "media": "music", "entity": "song", "limit": 1},
            timeout=REQ_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results:
            return {}
        item = results[0]
        return {
            "genre": str(item.get("primaryGenreName") or "").strip(),
            "artist": str(item.get("artistName") or "").strip(),
            "album": str(item.get("collectionName") or "").strip(),
            "artwork": str(item.get("artworkUrl100") or ""),
        }
    except Exception as e:
        log(f"  [warn] iTunes 查询失败: {e}")
        return {}
    finally:
        time.sleep(ITUNES_SLEEP)


def fetch_cover_itunes(artist, title, song=None):
    song = song or fetch_itunes_song(artist, title)
    art = song.get("artwork")
    if not art:
        return None
    try:
        hd = art.replace("100x100bb", "600x600bb")
        r = requests.get(hd, timeout=REQ_TIMEOUT, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        return r.content, "image/jpeg"
    except Exception as e:
        log(f"  [warn] iTunes 封面失败: {e}")
        return None


COVER_MAX = 600
COVER_QUALITY = 82


def optimize_cover(path):
    """封面统一转渐进式 JPEG：先整张糊影再逐层细化，弱网下不会只画出上半截。
    同时压到 600px / q82，体积一般能砍掉一大半。"""
    try:
        from PIL import Image
    except ImportError:
        log("  [warn] 未安装 Pillow，跳过封面优化")
        return path
    try:
        before = path.stat().st_size
        im = Image.open(path)
        was_prog = bool(im.info.get("progressive"))
        im = im.convert("RGB")
        w, h = im.size
        # 自己的产物已经压过一轮了，就别再解压-重压一次：
        # JPEG 每重编码一代就掉一点细节，CI 每天跑，尺寸会慢慢烂掉
        if was_prog and max(w, h) <= COVER_MAX:
            log(f"  [skip] 封面已是 {max(w, h)}px 渐进式，不重复压缩")
            return path
        if max(w, h) > COVER_MAX:
            im.thumbnail((COVER_MAX, COVER_MAX), Image.LANCZOS)
        out = path.with_suffix(".jpg")
        tmp = out.with_name(out.stem + ".opt.jpg")
        im.save(tmp, "JPEG", quality=COVER_QUALITY, optimize=True,
                progressive=True, subsampling=1)
        after = tmp.stat().st_size
        if was_prog and after >= before:
            tmp.unlink(missing_ok=True)
            if out != path:
                path.unlink(missing_ok=True)
                path.rename(out)
            log(f"  [skip] 封面已优化: {out.name} ({after/1024:.0f} KB)")
            return out
        tmp.replace(out)
        if out != path:
            path.unlink(missing_ok=True)
        log(f"  封面优化: {out.name} {before/1024:.0f}KB → {after/1024:.0f}KB (渐进式)")
        return out
    except Exception as e:
        log(f"  [warn] 封面优化失败: {e}")
        return path


def save_cover(path, data, mime):
    ext = ".png" if "png" in (mime or "").lower() else ".jpg"
    out = path.with_suffix(ext)
    out.write_bytes(data)
    return optimize_cover(out)


def apply_cover_override(path, spec):
    """按 audio_overrides.json 里的 cover 落地封面（不做压缩，由调用方统一优化）。

    spec 是仓库内相对路径就直接用，是 http(s) 地址就下载存成 <stem>.<ext>。
    下载失败返回 None，交给后面的常规兜底。
    """
    if overrides.is_url(spec):
        try:
            r = requests.get(spec, timeout=REQ_TIMEOUT, headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            ext = ".png" if "png" in (r.headers.get("content-type") or "").lower() else ".jpg"
            out = path.with_suffix(ext)
            out.write_bytes(r.content)
            log(f"  封面按覆盖表下载: {out.name}")
            return out
        except Exception as e:
            log(f"  [warn] 覆盖表里的封面下载失败: {e}")
            return None
    p = Path(spec)
    if not p.exists():
        log(f"  [warn] 覆盖表里的封面不存在: {p}")
        return None
    target = p if p.stem == path.stem else path.with_suffix(p.suffix)
    if target != p:
        target.write_bytes(p.read_bytes())
    log(f"  封面按覆盖表使用: {p}")
    return target


# ---------- 歌词 ----------

def find_existing_lyrics(path):
    p = path.with_suffix(".lrc")
    if p.exists() and p.stat().st_size > 0:
        return p
    return None


def fetch_lyrics_lrclib(artist, title, album, duration):
    if not title:
        return None
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    if album:
        params["album_name"] = album
    if duration:
        params["duration"] = int(duration)

    try:
        r = requests.get(
            f"{LRCLIB_BASE}/get",
            params=params,
            timeout=REQ_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        if r.status_code == 200:
            d = r.json()
            text = d.get("syncedLyrics") or d.get("plainLyrics")
            if text:
                return text

        q = f"{artist} {title}".strip()
        r = requests.get(
            f"{LRCLIB_BASE}/search",
            params={"q": q},
            timeout=REQ_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        if r.status_code == 200:
            arr = r.json() or []
            if arr:
                return arr[0].get("syncedLyrics") or arr[0].get("plainLyrics")
    except Exception as e:
        log(f"  [warn] LRCLIB 失败: {e}")
    finally:
        time.sleep(LRCLIB_SLEEP)
    return None


# ---------- 写回标签 ----------

def write_tags(path, meta):
    try:
        audio = MutagenFile(str(path), easy=True)
        if audio is None:
            return
        if audio.tags is None:
            audio.add_tags()
        changed = False
        for key in ("title", "artist", "album", "genre"):
            val = (meta.get(key) or "").strip()
            if not val:
                continue
            cur = audio.tags.get(key)
            if isinstance(cur, list):
                cur_val = cur[0] if cur else ""
            elif isinstance(cur, str):
                cur_val = cur
            else:
                cur_val = ""
            if not cur_val:
                audio.tags[key] = [val]
                changed = True
        if changed:
            audio.save()
    except Exception as e:
        log(f"  [warn] 写回标签失败: {e}")


# ---------- 主流程 ----------

def iter_audio_files():
    if not AUDIO_ROOT.exists():
        return
    for dirpath, dirnames, filenames in os.walk(AUDIO_ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            p = Path(dirpath) / name
            if p.suffix.lower() in AUDIO_EXTS:
                yield p


def read_acoustid_keys():
    """读 AcoustID 的两个 key，返回 (应用 key, 用户 key)。

    应用 key 曾用名 ACOUSTID_API_KEY，但这个名字太含糊——历史上就是把用户 key
    填进去、被当成 client 发出去，服务端回 invalid API key，指纹层一直空转。
    现在改成 ACOUSTID_APP_KEY（client）+ ACOUSTID_USER_KEY（user），旧名字继续兼容。
    """
    app_key = os.environ.get("ACOUSTID_APP_KEY", "").strip()
    legacy = os.environ.get("ACOUSTID_API_KEY", "").strip()
    if not app_key and legacy:
        log("注意：ACOUSTID_API_KEY 已更名为 ACOUSTID_APP_KEY，本次仍按应用 key 使用（client）")
        app_key = legacy
    user_key = os.environ.get("ACOUSTID_USER_KEY", "").strip()

    if app_key and user_key and app_key == user_key:
        log("!! ACOUSTID_APP_KEY 与 ACOUSTID_USER_KEY 内容相同："
            "应用 key（client）和用户 key（user）是两个不同的值，请到 "
            "acoustid.org/new-application 与 acoustid.org/account/api-key 分别获取")
    return app_key, user_key


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="刮削 audio/ 下的音频元数据、封面与歌词")
    ap.add_argument("--force", action="store_true",
                    help="忽略缓存，全库重刮（默认只处理新增或改动过的文件）")
    ap.add_argument("--only", action="append", default=[], metavar="PATH",
                    help="只处理路径里包含这个片段的文件，可重复")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    force = args.force or os.environ.get("FORCE_SCRAPE", "").strip().lower() in ("1", "true", "yes")

    api_key, user_key = read_acoustid_keys()
    if api_key:
        log(f"已启用 AcoustID 指纹兜底（client=应用 key{', user=用户 key' if user_key else '，未配置用户 key'}）")
    else:
        log("未配置 ACOUSTID_APP_KEY：跳过指纹兜底，仅使用标签 + MusicBrainz")

    state = load_state()
    try:
        ov_table = overrides.load()
        problems = overrides.validate_paths(ov_table)
    except overrides.OverrideError as e:
        log(f"!! audio_overrides.json 有错：{e}")
        raise SystemExit(2)
    if ov_table:
        log(f"人工覆盖表生效：{len(ov_table)} 首")
    if problems:
        for p in problems:
            log(f"!! {p}")
        raise SystemExit(2)

    files = list(iter_audio_files())
    if args.only:
        picked = [p for p in files if any(frag in p.as_posix() for frag in args.only)]
        log(f"按 --only 过滤：{len(picked)}/{len(files)} 个文件")
        files = picked
    log(f"发现 {len(files)} 个音频文件{'（--force，全部重刮）' if force else ''}")
    if not files:
        save_state(state)
        return

    skipped = 0
    for idx, path in enumerate(files, 1):
        log(f"[{idx}/{len(files)}] {path}")
        key = path.as_posix()
        entry = state.setdefault(key, {})
        ov = overrides.for_path(ov_table, path)

        # 增量：文件没变、覆盖表没动、上次结论是 ok，就不再打任何外部接口。
        # 以前是每次都把全库重刮一遍，五首歌就要十几个请求，还常年喂出 503。
        sig = file_sig(path)
        osig = override_sig(ov)
        if (not force and entry.get("status") == "ok"
                and entry.get("sig") == sig and entry.get("ov") == osig):
            log("  [skip] 文件与覆盖表都没变，沿用上次结果")
            skipped += 1
            continue

        tags = read_tags(path)
        path_meta = parse_from_path(path)

        title = tags["title"] or path_meta["title"]
        artist = tags["artist"] or path_meta["artist"]
        album = tags["album"] or path_meta["album"]

        # 覆盖表写了标题或歌手：以它为准，别让在线检索把人工结果盖掉
        forced = bool(ov.get("title") or ov.get("artist"))
        if ov.get("title"):
            title = ov["title"].strip()
        if ov.get("artist"):
            artist = ov["artist"].strip()
        if ov.get("album"):
            album = ov["album"].strip()
        if forced:
            log(f"  按覆盖表: title={title!r} artist={artist!r} album={album!r}")

        # 第一层：MBID 精确查询
        recording = None
        if tags["mb_recording"] and not forced:
            log(f"  使用 MusicBrainz Recording ID: {tags['mb_recording']}")
            recording = mb_lookup_recording(tags["mb_recording"])

        # 第二层：MusicBrainz 文本搜索
        if not recording and title and not forced:
            log(f"  MusicBrainz 搜索: artist={artist!r} title={title!r}")
            recording = mb_search_recording(artist, title)

        # 第三层：AcoustID 指纹兜底
        acoustid_used = False
        if not recording and api_key and not forced:
            log("  MusicBrainz 未匹配，尝试 AcoustID 指纹识别")
            fp = identify_acoustid(path, api_key, user_key)
            if fp:
                acoustid_used = True
                title = fp.get("title") or title
                artist = fp.get("artist") or artist
                log("  使用 AcoustID 结果重新搜索 MusicBrainz")
                recording = mb_search_recording(artist, title)

        mb_info = extract_recording_info(recording) if recording else {}
        if mb_info:
            title = mb_info.get("title") or title
            artist = mb_info.get("artist") or artist
            album = mb_info.get("album") or album
            log(f"  MusicBrainz 匹配: title={title!r} artist={artist!r} album={album!r}")
        elif acoustid_used:
            log(f"  AcoustID 结果（未经 MusicBrainz 确认）: title={title!r} artist={artist!r}")
        else:
            log("  未匹配到 MusicBrainz 记录，保留标签/路径信息")

        if not title:
            log("  [skip] 无法识别标题")
            entry["status"] = "no_title"
            continue

        meta = {"title": title, "artist": artist, "album": album, "duration": tags["duration"]}

        # 封面：覆盖表 > 同目录已有 > 内嵌 > Cover Art Archive > iTunes
        itunes_song = {}
        existing = find_existing_cover(path)
        if ov.get("cover"):
            pinned = apply_cover_override(path, ov["cover"])
            if pinned:
                existing = pinned
            else:
                log("  [warn] 覆盖表封面未落地，退回自动刮削")
        if existing:
            log(f"  封面已存在: {existing.name}")
            existing = optimize_cover(existing)
            entry["cover"] = existing.name
        else:
            cover = extract_embedded_cover(path)
            source = "embedded"
            if not cover and mb_info.get("mb_release"):
                cover = fetch_cover_caa(mb_info["mb_release"])
                source = "caa"
            if not cover:
                itunes_song = fetch_itunes_song(artist, title)
                cover = fetch_cover_itunes(artist, title, itunes_song)
                source = "itunes"
            if cover:
                raw, mime = cover
                saved = save_cover(path, raw, mime)
                log(f"  封面已保存 ({source}): {saved.name}")
                entry["cover"] = saved.name
            else:
                log("  [warn] 未找到封面")
                entry["cover"] = None

        # 歌词：覆盖表说"没有"就真的不查，说"用这个文件"就直接用
        lyr_spec = ov.get("lyrics")
        if lyr_spec is False:
            log("  按覆盖表跳过歌词（这首歌没有歌词）")
            entry["lyrics"] = None
        elif isinstance(lyr_spec, str) and lyr_spec.strip():
            lp = Path(lyr_spec)
            if lp.exists():
                log(f"  歌词按覆盖表使用: {lp.name}")
                entry["lyrics"] = lp.name if lp.parent == path.parent else lyr_spec
            else:
                log(f"  [warn] 覆盖表歌词不存在: {lp}")
                entry["lyrics"] = None
        else:
            existing = find_existing_lyrics(path)
            if existing:
                log(f"  歌词已存在: {existing.name}")
                entry["lyrics"] = existing.name
            else:
                lrc = fetch_lyrics_lrclib(artist, title, album, tags["duration"])
                if lrc:
                    out = path.with_suffix(".lrc")
                    out.write_text(lrc, encoding="utf-8")
                    log(f"  歌词已保存: {out.name}")
                    entry["lyrics"] = out.name
                else:
                    log("  [warn] 未找到歌词")
                    entry["lyrics"] = None

        # 流派：文件标签 / MusicBrainz / iTunes 依次兜底，写回文件，manifest 就能自动分类
        genres = list(tags.get("genres") or [])
        for g in (mb_info.get("genres") or []):
            if g not in genres:
                genres.append(g)
        if not genres and entry.get("genres"):
            genres = list(entry["genres"])
        if not genres:
            if not itunes_song:
                itunes_song = fetch_itunes_song(artist, title)
            g = itunes_song.get("genre")
            if g:
                genres = [g.strip().lower()]
        if genres:
            log(f"  流派: {', '.join(genres)}")
            meta["genre"] = genres[0] if len(genres) == 1 else ", ".join(genres[:3])
        entry["genres"] = genres

        write_tags(path, meta)

        entry["status"] = "ok"
        entry["title"] = meta["title"]
        entry["artist"] = meta["artist"]
        entry["album"] = meta["album"]
        entry["mb_recording"] = mb_info.get("mb_recording", "")
        entry["mb_release"] = mb_info.get("mb_release", "")
        entry["acoustid_used"] = acoustid_used
        # 签名最后写：中途失败（no_title 等）不会留下"已完成"的标记
        entry["sig"] = sig
        entry["ov"] = osig
        entry["scraped_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    if skipped:
        log(f"跳过 {skipped} 首未变化的文件（要重刮加 --force）")
    save_state(state)
    log("刮削完成")


if __name__ == "__main__":
    main()
