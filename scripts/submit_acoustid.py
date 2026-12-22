#!/usr/bin/env python3
"""把本库歌曲的指纹提交给 AcoustID（挂到指定的 MusicBrainz recording 上）。

为什么必须带 --mbid：AcoustID 的提交允许不带 MBID，但那种提交在 lookup 里
返回不了任何 recording（服务端按 track→mbid 映射组装结果），也就等于对我们
自己的刮削器毫无用处。所以流程是先在 MusicBrainz 建好录音，拿它的 MBID，
再把这个指纹挂上去。

用法（通常通过 .github/workflows/submit.yml 触发，key 从 Secrets 取）：

    ACOUSTID_APP_KEY=xxx ACOUSTID_USER_KEY=yyy \
      python3 scripts/submit_acoustid.py \
        --file "audio/情绪回收站 - 失落花园_.m4a" \
        --mbid 11111111-2222-3333-4444-555555555555 \
        --title 情绪回收站 --artist 失落花园_ --album 情绪回收站
"""
import argparse
import json
import os
import subprocess
import sys

import requests

SUBMIT_URL = "https://api.acoustid.org/v2/submit"
TIMEOUT = 30


def log(msg):
    print(msg, flush=True)


def fingerprint(path):
    """调 fpcalc 拿 (duration, fingerprint)。没装 fpcalc 就算了，不自己造轮子。"""
    try:
        out = subprocess.run(
            ["fpcalc", "-json", path], capture_output=True, text=True, timeout=300
        )
    except FileNotFoundError:
        sys.exit("找不到 fpcalc：apt-get install libchromaprint-tools")
    if out.returncode != 0:
        sys.exit(f"fpcalc 失败: {out.stderr.strip()[:400]}")
    data = json.loads(out.stdout)
    return int(round(float(data["duration"]))), data["fingerprint"]


def read_keys():
    # 和 scrape.py 同名同义：client 是应用 key，user 是账号 key，别对调
    app = os.environ.get("ACOUSTID_APP_KEY", "").strip()
    user = os.environ.get("ACOUSTID_USER_KEY", "").strip()
    if not app:
        sys.exit("缺少 ACOUSTID_APP_KEY（应用 key，acoustid.org/new-application）")
    if not user:
        sys.exit("缺少 ACOUSTID_USER_KEY（账号 key，acoustid.org/account/api-key）")
    return app, user


def main():
    ap = argparse.ArgumentParser(description="提交音频指纹到 AcoustID")
    ap.add_argument("--file", required=True, help="音频文件路径")
    ap.add_argument("--mbid", required=True, help="MusicBrainz recording MBID")
    ap.add_argument("--title", default="")
    ap.add_argument("--artist", default="")
    ap.add_argument("--album", default="")
    ap.add_argument("--dry-run", action="store_true", help="只算指纹不发请求")
    args = ap.parse_args()

    if not os.path.exists(args.file):
        sys.exit(f"文件不存在: {args.file}")

    duration, fp = fingerprint(args.file)
    log(f"指纹: {args.file}")
    log(f"  duration={duration}s fingerprint={len(fp)} chars {fp[:24]}…")
    log(f"  目标 recording: {args.mbid}")

    if args.dry_run:
        log("--dry-run，不提交")
        return

    app_key, user_key = read_keys()
    params = {
        "client": app_key,
        "user": user_key,
        "duration": duration,
        "fingerprint": fp,
        "mbid": args.mbid,
    }
    # 元数据只是给 AcoustID 页面上的人看的，不填也不影响归到 recording
    for key, val in (("track", args.title), ("artist", args.artist), ("album", args.album)):
        if val:
            params[key] = val

    r = requests.post(SUBMIT_URL, data=params, timeout=TIMEOUT,
                      headers={"User-Agent": "YAONET-Music/1.0 ( https://music.yaonet.de5.net )"})
    try:
        data = r.json()
    except Exception:
        sys.exit(f"HTTP {r.status_code}，非 JSON 响应: {r.text[:300]}")

    if data.get("status") != "ok":
        err = data.get("error") or {}
        log(f"提交被拒: HTTP {r.status_code} code={err.get('code')} message={err.get('message')!r}")
        if err.get("code") == 4:
            log("  code=4 = key 不对：client 要应用 key，user 要账号 key")
        elif err.get("code") == 8:
            log("  code=8 = 这个 MBID 不是合法录音，先去 MusicBrainz 确认录音已存在")
        elif err.get("code") == 6:
            log("  code=6 = 超出配额，等一会儿")
        sys.exit(1)

    subs = data.get("submissions") or []
    log(f"已提交 {len(subs)} 条:")
    for s in subs:
        log(f"  id={s.get('id')} status={s.get('status')}")
    log("提交是异步入库的，几分钟后可以用 -lookup 复核这个指纹")


if __name__ == "__main__":
    main()
