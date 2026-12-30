#!/usr/bin/env python3
"""掌上来财 · 本机配对管理（只在电脑终端运行，不经过网络）。

用法:
  python3 remote_pair.py                 生成 6 位一次性配对码（默认 10 分钟有效）
  python3 remote_pair.py --ttl 900       自定义有效期（秒，60..1800）
  python3 remote_pair.py --list          查看已配对设备
  python3 remote_pair.py --revoke ID     撤销一台设备；ID 用 all 撤销全部

设备文件只保存 token 的 SHA-256 摘要；配对码文件只保存配对码摘要。
"""
import argparse
import hashlib
import json
import os
import secrets
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DEVICES_FILE = os.path.join(HERE, "remote_devices.json")
PAIRING_FILE = os.path.join(HERE, "remote_pairing.json")
PAIR_PREFIX = "zlc-pair:"


def read_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return fallback


def write_private_json(path, value):
    tmp = "%s.tmp-%s" % (path, uuid.uuid4().hex[:8])
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def new_code(ttl):
    code = "%06d" % secrets.randbelow(1000000)
    now = time.time()
    state = {
        "version": 1,
        "codeHash": hashlib.sha256((PAIR_PREFIX + code).encode("utf-8")).hexdigest(),
        "createdAt": int(now * 1000),
        "expiresAt": now + ttl,
        "attempts": 0,
        "maxAttempts": 5,
    }
    write_private_json(PAIRING_FILE, state)
    until = time.strftime("%H:%M:%S", time.localtime(state["expiresAt"]))
    print("PAIR_CODE=%s" % code)
    print("一次性配对码：%s" % code)
    print("有效期至 %s（%d 分钟）；仅供一台新设备配对，成功使用或输错 5 次后作废。" % (until, ttl // 60))


def list_devices():
    devices = read_json(DEVICES_FILE, {"version": 1, "devices": []}).get("devices", [])
    if not devices:
        print("尚未配对任何设备。")
        return
    for d in devices:
        paired = time.strftime("%Y-%m-%d %H:%M", time.localtime((d.get("pairedAt") or 0) / 1000))
        print("%s  %s  配对于 %s  凭证摘要 %s…" % (d.get("id"), d.get("name"), paired, str(d.get("tokenHash") or "")[:8]))


def revoke(target):
    data = read_json(DEVICES_FILE, {"version": 1, "devices": []})
    before = len(data.get("devices", []))
    if target == "all":
        data["devices"] = []
    else:
        data["devices"] = [d for d in data.get("devices", []) if d.get("id") != target]
    removed = before - len(data["devices"])
    if removed == 0:
        print("没有找到对应设备，未改动。")
        return 1
    write_private_json(DEVICES_FILE, data)
    print("已撤销 %d 台设备；对应手机下次请求即失效，需重新配对。" % removed)
    return 0


def main():
    parser = argparse.ArgumentParser(description="掌上来财本机配对管理")
    parser.add_argument("--ttl", type=int, default=600, help="配对码有效期秒数，默认 600（10 分钟）")
    parser.add_argument("--list", action="store_true", help="列出已配对设备")
    parser.add_argument("--revoke", metavar="DEVICE_ID", help="撤销指定设备；all 撤销全部")
    args = parser.parse_args()
    if args.list:
        list_devices()
    elif args.revoke:
        sys.exit(revoke(args.revoke))
    else:
        if args.ttl < 60 or args.ttl > 1800:
            parser.error("--ttl 需在 60–1800 秒之间")
        new_code(args.ttl)


if __name__ == "__main__":
    main()
