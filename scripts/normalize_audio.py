#!/usr/bin/env python3
"""
把 audio/ 里"有损且不是 m4a"的音频统一转成 AAC/M4A（96k, faststart），成功后删掉源文件。

为什么要有这一步：
  站点以 AAC/M4A 作统一的有损出口。WebM/Opus 体积小约 20%，但 iOS 17.4 之前
  完全不能播，而且这类文件默认不带 Cues 索引，浏览器无法把字节偏移映射到时间。
  刮削流程本身不下载音频，所以格式完全取决于丢进 audio/ 的文件；
  与其靠人记得转码，不如让流程保证有损出口唯一。

无损不能被"规范"掉：
  FLAC / WAV / AIFF / ALAC 是源质量本身，转成 96k AAC 是不可逆的降质。
  这类文件原样保留——浏览器原生支持 FLAC（Chrome 56+ / Firefox 51+ / Safari 11+），
  清单里也会优先选无损文件（build_manifest.py 的 FORMAT_PRIORITY）。
  同名下如果同时存在无损和 m4a，删掉 m4a：那是同一首歌的低质量副本。

规则：
  - .flac / .wav / .aiff 以及 ALAC 编码的 .m4a 原样保留，不转码。
  - 已经是有损 .m4a 的跳过，不做二次有损转码（避免 mp3 -> aac 这类质量损失）。
  - 有损源转 m4a；目标 .m4a 已存在时直接删掉多余格式。
  - 转码失败则保留原文件并报错，不删数据。
"""

import json
import subprocess
import sys
from pathlib import Path

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".webm"}
LOSSLESS_EXTS = {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac"}
TARGET_EXT = ".m4a"
ROOT = Path("audio")
BITRATE = "96k"


def codec_of(path: Path) -> str:
    """取音频编码名；取不到返回空串（按后缀判断）。"""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        streams = (json.loads(r.stdout or "{}") or {}).get("streams") or []
        return (streams[0].get("codec_name") or "").lower() if streams else ""
    except Exception:
        return ""


def is_lossless(path: Path) -> bool:
    ext = path.suffix.lower()
    if ext in LOSSLESS_EXTS:
        return True
    if ext == TARGET_EXT:                     # .m4a 可能是 AAC，也可能是 ALAC
        return codec_of(path) in {"alac", "flac"}
    return False


def convert(src: Path) -> bool:
    out = src.with_suffix(TARGET_EXT)
    if out.exists():
        src.unlink()
        print(f"删除重复格式 {src.name}（已有 {out.name}）", flush=True)
        return True
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-i", str(src),
        "-vn",                      # 丢掉附带的视频轨（有的源文件带封面视频）
        "-map_metadata", "0",       # 保留原有标签
        "-c:a", "aac", "-b:a", BITRATE, "-ac", "2",
        "-movflags", "+faststart",  # moov 放文件头：边下边播、能按字节定位到时间
        str(out),
    ]
    if subprocess.run(cmd).returncode != 0 or not out.exists() or out.stat().st_size < 1024:
        print(f"!! 转码失败，保留原文件：{src.name}", flush=True)
        if out.exists():
            out.unlink()
        return False
    src.unlink()
    print(f"转码 {src.name} -> {out.name}", flush=True)
    return True


def main() -> int:
    if not ROOT.exists():
        print("没有 audio/ 目录，跳过", flush=True)
        return 0
    files = [p for p in sorted(ROOT.rglob("*")) if p.is_file() and p.suffix.lower() in AUDIO_EXTS]
    if not files:
        print("audio/ 里没有音频文件", flush=True)
        return 0

    # 按「同目录 + 同名」分组：一组里最多留一份，无损优先
    groups = {}
    for p in files:
        groups.setdefault((p.parent, p.stem), []).append(p)

    kept_lossless, failed = [], []
    for (_, stem), group in sorted(groups.items()):
        lossless = [p for p in group if is_lossless(p)]
        if lossless:
            keep = lossless[0]
            kept_lossless.append(keep.name)
            for other in group:
                if other == keep or is_lossless(other):
                    continue
                other.unlink()
                print(f"删除有损副本 {other.name}（无损优先：{keep.name}）", flush=True)
            continue
        todo = [p for p in group if p.suffix.lower() != TARGET_EXT]
        if todo and not convert(todo[0]):
            failed.append(todo[0].name)

    if kept_lossless:
        print(f"保留无损 {len(kept_lossless)} 个（不转码）：{', '.join(kept_lossless)}", flush=True)
    if failed:
        print(f"有 {len(failed)} 个文件转换失败，请手动处理：{', '.join(failed)}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
