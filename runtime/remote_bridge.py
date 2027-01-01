#!/usr/bin/env python3
"""旺财 v4 的远程 DSH 桥。

独立进程，通过 DSH Web 的同源签名 cookie 调用宿主 RPC；手机只和本进程说话。
覆盖：会话目录 / 工作区 / 历史 / 发送 + 实时事件流 / 停止 / 重命名 /
归档 / 置顶 / 选择模型与推理档位 / 新建会话。所有写操作都落到 DSH 本体。
"""
import base64
import datetime
import hashlib
import hmac
import http.server
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import wangcai_ledger as ledger
from wangcai_ledger import LedgerError

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
DSH_HOME = os.environ.get("DSH_HOME") or os.path.join(HOME, ".dsh")
CRED = os.path.join(DSH_HOME, ".credentials.yaml")
WORKSPACE_STORE = os.path.join(DSH_HOME, "storages", "workspace.json")
ATTACHMENT_ROOT = os.path.join(DSH_HOME, "attachments", "v1", "objects")
FILE_ATTACHMENT_ROOT = os.path.join(DSH_HOME, "attachments", "v1", "file-objects")
WANGCAI_DATA_DIR = os.path.abspath(os.environ.get("WANGCAI_DATA_DIR") or os.path.join(DSH_HOME, "wangcai"))
INBOX_DIR = os.path.join(WANGCAI_DATA_DIR, "inbox")
INBOX_FILES_DIR = os.path.join(INBOX_DIR, "files")
TOKEN_FILE = os.path.join(HERE, "bridge_token.txt")
DEVICES_FILE = os.path.join(HERE, "remote_devices.json")
PAIRING_FILE = os.path.join(HERE, "remote_pairing.json")
IDENTITY_FILE = os.path.join(HERE, "bridge_identity.json")
NAME_FILE = os.path.join(HERE, "bridge_name.txt")
APP_VERSION = "1.6.0"
PAIR_PREFIX = "zlc-pair:"
PORT = int(os.environ.get("BRIDGE_PORT", "3000"))

def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def load_secret():
    want = ("records", "client-connection/browser-session", "payload", "secret")
    found = None
    try:
        import yaml
        with open(CRED) as fh:
            found = yaml.safe_load(fh)["records"]["client-connection/browser-session"]["payload"]["secret"]
    except Exception:
        i = 0
        for line in open(CRED):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            key = s.split(":", 1)[0].strip().strip("'\"")
            if key == want[i] and indent == i * 2:
                i += 1
                if i == len(want):
                    found = s.split(":", 1)[1].strip().strip("'\"")
                    break
    if not found:
        raise RuntimeError("browser session secret missing")
    return b64d(found)


SECRET = load_secret()
_port_lock = threading.Lock()
_ds_port = {"port": None, "at": 0.0}


def _desktop_pids():
    if os.name == "nt":
        # Windows 没有 pgrep；只查找 DSH 桌面主进程，不按端口猜测进程归属。
        script = (
            "$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "
            "'dsh-desktop-host|DeepSeek Harness' } | Select-Object -ExpandProperty ProcessId; "
            "$p"
        )
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                 capture_output=True, text=True, timeout=8).stdout
            return [x.strip() for x in out.split() if x.strip().isdigit()]
        except Exception:
            return []
    try:
        # macOS 的 pgrep 只匹配进程名（会截断长脚本参数），找不到 Electron 主进程。
        # 读取 ps 的完整命令行，只认真正加载 dsh-desktop-host 的进程。
        out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, timeout=3).stdout
        marker = "dsh-desktop-host/lib/index.js"
        return [cols[0] for line in out.splitlines() if marker in line
                for cols in [line.strip().split(None, 1)] if cols and cols[0].isdigit()]
    except Exception:
        return []


def _candidate_ports():
    ports = []
    env = os.environ.get("DSH_WEB_URL", "")
    try:
        p = urllib.parse.urlparse(env).port
        if p:
            ports.append(int(p))
    except Exception:
        pass
    for pid in _desktop_pids():
        try:
            if os.name == "nt":
                script = ("Get-NetTCPConnection -State Listen -OwningProcess %s -ErrorAction SilentlyContinue | "
                          "Where-Object { $_.LocalAddress -in @('127.0.0.1','::1') } | "
                          "Select-Object -ExpandProperty LocalPort") % int(pid)
                out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                     capture_output=True, text=True, timeout=6).stdout
                for line in out.splitlines():
                    if line.strip().isdigit():
                        p = int(line.strip())
                        if p not in ports:
                            ports.append(p)
            else:
                out = subprocess.run(["lsof", "-nP", "-a", "-p", pid, "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True, timeout=3).stdout
                for line in out.splitlines()[1:]:
                    cols = line.split()
                    if len(cols) < 9:
                        continue
                    name = cols[8]
                    m = re.search(r"127\.0\.0\.1:(\d+)$", name)
                    if m:
                        p = int(m.group(1))
                        if p not in ports:
                            ports.append(p)
        except Exception:
            pass
    return ports


def _cookie_for(authority):
    now = int(time.time() * 1000)
    payload = {"version": 1, "authority": authority, "issuedAt": now - 1000, "expiresAt": now + 3600000}
    body = b64u(json.dumps(payload, separators=(",", ":")).encode())
    sig = b64u(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    name = "dsh-auth-" + b64u(hashlib.sha256(authority.encode()).digest())
    return name + "=v1." + body + "." + sig


class RpcError(Exception):
    pass


def rpc(method, args, args_key="request", timeout=30, flat=False):
    """调用 DSH typert gateway；端口变了自动重找一次。"""
    last = None
    ports = []
    with _port_lock:
        if _ds_port["port"] and time.time() - _ds_port["at"] < 15:
            ports = [_ds_port["port"]]
    if not ports:
        ports = _candidate_ports()
    if not ports:
        raise RpcError("DSH 不在运行")
    for attempt in range(2):
        for port in ports:
            authority = "127.0.0.1:%d" % port
            wire_args = args if flat else {args_key: args}
            envelope = {"type": "client-request", "rpcId": str(uuid.uuid4()), "method": method, "payload": {"args": wire_args}}
            req = urllib.request.Request("http://%s/api/%s" % (authority, method), data=json.dumps(envelope).encode(), method="POST", headers={"Content-Type": "application/json", "Cookie": _cookie_for(authority)})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read())
                result = data.get("result") or {}
                if not result.get("ok"):
                    err = result.get("error") or {}
                    raise RpcError(err.get("message") or err.get("code") or "DSH 拒绝请求")
                with _port_lock:
                    _ds_port.update(port=port, at=time.time())
                return result.get("value")
            except RpcError:
                raise
            except urllib.error.HTTPError as exc:
                last = "HTTP %s" % exc.code
                # 桌面主进程还会开放若干内部监听端口；它们可能返回 401/403，
                # 不能据此断定“DSH 不可达”，继续尝试同一进程的其它端口。
                continue
            except Exception as exc:
                last = type(exc).__name__
        if attempt == 0:
            time.sleep(0.15)
            ports = _candidate_ports()
            with _port_lock:
                _ds_port["port"] = None
    raise RpcError("DSH 暂不可达（%s）" % (last or "unknown"))


def model_catalog():
    """实时读取桌面 DSH 的模型目录；手机端不维护另一份模型名单。

    只做结构归一化，保留 DSH 返回的分组顺序、模型顺序、真实名称、描述、
    推理档位、默认档位和提供方徽标，不补造任何模型或说明。
    """
    raw = rpc("models/catalog", {}, flat=True)
    if not isinstance(raw, dict) or not isinstance(raw.get("groups"), list):
        raise RpcError("模型目录响应格式异常")
    groups = []
    for source_group in raw["groups"]:
        if not isinstance(source_group, dict):
            continue
        gid = source_group.get("id")
        if not isinstance(gid, str) or not gid:
            continue
        gname = source_group.get("name")
        models = []
        seen = set()
        for source_model in source_group.get("models") or []:
            if not isinstance(source_model, dict):
                continue
            mid = source_model.get("id")
            if not isinstance(mid, str) or not mid or mid in seen:
                continue
            seen.add(mid)
            mname = source_model.get("name")
            model = {
                "id": mid,
                "name": mname if isinstance(mname, str) and mname else mid,
                "efforts": [],
            }
            desc = source_model.get("description")
            if isinstance(desc, str) and desc:
                model["description"] = desc
            reasoning = source_model.get("reasoning")
            if isinstance(reasoning, dict):
                options = []
                effort_ids = set()
                for effort in reasoning.get("efforts") or []:
                    if not isinstance(effort, dict):
                        continue
                    eid = effort.get("id")
                    if not isinstance(eid, str) or not eid or eid in effort_ids:
                        continue
                    effort_ids.add(eid)
                    ename = effort.get("name")
                    option = {"id": eid, "name": ename if isinstance(ename, str) and ename else eid}
                    edesc = effort.get("description")
                    if isinstance(edesc, str) and edesc:
                        option["description"] = edesc
                    options.append(option)
                model["efforts"] = [option["id"] for option in options]
                model["effortOptions"] = options
                default = reasoning.get("defaultEffort")
                if isinstance(default, str) and default in effort_ids:
                    model["defaultEffort"] = default
            badge = source_model.get("badge")
            if isinstance(badge, dict):
                text = badge.get("text")
                if isinstance(text, str) and text:
                    tone = badge.get("tone")
                    model["badge"] = {
                        "text": text,
                        "tone": tone if tone in ("info", "success", "warning", "danger", "neutral") else "neutral",
                    }
            models.append(model)
        if models:
            groups.append({"id": gid, "name": gname if isinstance(gname, str) and gname else gid, "models": models})
    return groups


def workspace_state():
    try:
        with open(WORKSPACE_STORE) as fh:
            data = json.load(fh)
    except Exception:
        return [], set(), [], {}
    tables = data.get("tables") or {}
    wsmap = tables.get("workspaces") or {}
    envs = tables.get("environments") or {}
    glob = data.get("global") or {}
    out = []
    by_session = {}
    for wid in glob.get("workspaceIds") or []:
        w = wsmap.get(wid) or {}
        env = envs.get(w.get("defaultEnvironmentId")) or {}
        paths = [r.get("path") for r in env.get("resources") or [] if r.get("path")]
        title = w.get("title") or "工作区"
        if title == "default-workspace":
            title = "默认工作区"
        item = {"id": wid, "title": title, "path": paths[0] if paths else "", "sessionIds": [str(x) for x in w.get("sessionIds") or []]}
        out.append(item)
        for sid in item["sessionIds"]:
            by_session[sid] = item
    archived = {str(x) for x in glob.get("archivedSessionIds") or []}
    pinned = [str(x) for x in glob.get("pinnedSessionIds") or []]
    return out, archived, pinned, by_session


def session_view(item, ws_by_session, archived, pinned):
    proj = ((item.get("projections") or {}).get("values") or {})
    sid = item.get("sessionId")
    title = proj.get("title")
    if not title:
        title = "新对话"
    ms = proj.get("modelSelection") or {}
    # The Session-local selection is projected as `next`; `lastUsed` only catches up after the next turn.
    chosen = ms.get("next") or ms.get("lastUsed") or {}
    cwd = item.get("cwd") or ""
    ws = ws_by_session.get(sid)
    # 与 App 工作区列表保持同一归属规则：注册成员优先，没有注册记录的旧会话按 cwd 兜底。
    if ws is None and cwd:
        for candidate in _workspace_items:
            if candidate.get("path") == cwd:
                ws = candidate
                break
    pending = bool((proj.get("userQuestions") or {}).get("active")) or bool(item.get("pendingInput"))
    return {
        "id": sid,
        "title": title,
        "cwd": cwd or (ws or {}).get("path") or "",
        "workspaceId": (ws or {}).get("id") or "",
        "workspaceTitle": (ws or {}).get("title") or "未分组",
        "running": bool(item.get("running")),
        "pending": pending,
        "updatedAt": item.get("updatedAt") or 0,
        "createdAt": proj.get("createdAt") or item.get("updatedAt") or 0,
        "provider": chosen.get("provider") or "",
        "model": chosen.get("model") or "",
        "reasoningEffort": chosen.get("reasoningEffort") or "",
        "archived": sid in archived,
        "pinned": sid in pinned,
        "pinRank": pinned.index(sid) if sid in pinned else 10**6,
        "agentPreset": proj.get("agentPreset") or "",
        "blank": bool(item.get("blank")) or bool((proj.get("sessionListMetadata") or {}).get("blank")),
    }


_workspace_items = []


def _is_subagent(item):
    """子智能体是内部执行记录，不属于用户在手机上管理的会话列表。"""
    if item.get("origin") == "subagent":
        return True
    proj = ((item.get("projections") or {}).get("values") or {})
    return bool(proj.get("subagent"))


def list_sessions():
    global _workspace_items
    value = rpc("session/list", {}, "_request") or {}
    ws, archived, pinned, by_sid = workspace_state()
    _workspace_items = ws
    rows = [session_view(it, by_sid, archived, pinned) for it in value.get("items") or [] if not _is_subagent(it)]
    rows.sort(key=lambda r: (0 if r["pinned"] else 1, r["pinRank"], -int(r["updatedAt"] or 0)))
    return rows, ws, sorted(archived), pinned


DIRECT_TTL = 10
_direct_cache = {"at": 0.0, "urls": []}
_direct_lock = threading.Lock()


def parse_direct_candidates(text, port=None):
    """从本机物理网卡的 ifconfig 输出取可入站的 IPv6 地址。

    只选全局单播、非临时/非弃用地址；中继地址不写在这里。DHCP/隐私 temporary
    地址会轮换，选它会增加手机刚连上就失效的概率。这里是只读探测，不修改路由。
    """
    port = PORT if port is None else int(port)
    out = []
    iface = ""
    for line in text.splitlines():
        if line and not line[0].isspace():
            iface = line.split(":", 1)[0].split()[0]
            continue
        parts = line.split()
        if "inet6" not in parts or not re.match(r"^(?:en|eth|wl|wlan)", iface):
            continue
        i = parts.index("inet6")
        if i + 1 >= len(parts):
            continue
        addr = parts[i + 1].split("%", 1)[0]
        flags = set(parts[i + 2:])
        if flags.intersection({"temporary", "deprecated", "tentative", "duplicate"}):
            continue
        try:
            ip = ipaddress.IPv6Address(addr)
        except ValueError:
            continue
        if not ip.is_global or ip.is_multicast:
            continue
        url = "http://[%s]:%d" % (ip.compressed, port)
        if url not in out:
            out.append(url)
    return out


def parse_windows_direct_candidates(rows, port=None):
    """解析 Windows Get-NetIPAddress 的 JSON；只暴露全局、首选、非跳数源地址。"""
    port = PORT if port is None else int(port)
    if isinstance(rows, dict):
        rows = [rows]
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("SkipAsSource") or row.get("AddressState") != "Preferred":
            continue
        iface = str(row.get("InterfaceAlias") or "")
        if any(word in iface.lower() for word in ("loopback", "isatap", "teredo", "pseudo", "vpn", "wintun")):
            continue
        try:
            ip = ipaddress.IPv6Address(str(row.get("IPAddress") or "").split("%", 1)[0])
        except ValueError:
            continue
        if not ip.is_global or ip.is_multicast:
            continue
        url = "http://[%s]:%d" % (ip.compressed, port)
        if url not in out:
            out.append(url)
    return out


def _windows_ipv6_rows():
    script = (
        "Get-NetIPAddress -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
        "Select-Object IPAddress,InterfaceAlias,AddressState,SkipAsSource | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=4)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    return json.loads(proc.stdout)


def local_direct_candidates(ttl=DIRECT_TTL):
    """返回电脑当前可供手机直连的 IPv6 地址（限认证后的 bootstrap 使用）。"""
    now = time.monotonic()
    with _direct_lock:
        if ttl > 0 and _direct_cache["urls"] and now - _direct_cache["at"] < ttl:
            return list(_direct_cache["urls"])
    try:
        if os.name == "nt":
            urls = parse_windows_direct_candidates(_windows_ipv6_rows(), PORT)
        else:
            proc = subprocess.run(["ifconfig", "-a"], capture_output=True, text=True, timeout=3)
            urls = parse_direct_candidates(proc.stdout, PORT) if proc.returncode == 0 else []
    except Exception as exc:
        print("[net] IPv6 discovery unavailable: %s: %s" % (type(exc).__name__, str(exc)[:120]), file=sys.stderr, flush=True)
        urls = []
    with _direct_lock:
        _direct_cache["at"] = now
        _direct_cache["urls"] = list(urls)
    return urls


def bootstrap(device=None):
    rows, ws, archived, pinned = list_sessions()
    models = []
    models_error = ""
    try:
        models = model_catalog()
    except Exception as exc:
        models_error = "读取电脑端模型目录失败，请稍后重试"
        print("[models] catalog unavailable: %s: %s" % (type(exc).__name__, str(exc)[:200]), file=sys.stderr, flush=True)
    identity = instance_identity()
    result = {"ok": True, "time": int(time.time() * 1000), "host": identity["name"], "instanceId": identity["instanceId"], "computerName": identity["name"], "serverVersion": APP_VERSION, "sessions": rows, "workspaces": ws, "archivedSessionIds": archived, "pinnedSessionIds": pinned, "models": models, "directCandidates": local_direct_candidates()}
    if models_error:
        result["modelsError"] = models_error
    if device:
        result["device"] = _public_device(device)
    return result


def _text_of(content):
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts)


def _images_of(content):
    """会话里的图片已由 DSH 持久化为附件引用；历史接口只暴露安全的附件元数据。"""
    images = []
    for block in content or []:
        if not isinstance(block, dict) or block.get("type") != "image":
            continue
        att = block.get("attachment") or {}
        aid = str(att.get("attachmentId") or "")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", aid):
            continue
        media = att.get("mediaType")
        if media not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
            continue
        images.append({
            "id": aid, "mediaType": media,
            "width": att.get("width") or 0, "height": att.get("height") or 0,
            "bytes": att.get("bytes") or 0, "name": str(att.get("name") or "")[:120],
        })
    return images


def _files_of(content):
    """普通文件由 DSH 保存为 file attachment；只暴露下载所需的元数据。"""
    files = []
    for block in content or []:
        if not isinstance(block, dict) or block.get("type") != "file":
            continue
        att = block.get("attachment") or {}
        aid = str(att.get("attachmentId") or "")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", aid):
            continue
        name = re.sub(r"[\\/\x00-\x1f]", "_", str(att.get("name") or "文件"))[:180] or "文件"
        files.append({"id": aid, "name": name, "bytes": int(att.get("bytes") or 0), "mediaType": str(att.get("mediaType") or "")[:100]})
    return files


IMAGE_LIMIT = 6 * 1024 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")


def _prompt_parts(text, raw_images, raw_files=None):
    """把手机选择的图片与已上传文件的 receiptId 作为 PromptContentPart 交给 DSH。"""
    if raw_images is None:
        raw_images = []
    if not isinstance(raw_images, list) or len(raw_images) > 4:
        raise ValueError("一条消息最多添加 4 张图片")
    parts = []
    if raw_files is None:
        raw_files = []
    if not isinstance(raw_files, list) or len(raw_files) > 8:
        raise ValueError("一条消息最多添加 8 个文件")
    for receipt in raw_files:
        if not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f-]{36}", receipt.lower()):
            raise ValueError("文件回执无效，请重新添加")
        parts.append({"type": "file", "receiptId": receipt})
    for entry in raw_images:
        if not isinstance(entry, dict):
            raise ValueError("图片格式无效")
        media = str(entry.get("mediaType") or "")
        if media not in IMAGE_TYPES:
            raise ValueError("只支持 PNG、JPG、WebP、GIF 图片")
        encoded = str(entry.get("data") or "")
        if encoded.startswith("data:"):
            header, sep, encoded = encoded.partition(",")
            if not sep or ";base64" not in header:
                raise ValueError("图片编码无效")
        encoded = re.sub(r"\s+", "", encoded)
        if not encoded or len(encoded) > (IMAGE_LIMIT * 4 // 3 + 8):
            raise ValueError("单张图片不能超过 6MB")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception:
            raise ValueError("图片编码无效")
        is_png = raw.startswith(b"\x89PNG\r\n\x1a\n")
        is_jpg = raw.startswith(b"\xff\xd8\xff")
        is_gif = raw[:6] in (b"GIF87a", b"GIF89a")
        is_webp = raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        if not {"image/png": is_png, "image/jpeg": is_jpg, "image/gif": is_gif, "image/webp": is_webp}[media]:
            raise ValueError("图片内容与格式不符")
        part = {"type": "image", "mediaType": media, "data": encoded}
        name = str(entry.get("name") or "").strip()
        if name:
            part["name"] = re.sub(r"[\\/\x00-\x1f]", "_", name)[:80]
        parts.append(part)
    if text:
        parts.append({"type": "text", "text": text})
    return parts


def attachment_path(attachment_id):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", attachment_id or ""):
        return None
    digest = attachment_id.split(":", 1)[1]
    return os.path.join(ATTACHMENT_ROOT, digest[:2], digest)


def file_attachment_path(attachment_id):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", attachment_id or ""):
        return None
    digest = attachment_id.split(":", 1)[1]
    return os.path.join(FILE_ATTACHMENT_ROOT, digest[:2], digest)


MAX_FILE_SIZE = 20 * 1024 * 1024


def upload_file(session_id, name, media_type, raw, timeout=60):
    """把原始字节交给 DSH 的附件存储，返回可放入 prompt 的 receiptId。"""
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,160}", session_id or ""):
        raise ValueError("会话编号无效")
    name = re.sub(r"[\\/\x00-\x1f]", "_", str(name or "").strip())[:180]
    if not name:
        raise ValueError("文件名不能为空")
    if len(raw) > MAX_FILE_SIZE:
        raise ValueError("单个文件不能超过 20MB")
    # DSH 用 mediaType 查询参数区分「提示图片」与「普通文件」：带上它会走图片白名单。
    # 这里始终把字节原样保存为普通文件，类型只作为前端展示/下载线索，不交给这条通道。
    media_type = str(media_type or "").strip()
    if media_type and not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", media_type):
        raise ValueError("文件类型无效")
    params = {"sessionId": session_id, "name": name}
    path = "/api/session/uploadFileBinary?" + urllib.parse.urlencode(params)
    last = None
    ports = _candidate_ports()
    for attempt in range(2):
        for port in ports:
            authority = "127.0.0.1:%d" % port
            req = urllib.request.Request("http://%s%s" % (authority, path), data=raw, method="POST", headers={"Content-Type": "application/octet-stream", "Cookie": _cookie_for(authority), "Content-Length": str(len(raw))})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read()) or {}
                if not data.get("ok"):
                    err = data.get("error") or {}
                    raise RpcError(err.get("message") if isinstance(err, dict) else "DSH 拒绝了文件")
                value = data.get("value") or {}
                if not value.get("receiptId"):
                    raise RpcError("DSH 没有返回文件回执")
                return value
            except RpcError:
                raise
            except urllib.error.HTTPError as exc:
                last = "HTTP %s" % exc.code
                if exc.code != 404:
                    break
            except Exception as exc:
                last = type(exc).__name__
        if attempt == 0:
            time.sleep(0.15)
            ports = _candidate_ports()
    raise RpcError("文件上传失败（%s）" % (last or "DSH 不可达"))


def execute_command(session_id, line):
    line = str(line or "").strip()
    if not session_id or len(line) < 2 or len(line) > 4000 or not line.startswith("/") or "\n" in line or "\r" in line:
        raise ValueError("指令格式无效")
    value = rpc("commands/execute", {"agentId": session_id, "line": line, "submittedAttachments": []}, flat=True, timeout=180) or {}
    return {"ok": True, "commandId": value.get("commandId") or "", "result": value.get("result") or {"kind": "error", "text": "DSH 没有返回指令结果"}}


def export_session(session_id, include_descendants=True, timeout=300):
    """从 DSH 导出 ZIP；返回 (bytes, filename)。"""
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,160}", session_id or ""):
        raise ValueError("会话编号无效")
    qs = urllib.parse.urlencode({"sessionId": session_id, "includeDescendants": "true" if include_descendants else "false"})
    path = "/api/session.export?" + qs
    last = None
    for attempt in range(2):
        for port in _candidate_ports():
            authority = "127.0.0.1:%d" % port
            req = urllib.request.Request("http://%s%s" % (authority, path), headers={"Cookie": _cookie_for(authority)})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read(256 * 1024 * 1024 + 1)
                    if len(raw) > 256 * 1024 * 1024:
                        raise RpcError("导出文件超过 256MB")
                    ctype = resp.headers.get("Content-Type") or ""
                    if "zip" not in ctype.lower() or not raw.startswith(b"PK"):
                        raise RpcError("DSH 返回的不是会话归档")
                    name = "%s.zip" % session_id
                    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", resp.headers.get("Content-Disposition") or "")
                    if m:
                        name = os.path.basename(urllib.parse.unquote(m.group(1)))
                    return raw, name
            except RpcError:
                raise
            except urllib.error.HTTPError as exc:
                last = "HTTP %s" % exc.code
                if exc.code != 404:
                    break
            except Exception as exc:
                last = type(exc).__name__
        if attempt == 0:
            time.sleep(0.15)
    raise RpcError("会话导出失败（%s）" % (last or "DSH 不可达"))


def image_mime(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _subagent_address(session_id):
    """历史子代理会话是真实存在但不可继续的只读记录；读取必须带 durable parent address。"""
    value = rpc("session/list", {}, "_request") or {}
    for item in value.get("items") or []:
        if item.get("sessionId") != session_id or item.get("origin") != "subagent":
            continue
        identity = ((item.get("projections") or {}).get("values") or {}).get("subagent") or {}
        parent = item.get("parentSessionId")
        mode = identity.get("mode") if isinstance(identity, dict) else None
        if parent and mode in ("continuable", "one-shot"):
            return {"kind": "subagent", "parentSessionId": parent, "childSessionId": session_id, "mode": mode}
    return None


DELIVERY_ID_RE = re.compile(r"wc_[0-9a-f]{24}")


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def _parse_utc(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def _delivery_record(delivery_id):
    """Return (metadata, data path) for a live outbox item, never an arbitrary path."""
    if not DELIVERY_ID_RE.fullmatch(str(delivery_id or "")):
        return None
    meta_path = os.path.join(INBOX_DIR, delivery_id + ".json")
    data_path = os.path.join(INBOX_FILES_DIR, delivery_id)
    try:
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
        if not isinstance(meta, dict) or meta.get("id") != delivery_id:
            return None
        if _parse_utc(meta.get("expiresAt")) <= _utcnow():
            for path in (meta_path, data_path):
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
            return None
        if os.path.islink(data_path) or not os.path.isfile(data_path):
            return None
        return meta, data_path
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def list_deliveries(session_id):
    """Files emitted by the agent for one session; public metadata only."""
    rows = []
    try:
        names = sorted(os.listdir(INBOX_DIR))
    except OSError:
        return rows
    for name in names:
        if not name.endswith(".json") or not DELIVERY_ID_RE.fullmatch(name[:-5]):
            continue
        found = _delivery_record(name[:-5])
        if not found:
            continue
        meta, data_path = found
        if meta.get("sessionId") != session_id:
            continue
        try:
            if os.path.getsize(data_path) != int(meta.get("bytes", -1)):
                continue
        except (OSError, ValueError, TypeError):
            continue
        rows.append({
            "id": meta["id"], "name": str(meta.get("name") or "文件"), "bytes": int(meta["bytes"]),
            "mediaType": str(meta.get("mediaType") or "application/octet-stream"),
            "createdAt": str(meta.get("createdAt") or ""),
        })
    return sorted(rows, key=lambda row: row["createdAt"])


def history(session_id):
    try:
        value = rpc("session/events", {"address": {"kind": "session", "sessionId": session_id}, "maxMessages": 260}, timeout=40) or {}
    except RpcError as exc:
        if "durable parent address" not in str(exc):
            raise
        address = _subagent_address(session_id)
        if not address:
            raise
        value = rpc("session/events", {"address": address, "maxMessages": 260}, timeout=40) or {}
    records = value.get("records") or []
    messages = []
    command_runs = {}
    command_done = set()
    for rec in records:
        ev = rec.get("event") if isinstance(rec, dict) else None
        if not isinstance(ev, dict):
            continue
        typ = ev.get("type")
        data = ev.get("data") or {}
        seq = ev.get("seq")
        stamp = ev.get("time")
        if typ == "user/message":
            source = data.get("source") or {}
            if data.get("role") != "user" or source.get("kind") not in ("user", None):
                continue
            text = _text_of(data.get("content"))
            images = _images_of(data.get("content"))
            files = _files_of(data.get("content"))
            if text.strip() or images or files:
                row = {"seq": seq, "role": "user", "text": text[:12000], "time": stamp}
                if images:
                    row["images"] = images
                if files:
                    row["files"] = files
                messages.append(row)
        elif typ == "command/run":
            source = data.get("source") or {}
            cid = str(data.get("commandId") or "")
            if cid and source.get("kind") == "user":
                command_runs[cid] = {"name": str(data.get("name") or "").lstrip("/"), "args": str(data.get("args") or "")[:1000], "time": stamp, "seq": seq}
        elif typ == "command/done":
            cid = str(data.get("commandId") or "")
            run = command_runs.get(cid)
            if run and cid not in command_done:
                command_done.add(cid)
                text = str(data.get("text") or "")
                messages.append({"seq": seq, "role": "command", "command": run["name"], "args": run["args"], "text": text[:24000], "ok": data.get("kind") == "success", "time": stamp})
        elif typ == "assistant/message":
            msg = data.get("message") or {}
            text = _text_of(msg.get("content"))
            if text.strip():
                messages.append({"seq": seq, "role": "assistant", "text": text[:30000], "time": stamp, "model": (msg.get("source") or {}).get("model") or ""})
    # Agent-sent files are local outbox items, authenticated by the normal device token.
    # Each is its own assistant row so a file accompanied by no prose is still visible.
    for item in list_deliveries(session_id):
        messages.append({
            "seq": "delivery:" + item["id"], "role": "assistant", "text": "", "time": item["createdAt"],
            "model": "", "files": [item], "delivered": True,
        })
    return {"ok": True, "sessionId": session_id, "cursor": value.get("cursor"), "messages": messages[-160:], "truncated": bool(value.get("hasMore")) or len(records) >= 260}


def rpc_call(method, args, key="request", timeout=30):
    return {"ok": True, "value": rpc(method, args, key, timeout)}


def stop_session(session_id):
    CANCELLED.add(session_id)
    rpc("session/cancel", {"sessionId": session_id})
    return {"ok": True}


def rename_session(session_id, title):
    title = (title or "").strip()
    if not title:
        raise RpcError("标题不能为空")
    rpc("session/rename", {"sessionId": session_id, "title": title[:120]})
    return {"ok": True}


def mutate_workspace(kind, session_id):
    allowed = {"archiveSession": "archivedSessionIds", "unarchiveSession": "archivedSessionIds", "pinSession": "pinnedSessionIds", "unpinSession": "pinnedSessionIds"}
    if kind not in allowed:
        raise RpcError("bad action")
    value = rpc("workspace/" + kind, {"sessionId": session_id}) or {}
    return {"ok": True, "value": value}


def select_model(session_id, provider, model, effort=None):
    args = {"sessionId": session_id, "provider": provider, "model": model}
    if effort:
        args["reasoningEffort"] = effort
    value = rpc("session/selectModel", args) or {}
    return {"ok": True, "selected": value.get("selected") or {}}


def create_session(workspace_id=None, cwd=None):
    args = {}
    if workspace_id:
        args["workspaceId"] = workspace_id
    elif cwd:
        args["cwd"] = cwd
    else:
        # 市场插件的新会话按通用默认落在用户目录；本机微信通道的独立桥沿用微信工作区。
        args["cwd"] = os.path.join(HOME, ".dsh", "im") if os.environ.get("WANGCAI_LOCAL_BRIDGE") == "1" else HOME
    value = rpc("session/create", args) or {}
    sid = value.get("sessionId")
    if not sid:
        raise RpcError("宿主没有返回会话 id")
    return {"ok": True, "sessionId": sid}


_device_lock = threading.RLock()
_pair_lock = threading.RLock()


class PairError(Exception):
    def __init__(self, message, status=403):
        super().__init__(message)
        self.status = status


def _read_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
        return value
    except FileNotFoundError:
        return fallback


def _write_private_json(path, value):
    """原子写入仅当前用户可读的凭据/状态文件。"""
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
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


_identity_lock = threading.Lock()


def _default_computer_name():
    """全新安装默认使用中性名称；用户自定义名称由 BRIDGE_NAME / bridge_name.txt 提供。"""
    return "我的电脑"


def instance_identity():
    """本机稳定身份：同一份数据目录首次启动生成，升级桥/重启电脑都不轮换。"""
    with _identity_lock:
        try:
            data = _read_json(IDENTITY_FILE, None)
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(data.get("instanceId") or "")):
            data = {"version": 1, "instanceId": uuid.uuid4().hex, "createdAt": int(time.time() * 1000)}
        name = ""
        try:
            name = os.environ.get("BRIDGE_NAME", "").strip()
        except Exception:
            pass
        if not name:
            try:
                with open(NAME_FILE, encoding="utf-8") as fh:
                    name = fh.readline().strip()
            except OSError:
                pass
        if not name:
            name = _default_computer_name()
        if not name:
            name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()
        name = re.sub(r"\s+", " ", str(name)).strip()[:48] or "我的电脑"
        if data.get("name") != name or "instanceId" not in data:
            data["name"] = name
            try:
                _write_private_json(IDENTITY_FILE, data)
            except OSError as exc:
                print("[identity] persist failed: %s: %s" % (type(exc).__name__, str(exc)[:120]), file=sys.stderr, flush=True)
        return {"instanceId": data["instanceId"], "name": name}


def _read_devices():
    value = _read_json(DEVICES_FILE, {"version": 1, "devices": []})
    if not isinstance(value, dict) or not isinstance(value.get("devices"), list):
        return {"version": 1, "devices": []}
    return value


def _public_device(record):
    return {"id": record.get("id") or "", "name": record.get("name") or "我的手机", "pairedAt": int(record.get("pairedAt") or 0), "lastSeenAt": int(record.get("lastSeenAt") or record.get("pairedAt") or 0)}


def _token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def device_for_token(token):
    """按 Bearer token 查找设备；磁盘只存摘要，旧版内嵌共享 token 不再被接受。"""
    token = (token or "").strip()
    if not token or len(token) > 200:
        return None
    digest = _token_digest(token)
    with _device_lock:
        for record in _read_devices()["devices"]:
            stored = str(record.get("tokenHash") or "")
            if stored and hmac.compare_digest(stored, digest):
                return record
    return None


def _save_devices(data):
    _write_private_json(DEVICES_FILE, data)


def revoke_device(device_id):
    with _device_lock:
        data = _read_devices()
        before = len(data["devices"])
        data["devices"] = [d for d in data["devices"] if d.get("id") != device_id]
        if len(data["devices"]) == before:
            return False
        _save_devices(data)
        return True


def pair_device(code, device_name):
    """一次性配对码换取独立设备 token；错 5 次、过期或成功后码立即作废。"""
    code = str(code or "").strip()
    name = re.sub(r"\s+", " ", str(device_name or "")).strip()[:48] or "我的手机"
    if not re.fullmatch(r"\d{6}", code):
        raise PairError("请输入电脑端生成的 6 位数字配对码", 400)
    digest = hashlib.sha256((PAIR_PREFIX + code).encode("utf-8")).hexdigest()
    with _pair_lock:
        try:
            state = _read_json(PAIRING_FILE, None)
        except (OSError, ValueError):
            state = None
        if not isinstance(state, dict):
            raise PairError("当前没有有效的配对码，请在电脑端生成后再试", 403)
        now = time.time()
        try:
            expires_at = float(state.get("expiresAt") or 0)
            attempts = int(state.get("attempts") or 0)
            max_attempts = int(state.get("maxAttempts") or 5)
        except (TypeError, ValueError):
            raise PairError("配对状态无效，请在电脑端重新生成配对码", 403)
        if now >= expires_at:
            try:
                os.remove(PAIRING_FILE)
            except OSError:
                pass
            raise PairError("配对码已过期，请在电脑端重新生成", 403)
        if attempts >= max_attempts:
            raise PairError("配对码尝试次数过多，已锁定；请在电脑端重新生成", 429)
        if not hmac.compare_digest(str(state.get("codeHash") or ""), digest):
            state["attempts"] = attempts + 1
            state["lastAttemptAt"] = int(now * 1000)
            try:
                _write_private_json(PAIRING_FILE, state)
            except OSError:
                pass
            raise PairError("配对码不正确，或配对码已失效", 403)
        with _device_lock:
            devices = _read_devices()
            if len(devices["devices"]) >= 16:
                raise PairError("已配对设备数达到上限，请先在电脑端清理旧设备", 403)
            device_id = uuid.uuid4().hex[:12]
            token = secrets.token_urlsafe(32)
            now_ms = int(now * 1000)
            record = {"id": device_id, "name": name, "tokenHash": _token_digest(token), "pairedAt": now_ms, "lastSeenAt": now_ms}
            devices["devices"].append(record)
            _save_devices(devices)
        try:
            os.remove(PAIRING_FILE)
        except OSError:
            pass
        identity = instance_identity()
        return {"ok": True, "token": token, "device": _public_device(record), "serverVersion": APP_VERSION, "host": identity["name"], "instanceId": identity["instanceId"], "computerName": identity["name"]}


CANCELLED = set()


def _status_for(ev):
    typ = ev.get("type") or ""
    data = ev.get("data") or {}
    if typ == "step/start":
        return "正在思考…"
    if typ in ("tool/call", "tool/start"):
        name = data.get("name") or data.get("tool") or data.get("toolName") or ""
        return ("正在调用 " + str(name)) if name else "正在调用工具…"
    if typ in ("tool/result", "tool/end"):
        return "工具已返回，继续推理…"
    if typ == "assistant/attempt":
        return "模型已开始生成…"
    if typ in ("turn/start",):
        return "已接收，正在处理…"
    return None


class Handler(http.server.BaseHTTPRequestHandler):
    """HTTP/1.0 短连接；流式请求直接逐行 flush。"""

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            method = getattr(self, "do_" + self.command, None)
            if method is None:
                self._json(404, {"ok": False, "error": "not found"})
                return
            method()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _cors(self):
        self.wfile.write(b"Access-Control-Allow-Origin: *\r\nAccess-Control-Allow-Headers: Content-Type, Authorization\r\nAccess-Control-Allow-Methods: GET, POST, OPTIONS\r\n")

    def _json(self, status, obj):
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 413: "Payload Too Large", 429: "Too Many Requests", 500: "Internal Server Error"}.get(status, "OK")
        self.wfile.write(("HTTP/1.0 %d %s\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: %d\r\nCache-Control: no-store\r\n" % (status, reason, len(raw))).encode())
        self._cors()
        self.wfile.write(b"\r\n")
        self.wfile.write(raw)
        self.wfile.flush()

    def _bytes(self, status, raw, content_type, download_name=None):
        reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found"}.get(status, "OK")
        extra = ""
        if download_name:
            clean = os.path.basename(str(download_name).replace("\\", "/")).replace('"', "")
            ascii_name = clean.encode("ascii", "ignore").decode() or "attachment"
            extra = 'Content-Disposition: attachment; filename="%s"; filename*=UTF-8\'\'%s\r\n' % (ascii_name, urllib.parse.quote(clean, safe=""))
        self.wfile.write(("HTTP/1.0 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\nCache-Control: private, max-age=86400\r\nX-Content-Type-Options: nosniff\r\n%s" % (status, reason, content_type, len(raw), extra)).encode())
        self._cors()
        self.wfile.write(b"\r\n")
        self.wfile.write(raw)
        self.wfile.flush()

    def _authorized(self, query):
        header = self.headers.get("Authorization") or ""
        supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not supplied:
            supplied = (query.get("token") or [""])[0]
        return device_for_token(supplied)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 32 * 1024 * 1024:
            raise RpcError("请求过大")
        return json.loads(self.rfile.read(length).decode() or "{}")

    def do_OPTIONS(self):
        self.wfile.write(b"HTTP/1.0 204 No Content\r\n")
        self._cors()
        self.wfile.write(b"\r\n")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path == "/health":
            identity = instance_identity()
            self._json(200, {"ok": True, "service": "zhangshanglaicai-remote", "version": APP_VERSION, "instanceId": identity["instanceId"], "computerName": identity["name"], "auth": "device-pairing"})
            return
        self._device = self._authorized(query)
        if not self._device:
            self._json(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            if path in ("/api/v1/bootstrap", "/api/bootstrap"):
                self._json(200, bootstrap(device=self._device))
            elif path in ("/api/v1/device", "/api/device"):
                identity = instance_identity()
                self._json(200, {"ok": True, "device": _public_device(self._device), "serverVersion": APP_VERSION, "instanceId": identity["instanceId"], "computerName": identity["name"]})
            elif re.fullmatch(r"/api/v1/sessions/[^/]+/messages", path):
                sid = urllib.parse.unquote(path.split("/")[4])
                self._json(200, history(sid))
            elif re.fullmatch(r"/api/v1/wangcai/files/wc_[0-9a-f]{24}", path):
                found = _delivery_record(path.rsplit("/", 1)[1])
                if not found:
                    self._json(404, {"ok": False, "error": "file not found or expired"})
                    return
                meta, file_path = found
                with open(file_path, "rb") as fh:
                    raw = fh.read(128 * 1024 * 1024 + 1)
                if len(raw) > 128 * 1024 * 1024:
                    self._json(413, {"ok": False, "error": "file too large"})
                    return
                mime = str(meta.get("mediaType") or "application/octet-stream")
                self._bytes(200, raw, mime, download_name=str(meta.get("name") or "文件"))
            elif re.fullmatch(r"/api/v1/attachments/[^/]+", path):
                aid = urllib.parse.unquote(path.rsplit("/", 1)[1])
                file_path = attachment_path(aid)
                if file_path and os.path.isfile(file_path):
                    with open(file_path, "rb") as fh:
                        raw = fh.read(IMAGE_LIMIT + 1)
                    mime = image_mime(raw) if len(raw) <= IMAGE_LIMIT else None
                    if mime:
                        self._bytes(200, raw, mime)
                        return
                file_path = file_attachment_path(aid)
                if not file_path or not os.path.isfile(file_path):
                    self._json(404, {"ok": False, "error": "attachment not found"})
                    return
                with open(file_path, "rb") as fh:
                    raw = fh.read(128 * 1024 * 1024 + 1)
                if len(raw) > 128 * 1024 * 1024:
                    self._json(413, {"ok": False, "error": "attachment too large"})
                    return
                shown = os.path.basename((query.get("name") or ["附件"])[0])[:180] or "附件"
                self._bytes(200, raw, "application/octet-stream", download_name=shown)
            elif path == "/api/v1/export":
                include = (query.get("descendants") or ["1"])[0] not in ("0", "false", "no")
                raw, name = export_session((query.get("sessionId") or [""])[0], include_descendants=include)
                self._bytes(200, raw, "application/zip", download_name=name)
            elif path == "/api/v1/search":
                q = ((query.get("q") or [""])[0]).strip().lower()
                rows, _, _, _ = list_sessions()
                hits = [r for r in rows if not r.get("blank") and (not q or q in r["title"].lower() or q in r["cwd"].lower() or q in r["workspaceTitle"].lower())]
                self._json(200, {"ok": True, "sessions": hits[:60]})
            elif path == "/api/v1/wangcai/ledger/state":
                self._json(200, ledger.state((query.get("month") or [None])[0]))
            elif path in ("/sessions", "/api/sessions"):
                rows, _, _, _ = list_sessions()
                self._json(200, {"ok": True, "sessions": rows})
            else:
                self._json(404, {"ok": False, "error": "not found"})
        except LedgerError as exc:
            self._json(exc.status, {"ok": False, "error": str(exc)})
        except RpcError as exc:
            self._json(502, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._json(500, {"ok": False, "error": type(exc).__name__})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path in ("/api/v1/pair", "/api/pair"):
            try:
                body = self._body()
                result = pair_device(body.get("code"), body.get("deviceName"))
                self._json(200, result)
            except PairError as exc:
                self._json(exc.status, {"ok": False, "error": str(exc)})
            except (ValueError, RpcError):
                self._json(400, {"ok": False, "error": "配对请求格式无效"})
            except Exception:
                self._json(500, {"ok": False, "error": "配对服务暂时不可用，请稍后重试"})
            return
        self._device = self._authorized(query)
        if not self._device:
            self._json(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            if path == "/api/v1/files/upload":
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > MAX_FILE_SIZE:
                    self._json(413, {"ok": False, "error": "单个文件不能超过 20MB"})
                    return
                raw = self.rfile.read(length) if length else b""
                value = upload_file((query.get("sessionId") or [""])[0], (query.get("name") or [""])[0], (query.get("mediaType") or [""])[0], raw)
                self._json(200, {"ok": True, "receiptId": value.get("receiptId"), "file": value.get("file") or {}})
                return
            body = self._body()
            if path in ("/api/v1/unpair", "/api/unpair"):
                if not revoke_device(self._device.get("id")):
                    self._json(404, {"ok": False, "error": "设备不存在或已解除"})
                else:
                    self._json(200, {"ok": True, "unpaired": True})
                return
            if path == "/api/v1/chat":
                self._chat(body)
                return
            if path.startswith("/api/v1/wangcai/ledger/"):
                action = path.rsplit("/", 1)[1]
                if action == "transaction":
                    if body.get("action") == "delete" or (body.get("id") and "amount" not in body and body.get("delete") is True):
                        self._json(200, ledger.delete_transaction(body.get("id")))
                    else:
                        self._json(200, ledger.save_transaction(body))
                elif action == "delete":
                    self._json(200, ledger.delete_transaction(body.get("id")))
                elif action == "category":
                    if body.get("action") == "delete":
                        self._json(200, ledger.delete_category(body.get("id")))
                    else:
                        self._json(200, ledger.save_category(body))
                elif action == "account":
                    self._json(200, ledger.save_account(body))
                elif action == "tag":
                    if body.get("action") == "delete":
                        self._json(200, ledger.delete_tag(body.get("id")))
                    else:
                        self._json(200, ledger.save_tag(body))
                elif action in ("balance", "balance-item"):
                    if body.get("action") == "delete":
                        self._json(200, ledger.delete_balance_item(body.get("id")))
                    else:
                        self._json(200, ledger.save_balance_item(body))
                elif action in ("recurring", "recurring-expense"):
                    if body.get("action") == "delete":
                        self._json(200, ledger.delete_recurring_expense(body.get("id")))
                    else:
                        self._json(200, ledger.save_recurring_expense(body))
                elif action == "todo":
                    if body.get("action") == "delete":
                        self._json(200, ledger.delete_todo(body.get("id")))
                    else:
                        self._json(200, ledger.save_todo(body))
                else:
                    self._json(404, {"ok": False, "error": "not found"})
                return
            sid = body.get("sessionId") or ""
            if path in ("/api/v1/commands/execute", "/api/v1/commands"):
                self._json(200, execute_command(sid, body.get("line")))
            elif path == "/api/v1/export":
                raw, name = export_session(sid, include_descendants=body.get("includeDescendants", True) is not False)
                self._bytes(200, raw, "application/zip", download_name=name)
            elif path in ("/api/v1/session/stop", "/api/session/stop"):
                self._json(200, stop_session(sid))
            elif path in ("/api/v1/session/rename", "/api/session/rename"):
                self._json(200, rename_session(sid, body.get("title")))
            elif path in ("/api/v1/session/archive", "/api/v1/session/unarchive", "/api/v1/session/pin", "/api/v1/session/unpin"):
                kind = {"archive": "archiveSession", "unarchive": "unarchiveSession", "pin": "pinSession", "unpin": "unpinSession"}[path.rsplit("/", 1)[1]]
                result = mutate_workspace(kind, sid)
                result.update(bootstrap(device=self._device))
                self._json(200, result)
            elif path in ("/api/v1/session/selectModel", "/api/session/selectModel"):
                self._json(200, select_model(sid, body.get("provider"), body.get("model"), body.get("reasoningEffort")))
            elif path in ("/api/v1/session/create", "/api/session/create"):
                self._json(200, create_session(body.get("workspaceId"), body.get("cwd")))
            elif path in ("/api/v1/refresh",):
                self._json(200, bootstrap(device=self._device))
            else:
                self._json(404, {"ok": False, "error": "not found"})
        except LedgerError as exc:
            self._json(exc.status, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            self._json(400, {"ok": False, "error": str(exc)})
        except RpcError as exc:
            self._json(502, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._json(500, {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:120]})

    def _chat(self, body):
        sid = (body.get("sessionId") or "").strip()
        text = (body.get("message") or "").strip()
        try:
            content = _prompt_parts(text, body.get("images"), body.get("files"))
        except ValueError as exc:
            self._json(400, {"ok": False, "error": str(exc)})
            return
        if not sid or not content:
            self._json(400, {"ok": False, "error": "缺少会话、消息或图片"})
            return
        self.wfile.write(b"HTTP/1.0 200 OK\r\nContent-Type: application/x-ndjson; charset=utf-8\r\nCache-Control: no-cache, no-transform\r\nX-Accel-Buffering: no\r\n")
        self._cors()
        self.wfile.write(b"\r\n")

        def emit(kind, **fields):
            obj = {"type": kind}
            obj.update(fields)
            try:
                self.wfile.write((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                return False

        disconnected = {"v": False}
        try:
            state = rpc("session/state", {"sessionId": sid}) or {}
            cursor = int(state.get("cursor") or 0)
            request_id = str(uuid.uuid4())
            seen_deliveries = {item["id"] for item in list_deliveries(sid)}
            emit("start", sessionId=sid, requestId=request_id, cursor=cursor)
            rpc("session/prompt", {"requestId": request_id, "sessionId": sid, "mode": "queue", "content": content}, timeout=25)
            emit("accepted")
            deadline = time.time() + 600
            last_status = ""
            got_text = False
            got_attachment = False
            idle_count = 0

            def flush_deliveries():
                nonlocal got_attachment
                sent = False
                for item in list_deliveries(sid):
                    if item["id"] in seen_deliveries:
                        continue
                    seen_deliveries.add(item["id"])
                    got_attachment = True
                    if not emit("files", files=[item], seq="delivery:" + item["id"], time=item["createdAt"]):
                        disconnected["v"] = True
                    sent = True
                return sent

            while time.time() < deadline:
                value = rpc("session/wait", {"sessionId": sid, "afterSeq": cursor, "timeoutMs": 1200, "maxMessages": 64}, timeout=8) or {}
                records = ((value.get("output") or {}).get("records")) or []
                if records:
                    idle_count = 0
                for rec in records:
                    ev = rec.get("event") if isinstance(rec, dict) else None
                    if not isinstance(ev, dict):
                        continue
                    seq = ev.get("seq")
                    if isinstance(seq, int):
                        cursor = max(cursor, seq)
                    typ = ev.get("type") or ""
                    data = ev.get("data") or {}
                    status = _status_for(ev)
                    if status and status != last_status:
                        last_status = status
                        if not emit("status", text=status, seq=seq):
                            disconnected["v"] = True
                            return
                    if typ == "assistant/message":
                        msg = data.get("message") or {}
                        content = msg.get("content") or []
                        visible = _text_of(content)
                        if visible.strip():
                            got_text = True
                            emit("assistant", text=visible, seq=seq, model=(msg.get("source") or {}).get("model") or "")
                    elif typ == "turn/end":
                        reason = data.get("reason") or {}
                        kind = reason.get("kind") or "completed"
                        flush_deliveries()
                        emit("done", reason=kind, text=(reason.get("message") or "")[:500], seq=seq)
                        return
                flush_deliveries()
                state = value.get("state") or {}
                cur = state.get("cursor")
                if isinstance(cur, int):
                    cursor = max(cursor, cur)
                if sid in CANCELLED:
                    CANCELLED.discard(sid)
                    emit("done", reason="cancelled", seq=cursor)
                    return
                # state.active 只表示会话已装载，不代表正在生成；generation 看 running。
                if value.get("reason") == "idle" and not state.get("running"):
                    if got_text or got_attachment:
                        flush_deliveries()
                        emit("done", reason="completed", seq=cursor)
                        return
                    idle_count += 1
                    if idle_count >= 5:
                        emit("done", reason="completed", seq=cursor)
                        return
                    time.sleep(0.12)
                if value.get("reason") == "input-required":
                    emit("input-required", text="DSH 正在等待你的确认或回答，请到电脑端处理。", seq=cursor)
                    return
            emit("error", text="等待回复超时（600 秒）")
        except (BrokenPipeError, ConnectionResetError):
            disconnected["v"] = True
        except RpcError as exc:
            emit("error", text=str(exc))
        except Exception as exc:
            emit("error", text="桥接异常：" + type(exc).__name__)
        finally:
            try:
                self.wfile.flush()
            except Exception:
                pass


class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    except Exception:
        pass
    sock.bind(("::", PORT))
    sock.listen(64)
    server = Server(("::", PORT), Handler, bind_and_activate=False)
    server.socket = sock
    print("%s remote bridge v%s listening :::%d" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), APP_VERSION, PORT), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
