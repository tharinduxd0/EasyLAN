"""Shared configuration, protocol primitives, and filesystem helpers."""
import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
import threading
import time
from pathlib import Path

APP = "EasyLAN"
UDP_PORT = 45454
TCP_PORT = 45455
PROTO = 1
CHUNK = 1 << 20
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0


# --------------------------------------------------------------------------- config
def default_data_dir():
    if os.environ.get("EASYLAN_HOME"):
        return Path(os.environ["EASYLAN_HOME"])
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / APP


def log(msg):
    """Append to easylan.log (helps find problems)."""
    try:
        d = default_data_dir()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "easylan.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


def explain(e, name="the other computer"):
    if isinstance(e, ConnectionRefusedError):
        return f"{name} refused the connection. Is EasyLAN running there?"
    if isinstance(e, (socket.timeout, TimeoutError)):
        return (f"{name} did not answer (timed out).\nIts firewall or antivirus is probably blocking EasyLAN.\n"
                "Allow EasyLAN there (UDP 45454, TCP 45455) or switch that antivirus firewall off while transferring.")
    return str(e) or e.__class__.__name__


class Config:
    def __init__(self, data_dir=None):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.file = self.data_dir / "config.json"
        self.lock = threading.RLock()
        d = {}
        try:
            d = json.loads(self.file.read_text("utf-8"))
        except Exception:
            pass
        self.id = d.get("id") or secrets.token_hex(8)
        self.name = d.get("name") or socket.gethostname()
        self.code = d.get("code") or "".join(secrets.choice("0123456789") for _ in range(6))
        self.shared = d.get("shared") or [str(Path.home() / "EasyLAN Shared")]
        self.full_access = bool(d.get("full_access", False))
        self.windows_sharing = bool(d.get("windows_sharing", True))
        self.recv_dir = d.get("recv_dir") or str(Path.home() / "Downloads" / "EasyLAN")
        self.peers = d.get("peers", {})      # id -> {"name","code"}
        self.changes = d.get("changes", [])  # network changes we made (for restore)
        for p in self.shared:
            Path(p).mkdir(parents=True, exist_ok=True)
        self.save()

    def save(self):
        with self.lock:
            data = {k: getattr(self, k) for k in
                    ("id", "name", "code", "shared", "full_access", "windows_sharing",
                     "recv_dir", "peers", "changes")}
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), "utf-8")
            os.replace(tmp, self.file)


# --------------------------------------------------------------------------- helpers
def fmt_size(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def fmt_code(c):
    return f"{c[:3]} {c[3:]}"


def local_ips():
    ips = set()
    try:
        for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(ai[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def bcast_for(ip):
    a = ip.split(".")
    return "169.254.255.255" if ip.startswith("169.254.") else ".".join(a[:3] + ["255"])


def make_link_ip():
    d = hashlib.md5(socket.gethostname().encode()).digest()
    return f"169.254.{1 + d[0] % 254}.{1 + d[1] % 254}"


def mac(code, *parts):
    return hmac.new(code.encode(), "|".join(parts).encode(), hashlib.sha256).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def safe_part(s):
    s = "".join("_" if c in '<>:"|?*\\' or ord(c) < 32 else c for c in s).strip(" .")
    return s


def safe_rel(rel):
    parts = [safe_part(p) for p in rel.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    return "/".join(p for p in parts if p)


def unique_path(p):
    p = Path(p)
    if not p.exists():
        return p
    i = 1
    while True:
        q = p.with_name(f"{p.stem} ({i}){p.suffix}")
        if not q.exists():
            return q
        i += 1


def list_drives():
    if not IS_WIN:
        return ["/"]
    return [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]


# --------------------------------------------------------------------------- wire protocol
def send_msg(s, obj):
    b = json.dumps(obj).encode()
    s.sendall(struct.pack(">I", len(b)) + b)


def recv_exact(s, n):
    buf = bytearray()
    while len(buf) < n:
        c = s.recv(min(n - len(buf), CHUNK))
        if not c:
            raise ConnectionError("connection closed")
        buf += c
    return bytes(buf)


def recv_msg(s):
    n = struct.unpack(">I", recv_exact(s, 4))[0]
    if n > (32 << 20):
        raise ConnectionError("message too large")
    return json.loads(recv_exact(s, n))


class AuthError(Exception):
    pass


class FatalError(Exception):
    pass


class Cancelled(Exception):
    pass


class TransferPaused(Exception):
    pass


# --------------------------------------------------------------------------- sharing / path mapping
def roots_map(cfg):
    m = {}
    for p in cfg.shared:
        if os.path.isdir(p):
            alias = Path(p).name or p
            base, n = alias, 2
            while alias in m:
                alias = f"{base} ({n})"
                n += 1
            m[alias] = p
    if cfg.full_access:
        for d in list_drives():
            m[d.rstrip("\\/") or "root"] = d
        for k in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"):
            kp = Path.home() / k
            if k not in m and kp.is_dir():
                m[k] = str(kp)
    return m


def resolve(cfg, vpath):
    """Virtual path 'alias/sub/dir' -> real path, or None for root. Raises PermissionError."""
    parts = [x for x in vpath.replace("\\", "/").split("/") if x]
    if not parts:
        return None
    if ".." in parts:
        raise PermissionError("Invalid path")
    m = roots_map(cfg)
    if parts[0] not in m:
        raise PermissionError("Not shared")
    base = os.path.realpath(m[parts[0]])
    target = os.path.realpath(os.path.join(base, *parts[1:]))
    try:
        if os.path.commonpath([base, target]) != base:
            raise PermissionError("Outside shared folder")
    except ValueError:
        raise PermissionError("Outside shared folder")
    return target


def entry_info(de):
    try:
        st = de.stat()
        return {"name": de.name, "dir": de.is_dir(), "size": 0 if de.is_dir() else st.st_size, "mtime": st.st_mtime}
    except OSError:
        return None


