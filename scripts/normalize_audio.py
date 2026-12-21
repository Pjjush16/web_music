#!/usr/bin/env python3
"""
把 audio/ 里非 m4a 的音频统一转成 AAC/M4A（96k, faststart），成功后删掉源文件。

为什么要有这一步：
  站点只播 AAC/M4A。WebM/Opus 体积小约 20%，但 iOS 17.4 之前完全不能播，
  而且这类文件默认不带 Cues 索引，浏览器无法把字节偏移映射到时间。
  刮削流程本身不下载音频，所以格式完全取决于丢进 audio/ 的文件；
  与其靠人记得转码，不如让流程保证出口格式唯一。

规则：
  - 已经是 .m4a 的跳过，不做二次有损转码（避免 mp3 -> aac 这类质量损失）。
  - 目标 .m4a 已存在时，直接删掉多余格式，保留 m4a。
  - 转码失败则保留原文件并报错，不删数据。
"""

import subprocess
import sys
from pathlib import Path

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".webm"}
TARGET_EXT = ".m4a"
ROOT = Path("audio")
BITRATE = "96k"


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
    todo = [p for p in files if p.suffix.lower() != TARGET_EXT]
    if not todo:
        print(f"全部已是 {TARGET_EXT}（共 {len(files)} 个音频文件）", flush=True)
        return 0
    failed = [p for p in todo if not convert(p)]
    if failed:
        print(f"有 {len(failed)} 个文件转换失败，请手动处理", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
