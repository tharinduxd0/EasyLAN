"""Peer discovery and authenticated file-transfer connections."""
import hashlib
import hmac
import json
import os
import secrets
import socket
import threading
import time
from pathlib import Path

from .core import (
    APP, CHUNK, PROTO, TCP_PORT, UDP_PORT, AuthError, Cancelled, FatalError, TransferPaused,
    bcast_for, entry_info, local_ips, log, mac, recv_msg, resolve, roots_map,
    safe_part, safe_rel, send_msg, sha256_file, unique_path,
)

# --------------------------------------------------------------------------- server
class Server:
    def __init__(self, cfg, on_event=None, port=TCP_PORT):
        self.cfg, self.on_event, self.port = cfg, on_event or (lambda *a: None), port
        self.fails = {}
        self.sock = None

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", self.port))
        self.sock.listen(32)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, addr = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c, addr), daemon=True).start()

    def _locked(self, ip):
        n, until = self.fails.get(ip, (0, 0))
        return n >= 5 and time.time() < until

    def _handle(self, conn, addr):
        ip = addr[0]
        try:
            conn.settimeout(60)
            if self._locked(ip):
                send_msg(conn, {"error": "Too many wrong codes. Wait a minute."})
                return
            nonce = secrets.token_hex(16)
            send_msg(conn, {"app": APP, "v": PROTO, "nonce": nonce, "id": self.cfg.id, "name": self.cfg.name})
            r = recv_msg(conn)
            cn = str(r.get("cnonce", ""))
            if not hmac.compare_digest(str(r.get("mac", "")), mac(self.cfg.code, nonce, cn, "C")):
                n, _ = self.fails.get(ip, (0, 0))
                self.fails[ip] = (n + 1, time.time() + 60)
                send_msg(conn, {"ok": False, "error": "Wrong pairing code"})
                return
            self.fails.pop(ip, None)
            send_msg(conn, {"ok": True, "smac": mac(self.cfg.code, cn, nonce, "S")})
            req = recv_msg(conn)
            op = req.get("op")
            if op == "list":
                self._list(conn, req)
            elif op == "tree":
                self._tree(conn, req)
            elif op == "get":
                self._get(conn, req)
            elif op == "put":
                self._put(conn, req, r.get("name", "Unknown"))
            else:
                send_msg(conn, {"ok": False, "error": "Unknown request"})
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _list(self, conn, req):
        try:
            p = resolve(self.cfg, req.get("path", ""))
            if p is None:
                ents = [{"name": a, "dir": True, "size": 0, "mtime": 0} for a in roots_map(self.cfg)]
            else:
                with os.scandir(p) as it:
                    ents = [e for e in (entry_info(d) for d in it) if e]
            send_msg(conn, {"ok": True, "entries": ents})
        except (PermissionError, OSError) as e:
            send_msg(conn, {"ok": False, "error": str(e) or "Cannot open folder"})

    def _tree(self, conn, req):
        try:
            p = resolve(self.cfg, req.get("path", ""))
            if p is None or not os.path.isdir(p):
                raise PermissionError("Not a folder")
            files = []
            for root, _, fs in os.walk(p):
                for f in fs:
                    fp = os.path.join(root, f)
                    try:
                        files.append({"rel": os.path.relpath(fp, p).replace("\\", "/"), "size": os.path.getsize(fp)})
                    except OSError:
                        pass
                    if len(files) > 200000:
                        raise OSError("Too many files")
            send_msg(conn, {"ok": True, "files": files})
        except (PermissionError, OSError) as e:
            send_msg(conn, {"ok": False, "error": str(e)})

    def _get(self, conn, req):
        try:
            p = resolve(self.cfg, req.get("path", ""))
            if not p or not os.path.isfile(p):
                raise OSError("File not found")
            size = os.path.getsize(p)
            off = int(req.get("offset", 0))
            if off < 0 or off > size:
                off = 0
            f = open(p, "rb")
        except (PermissionError, OSError) as e:
            send_msg(conn, {"ok": False, "error": str(e)})
            return
        with f:
            send_msg(conn, {"ok": True, "size": size, "offset": off})
            h = hashlib.sha256()
            rem = off
            while rem:
                b = f.read(min(CHUNK, rem))
                if not b:
                    break
                h.update(b)
                rem -= len(b)
            left = size - off
            while left > 0:
                b = f.read(min(CHUNK, left))
                if not b:
                    raise ConnectionError("file changed")
                h.update(b)
                conn.sendall(b)
                left -= len(b)
            send_msg(conn, {"sha256": h.hexdigest()})

    def _put(self, conn, req, peername):
        rel = safe_rel(str(req.get("rel", "")))
        size = int(req.get("size", 0))
        if not rel:
            send_msg(conn, {"ok": False, "error": "Bad file name"})
            return
        dest = Path(self.cfg.recv_dir) / (safe_part(peername) or "Unknown") / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            send_msg(conn, {"ok": False, "error": f"Cannot write: {e}"})
            return
        part = Path(str(dest) + ".part")
        off = part.stat().st_size if part.exists() else 0
        if off > size:
            off = 0
        send_msg(conn, {"ok": True, "offset": off})
        with open(part, "ab" if off else "wb") as f:
            rem = size - off
            while rem > 0:
                b = conn.recv(min(CHUNK, rem))
                if not b:
                    raise ConnectionError("closed")
                f.write(b)
                rem -= len(b)
        meta = recv_msg(conn)
        if sha256_file(part) != meta.get("sha256"):
            part.unlink(missing_ok=True)
            send_msg(conn, {"ok": False, "error": "Integrity check failed"})
            return
        final = unique_path(dest)
        os.replace(part, final)
        send_msg(conn, {"ok": True})
        self.on_event("received", peername, str(final))


# --------------------------------------------------------------------------- discovery
class Discovery:
    def __init__(self, cfg, port=TCP_PORT):
        self.cfg, self.port = cfg, port
        self.peers = {}
        self.lock = threading.Lock()

    def start(self):
        threading.Thread(target=self._listen, daemon=True).start()
        threading.Thread(target=self._announce, daemon=True).start()

    def online(self):
        now = time.time()
        with self.lock:
            return {k: dict(v) for k, v in self.peers.items() if now - v["seen"] < 8 or v.get("manual")}

    def add_manual(self, pid, name, ip, port):
        with self.lock:
            self.peers[pid] = {"id": pid, "name": name, "ip": ip, "port": port, "seen": time.time(),
                               "manual": True, "first": time.time(), "sees_me": True}

    def _announce(self):
        while True:
            pkt = json.dumps({"app": APP, "v": PROTO, "id": self.cfg.id, "name": self.cfg.name, "port": self.port,
                              "sees": list(self.online())}).encode()
            for ip in local_ips():
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))
                    for b in {"255.255.255.255", bcast_for(ip)}:
                        try:
                            s.sendto(pkt, (b, UDP_PORT))
                        except OSError:
                            pass
                except OSError:
                    pass
                finally:
                    s.close()
            time.sleep(2)

    def _listen(self):
        while True:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("", UDP_PORT))
                while True:
                    data, addr = s.recvfrom(4096)
                    try:
                        d = json.loads(data)
                    except ValueError:
                        continue
                    if d.get("app") != APP or d.get("id") == self.cfg.id:
                        continue
                    with self.lock:
                        old = self.peers.get(d["id"], {})
                        self.peers[d["id"]] = {"id": d["id"], "name": str(d.get("name", "?")), "ip": addr[0],
                                               "port": int(d.get("port", TCP_PORT)), "seen": time.time(),
                                               "first": old.get("first", time.time()),
                                               "sees_me": self.cfg.id in d.get("sees", [])}
            except OSError as e:
                log(f"discovery listen error: {e}")
                time.sleep(3)


# --------------------------------------------------------------------------- client
class Client:
    def __init__(self, cfg, ip, port, code):
        self.cfg, self.ip, self.port, self.code = cfg, ip, port, code
        self.hello = None

    def connect(self):
        s = socket.create_connection((self.ip, self.port), timeout=6)
        try:
            s.settimeout(8)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            hello = recv_msg(s)
            if "nonce" not in hello:
                raise AuthError(hello.get("error", "Connection refused"))
            self.hello = hello
            cn = secrets.token_hex(16)
            send_msg(s, {"cnonce": cn, "mac": mac(self.code, hello["nonce"], cn, "C"),
                         "name": self.cfg.name, "id": self.cfg.id})
            r = recv_msg(s)
            if not r.get("ok"):
                raise AuthError(r.get("error", "Wrong pairing code"))
            if not hmac.compare_digest(r.get("smac", ""), mac(self.code, cn, hello["nonce"], "S")):
                raise AuthError("The other computer failed verification")
            s.settimeout(60)
            return s
        except BaseException:
            s.close()
            raise

    def rpc(self, **req):
        s = self.connect()
        try:
            send_msg(s, req)
            r = recv_msg(s)
        finally:
            s.close()
        if not r.get("ok"):
            raise FatalError(r.get("error", "Request failed"))
        return r

    def upload_file(self, local, rel, progress, cancel, job=None):
        size = os.path.getsize(local)
        s = self.connect()
        try:
            send_msg(s, {"op": "put", "rel": rel, "size": size})
            r = recv_msg(s)
            if not r.get("ok"):
                raise FatalError(r.get("error", "Rejected"))
            off = r["offset"]
            h = hashlib.sha256()
            with open(local, "rb") as f:
                rem = off
                while rem:
                    if job:
                        job.checkpoint()
                    elif cancel.is_set():
                        raise Cancelled()
                    b = f.read(min(CHUNK, rem))
                    if not b:
                        raise OSError("file changed")
                    h.update(b)
                    rem -= len(b)
                sent = off
                progress(sent)
                while sent < size:
                    if job:
                        job.checkpoint()
                    elif cancel.is_set():
                        raise Cancelled()
                    b = f.read(min(CHUNK, size - sent))
                    if not b:
                        raise OSError("file changed")
                    h.update(b)
                    s.sendall(b)
                    sent += len(b)
                    progress(sent)
            send_msg(s, {"sha256": h.hexdigest()})
            r = recv_msg(s)
            if not r.get("ok"):
                raise OSError(r.get("error", "Transfer failed"))
        except (TransferPaused, Cancelled):
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            try:
                s.settimeout(65)
                while s.recv(CHUNK):
                    pass
            except OSError as e:
                raise FatalError("Could not confirm the remote partial file was closed safely") from e
            raise
        finally:
            s.close()

    def download_file(self, vpath, dest, progress, cancel, job=None):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = Path(str(dest) + ".part")
        off = part.stat().st_size if part.exists() else 0
        s = self.connect()
        try:
            send_msg(s, {"op": "get", "path": vpath, "offset": off})
            r = recv_msg(s)
            if not r.get("ok"):
                raise FatalError(r.get("error", "Rejected"))
            size, off = r["size"], r["offset"]
            if off == 0 and part.exists():
                part.unlink()
            got = off
            progress(got)
            with open(part, "ab" if off else "wb") as f:
                while got < size:
                    if job:
                        job.checkpoint()
                    elif cancel.is_set():
                        raise Cancelled()
                    b = s.recv(min(CHUNK, size - got))
                    if not b:
                        raise ConnectionError("closed")
                    f.write(b)
                    got += len(b)
                    progress(got)
            meta = recv_msg(s)
        finally:
            s.close()
        if sha256_file(part) != meta.get("sha256"):
            part.unlink(missing_ok=True)
            raise OSError("Integrity check failed - retrying")
        os.replace(part, dest)


