"""Tkinter user interface for EasyLAN."""
import ctypes
import json
import os
import queue
import threading
import time
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:  # core remains importable on Python builds without Tcl/Tk
    tk = None

from .core import (
    APP, IS_WIN, TCP_PORT, AuthError, Cancelled, Config, default_data_dir,
    entry_info, explain, fmt_code, fmt_size, list_drives, local_ips,
)
from .network import Client, Discovery, Server
from .transfers import Job, run_get, run_send
from .windows import diagnose, get_ethernet_adapters, run_elevated

# --------------------------------------------------------------------------- GUI
if tk:
    class Pane(ttk.Frame):
        def __init__(self, master, app, title, loader, remote):
            super().__init__(master)
            self.app, self.loader, self.remote, self.path = app, loader, remote, ""
            self.entries = {}
            ttk.Label(self, text=title, font=("Segoe UI", 11, "bold")).pack(anchor="w")
            bar = ttk.Frame(self)
            bar.pack(fill="x", pady=2)
            ttk.Button(bar, text="Top", width=5, command=lambda: self.go("")).pack(side="left")
            ttk.Button(bar, text="Up", width=5, command=self.up).pack(side="left", padx=2)
            ttk.Button(bar, text="Refresh", width=8, command=lambda: self.go(self.path)).pack(side="left")
            self.var = tk.StringVar()
            e = ttk.Entry(bar, textvariable=self.var)
            e.pack(side="left", fill="x", expand=True, padx=2)
            e.bind("<Return>", lambda _: self.go(self.var.get().strip()))
            self.tree = ttk.Treeview(self, columns=("size", "mod"), selectmode="extended", height=12)
            self.tree.heading("#0", text="Name")
            self.tree.heading("size", text="Size")
            self.tree.heading("mod", text="Modified")
            self.tree.column("#0", width=260)
            self.tree.column("size", width=80, anchor="e")
            self.tree.column("mod", width=120)
            sb = ttk.Scrollbar(self, command=self.tree.yview)
            self.tree.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            self.tree.pack(fill="both", expand=True)
            self.tree.bind("<Double-1>", self.open)

        def join(self, name):
            if self.remote:
                return f"{self.path}/{name}" if self.path else name
            return os.path.join(self.path, name) if self.path else name

        def parent(self):
            if self.remote:
                return "/".join(self.path.split("/")[:-1])
            d = os.path.dirname(self.path.rstrip("\\/"))
            return "" if (not d or d == self.path or not self.path) else d

        def up(self):
            self.go(self.parent())

        def go(self, path, quiet=False):
            self.path = path
            self.var.set(path)

            def ok(ents):
                if self.path == path:       # ignore stale answers
                    self.fill(ents)

            def bad(e):
                if not quiet and self.path == path:
                    self.fail(e)
            self.app.bg(lambda: self.loader(path), ok, bad)

        def fail(self, e):
            self.tree.delete(*self.tree.get_children())
            self.entries = {}
            self.app.status(f"{'Other PC' if self.remote else 'This PC'}: {explain(e)}")

        def fill(self, ents):
            sel = {self.entries[i]["name"] for i in self.tree.selection() if i in self.entries}
            self.tree.delete(*self.tree.get_children())
            ents = sorted(ents, key=lambda e: (not e["dir"], e["name"].lower()))
            self.entries = {}
            for i, e in enumerate(ents):
                mod = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["mtime"])) if e["mtime"] else ""
                self.entries[str(i)] = e
                self.tree.insert("", "end", iid=str(i), text=("\U0001F4C1 " if e["dir"] else "\U0001F4C4 ") + e["name"],
                                 values=("" if e["dir"] else fmt_size(e["size"]), mod))
                if e["name"] in sel:
                    self.tree.selection_add(str(i))

        def open(self, _):
            sel = self.tree.selection()
            if sel and self.entries[sel[0]]["dir"]:
                self.go(self.join(self.entries[sel[0]]["name"]))

        def selected(self):
            return [self.entries[i] for i in self.tree.selection() if i in self.entries]

    class App:
        def __init__(self):
            self.cfg = Config()
            self.ui_q = queue.Queue()
            self.events = queue.Queue()
            self.jobs = []
            self.job_rows = {}
            self.cur_peer = None
            self.net_text = "Checking Ethernet..."
            self.my_ips = []
            self.eth_up, self.eth_ready = False, True
            self.asked = False
            self.started = time.time()
            self.last_poll = 0
            self.server = Server(self.cfg, lambda *a: self.events.put(a))
            self.disc = Discovery(self.cfg)
            self.root = tk.Tk()
            self.root.title("EasyLAN - PC to PC file sharing")
            self.root.geometry("1150x740")
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
            self.build()
            try:
                self.server.start()
            except OSError as e:
                messagebox.showerror(APP, f"Cannot listen on port {TCP_PORT} (is EasyLAN already running?)\n{e}")
            self.disc.start()
            self.root.protocol("WM_DELETE_WINDOW", self.close)
            self.local.go(str(Path.home()))
            threading.Thread(target=self.net_loop, daemon=True).start()
            self.root.after(150, self.tick)

        # ---- infrastructure
        def bg(self, fn, ok=None, err=None):
            def run():
                try:
                    r = fn()
                except Exception as e:
                    log(f"background error: {e!r}")
                    if err:
                        self.ui_q.put(lambda: err(e))
                else:
                    if ok:
                        self.ui_q.put(lambda: ok(r))
            threading.Thread(target=run, daemon=True).start()

        def status(self, t):
            self.status_var.set(t)

        # ---- UI
        def build(self):
            r = self.root
            top = ttk.Frame(r, padding=8)
            top.pack(fill="x")
            ttk.Label(top, text="EasyLAN", font=("Segoe UI", 18, "bold")).pack(side="left")
            self.net_var = tk.StringVar()
            ttk.Label(top, textvariable=self.net_var).pack(side="left", padx=16)
            ttk.Button(top, text="Sharing...", command=self.sharing).pack(side="right", padx=2)
            ttk.Button(top, text="Diagnose", command=self.run_diag).pack(side="right", padx=2)
            ttk.Button(top, text="Connect by IP...", command=self.connect_ip).pack(side="right", padx=2)
            ttk.Button(top, text="Connect automatically", command=self.fix).pack(side="right", padx=2)

            code = ttk.Frame(r, padding=(8, 0))
            code.pack(fill="x")
            ttk.Label(code, text=f"This computer: {self.cfg.name}   |   Pairing code:").pack(side="left")
            ttk.Label(code, text=fmt_code(self.cfg.code), font=("Consolas", 14, "bold"), foreground="#0a5").pack(side="left", padx=6)
            self.ip_var = tk.StringVar()
            ttk.Label(code, textvariable=self.ip_var, foreground="#666").pack(side="left", padx=10)

            share = ttk.Frame(r, padding=(8, 2))
            share.pack(fill="x")
            self.full_var = tk.BooleanVar(value=self.cfg.full_access)
            ttk.Checkbutton(share, text="Let the other PC browse ALL my drives (C:, D: ...)",
                            variable=self.full_var, command=self.toggle_full).pack(side="left")
            ttk.Label(share, text="  (off = only the folders in Sharing...)", foreground="#666").pack(side="left")

            main = ttk.Frame(r, padding=8)
            main.pack(fill="both", expand=True)
            left = ttk.Frame(main)
            left.pack(side="left", fill="y", padx=(0, 8))
            ttk.Label(left, text="Computers found", font=("Segoe UI", 11, "bold")).pack(anchor="w")
            self.peer_list = tk.Listbox(left, width=30, height=8, exportselection=False)
            self.peer_list.pack(fill="y")
            self.peer_list.bind("<<ListboxSelect>>", lambda _: self.connect_selected())
            self.peer_list.bind("<Double-1>", lambda _: self.connect_selected(force=True))
            ttk.Button(left, text="Connect / re-enter code", command=lambda: self.connect_selected(force=True)).pack(fill="x", pady=4)
            self.peer_ids, self.peer_sig = [], None
            ttk.Label(left, text="Click a computer to connect.\nFirst time: type the code\nshown on THAT computer.",
                      foreground="#666").pack(anchor="w", pady=4)

            panes = ttk.Frame(main)
            panes.pack(side="left", fill="both", expand=True)
            self.local = Pane(panes, self, "This PC", self.local_loader, False)
            self.local.pack(side="left", fill="both", expand=True)
            mid = ttk.Frame(panes)
            mid.pack(side="left", padx=6)
            ttk.Button(mid, text="Send  >>", command=self.send).pack(pady=(60, 6))
            ttk.Button(mid, text="<<  Get", command=self.get).pack()
            self.remote = Pane(panes, self, "Other PC", self.remote_loader, True)
            self.remote.pack(side="left", fill="both", expand=True)

            tf = ttk.Frame(r, padding=8)
            tf.pack(fill="x")
            ttk.Label(tf, text="Transfers", font=("Segoe UI", 11, "bold")).pack(side="left")
            ttk.Button(tf, text="Cancel selected", command=self.cancel).pack(side="right")
            self.tx = ttk.Treeview(r, columns=("kind", "size", "prog", "speed", "status"), height=5)
            for c, t, w in (("#0", "Name", 260), ("kind", "Type", 60), ("size", "Size", 90),
                            ("prog", "Progress", 80), ("speed", "Speed", 100), ("status", "Status", 300)):
                self.tx.heading(c, text=t)
                self.tx.column(c, width=w)
            self.tx.pack(fill="x", padx=8)
            self.status_var = tk.StringVar(value="Ready. Plug in the cable and open EasyLAN on the other PC.")
            ttk.Label(r, textvariable=self.status_var, relief="sunken", anchor="w").pack(fill="x", side="bottom")

        def toggle_full(self):
            if self.full_var.get():
                if not messagebox.askyesno(APP, "The other PC (anyone with your pairing code) will be able to browse and copy "
                                                "ANY file on all drives of this PC.\n\nEnable full access?"):
                    self.full_var.set(False)
                    return
            self.cfg.full_access = self.full_var.get()
            self.cfg.save()
            self.status("Full drive access " + ("ENABLED" if self.cfg.full_access else "disabled"))

        # ---- loaders
        def local_loader(self, path):
            if not path:
                return [{"name": d, "dir": True, "size": 0, "mtime": 0} for d in list_drives()]
            with os.scandir(path) as it:
                return [e for e in (entry_info(d) for d in it) if e]

        def client(self):
            if not self.cur_peer:
                raise RuntimeError("No computer selected")
            p = self.disc.online().get(self.cur_peer)
            if not p:
                raise RuntimeError("That computer is offline")
            return Client(self.cfg, p["ip"], p["port"], self.cfg.peers[self.cur_peer]["code"])

        def remote_loader(self, path):
            return self.client().rpc(op="list", path=path)["entries"]

        # ---- peers
        def peer_warn(self, p):
            return (not p.get("manual") and not p.get("sees_me") and time.time() - p.get("first", time.time()) > 15)

        def refresh_peers(self):
            peers = self.disc.online()
            sig = tuple(sorted((k, v["name"], v["ip"], self.peer_warn(v)) for k, v in peers.items())) + (self.cur_peer,)
            if sig == self.peer_sig:
                return
            self.peer_sig = sig
            self.peer_ids = [k for k, _ in sorted(peers.items(), key=lambda kv: kv[1]["name"])]
            self.peer_list.delete(0, "end")
            for k in self.peer_ids:
                p = peers[k]
                tag = " (paired)" if self.cfg.peers.get(k, {}).get("code") else ""
                warn = "  ! can't see you" if self.peer_warn(p) else ""
                self.peer_list.insert("end", f"{p['name']}{tag}{warn}")
                if k == self.cur_peer:
                    self.peer_list.selection_set("end")

        def connect_selected(self, force=False):
            sel = self.peer_list.curselection()
            if not sel:
                return
            pid = self.peer_ids[sel[0]]
            if pid == self.cur_peer and not force:
                return
            p = self.disc.online().get(pid)
            if not p:
                return
            code = None if force and pid in self.cfg.peers and messagebox.askyesno(APP, "Re-enter the pairing code for this computer?") \
                else self.cfg.peers.get(pid, {}).get("code")
            if not code:
                code = simpledialog.askstring(APP, f"Enter the pairing code shown on {p['name']}:", parent=self.root)
                if not code:
                    return
                code = "".join(ch for ch in code if ch.isdigit())
            self.status(f"Connecting to {p['name']} ({p['ip']})...")

            def test():
                Client(self.cfg, p["ip"], p["port"], code).rpc(op="list", path="")

            def ok(_):
                self.cfg.peers[pid] = {"name": p["name"], "code": code}
                self.cfg.save()
                self.cur_peer = pid
                self.peer_sig = None
                self.remote.go("")
                self.status(f"Connected to {p['name']} ({p['ip']})")

            def bad(e):
                if isinstance(e, AuthError):
                    self.cfg.peers.pop(pid, None)
                    self.cfg.save()
                self.status(f"Could not connect to {p['name']}")
                messagebox.showerror(APP, f"Could not connect to {p['name']}:\n\n{explain(e, p['name'])}")
            self.bg(test, ok, bad)

        def connect_ip(self):
            ip = simpledialog.askstring(APP, "Address of the other computer\n(shown at the top of ITS EasyLAN window, e.g. 169.254.12.34):",
                                        parent=self.root)
            if not ip:
                return
            ip = ip.strip()
            code = simpledialog.askstring(APP, "Pairing code shown on that computer:", parent=self.root)
            if not code:
                return
            code = "".join(ch for ch in code if ch.isdigit())
            self.status(f"Connecting to {ip}...")

            def work():
                c = Client(self.cfg, ip, TCP_PORT, code)
                c.rpc(op="list", path="")
                return c.hello

            def ok(h):
                pid, name = h["id"], h.get("name", ip)
                self.disc.add_manual(pid, name, ip, TCP_PORT)
                self.cfg.peers[pid] = {"name": name, "code": code}
                self.cfg.save()
                self.cur_peer = pid
                self.peer_sig = None
                self.remote.go("")
                self.status(f"Connected to {name} ({ip})")
            self.bg(work, ok, lambda e: (self.status("Connection failed"),
                                         messagebox.showerror(APP, f"Could not connect to {ip}:\n\n{explain(e, ip)}")))

        # ---- transfers
        def add_job(self, job):
            self.jobs.append(job)
            self.job_rows[job] = self.tx.insert("", 0, text=job.name)

        def send(self):
            paths = [self.local.join(e["name"]) for e in self.local.selected()]
            if not paths or not self.cur_peer:
                self.status("Select a computer, then select files/folders in 'This PC' first.")
                return
            try:
                c = self.client()
            except Exception as e:
                self.status(str(e))
                return
            job = Job("Send", Path(paths[0]).name + (f" (+{len(paths) - 1})" if len(paths) > 1 else ""))
            self.add_job(job)
            self.run_job(job, lambda: run_send(job, c, paths), self.remote)

        def get(self):
            sel = self.remote.selected()
            if not sel or not self.cur_peer:
                self.status("Select a computer, then select files/folders in 'Other PC' first.")
                return
            try:
                c = self.client()
            except Exception as e:
                self.status(str(e))
                return
            dest = self.local.path or self.cfg.recv_dir
            items = [(e["name"], self.remote.join(e["name"]), e["dir"], e["size"]) for e in sel]
            job = Job("Get", sel[0]["name"] + (f" (+{len(sel) - 1})" if len(sel) > 1 else ""))
            self.add_job(job)
            self.status(f"Downloading into: {dest}")
            self.run_job(job, lambda: run_get(job, c, items, dest), self.local)

        def run_job(self, job, fn, refresh_pane):
            def work():
                try:
                    fn()
                    job.status = "Done"
                except Cancelled:
                    job.status = "Cancelled"
                except Exception as e:
                    log(f"job failed: {e!r}")
                    job.status = f"Failed: {explain(e)}"
                job.t_end = time.time()
                job.finished = True
                self.ui_q.put(lambda: refresh_pane.go(refresh_pane.path, quiet=True))
            threading.Thread(target=work, daemon=True).start()

        def cancel(self):
            for iid in self.tx.selection():
                for j, r in self.job_rows.items():
                    if r == iid:
                        j.cancel.set()

        def update_jobs(self):
            for j, iid in self.job_rows.items():
                j.tick()
                if j.total:
                    pct = f"{100 * min(j.done, j.total) / j.total:.0f}%"
                else:
                    pct = "100%" if j.finished and j.status == "Done" else "..."
                status = j.status
                if j.finished and j.status == "Done":
                    status = f"Done in {j.t_end - j.t0:.1f}s"
                elif not j.finished and j.speed > 0 and j.total:
                    status += f" - {max(0, (j.total - j.done) / j.speed):.0f}s left"
                spd = f"{fmt_size(j.speed)}/s" if j.speed > 0 else ""
                if j.finished and spd:
                    spd = "avg " + spd
                self.tx.item(iid, values=(j.kind, fmt_size(j.total), pct, spd, status))

        # ---- network / setup
        def net_loop(self):
            while True:
                try:
                    self.my_ips = local_ips()
                    if IS_WIN:
                        ads = get_ethernet_adapters()
                        up = [a for a in ads if a["Status"] == "Up"]
                        self.eth_up = bool(up)
                        self.eth_ready = any(any(i.startswith("169.254.") for i in a["Ips"]) or
                                             (a["Dhcp"].lower() == "enabled" and a["Ips"]) for a in up)
                        self.net_text = ("No Ethernet adapter" if not ads else
                                         "Ethernet: cable connected" if up else "Ethernet: no cable detected")
                    else:
                        self.net_text = "Ethernet auto-setup works on Windows only"
                except Exception as e:
                    log(f"net_loop error: {e!r}")
                time.sleep(6)

        def fix(self):
            if not IS_WIN:
                messagebox.showinfo(APP, "Automatic network setup is available on Windows only.")
                return
            self.status("Windows will ask for administrator permission - click YES on the prompt...")
            result = self.cfg.data_dir / "setup_result.json"

            def work():
                result.unlink(missing_ok=True)
                if not run_elevated("--setup", self.cfg.data_dir):
                    raise RuntimeError("Administrator permission was not granted.")
                for _ in range(120):
                    if result.exists():
                        time.sleep(0.3)
                        return json.loads(result.read_text("utf-8"))
                    time.sleep(0.5)
                raise RuntimeError("Timed out. Did you click YES on the Windows permission prompt?")

            def ok(r):
                self.cfg.changes += r.get("changes", [])
                self.cfg.save()
                self.status("Network prepared. Waiting for the other computer...")
                messagebox.showinfo(APP, "\n".join(r["log"]) + "\n\nDo the same on the other PC, then wait ~20 seconds.")
            self.bg(work, ok, lambda e: (self.status(str(e)), messagebox.showwarning(APP, str(e))))

        def run_diag(self):
            self.status("Running diagnostics...")
            self.bg(lambda: diagnose(self),
                    lambda t: (self.status("Diagnostics finished."), messagebox.showinfo("Diagnostics", t)),
                    lambda e: self.status(str(e)))

        def restore(self):
            result = self.cfg.data_dir / "setup_result.json"
            result.unlink(missing_ok=True)
            if run_elevated("--restore", self.cfg.data_dir):
                for _ in range(40):
                    if result.exists():
                        break
                    time.sleep(0.5)
                self.cfg.changes = []
                self.cfg.save()

        def close(self):
            if self.cfg.changes and IS_WIN:
                if messagebox.askyesno(APP, "EasyLAN changed your Ethernet settings.\nRestore the original network settings now?\n"
                                            "(Windows will ask for permission.)"):
                    self.restore()
            self.root.destroy()

        # ---- sharing dialog
        def sharing(self):
            w = tk.Toplevel(self.root)
            w.title("Sharing & settings")
            w.geometry("540x450")
            w.transient(self.root)
            ttk.Label(w, text="Computer name:").pack(anchor="w", padx=10, pady=(10, 0))
            name = tk.StringVar(value=self.cfg.name)
            ttk.Entry(w, textvariable=name).pack(fill="x", padx=10)
            ttk.Label(w, text="Folders the other PC may browse and download from:").pack(anchor="w", padx=10, pady=(10, 0))
            lb = tk.Listbox(w, height=7)
            lb.pack(fill="x", padx=10)
            for p in self.cfg.shared:
                lb.insert("end", p)

            def add():
                d = filedialog.askdirectory(parent=w)
                if d:
                    lb.insert("end", os.path.normpath(d))

            def rem():
                for i in reversed(lb.curselection()):
                    lb.delete(i)
            bar = ttk.Frame(w)
            bar.pack(anchor="w", padx=10, pady=3)
            ttk.Button(bar, text="Add folder...", command=add).pack(side="left")
            ttk.Button(bar, text="Remove", command=rem).pack(side="left", padx=4)
            ttk.Label(w, text="(For access to everything, use the 'ALL my drives' tick-box on the main window.)",
                      foreground="#666").pack(anchor="w", padx=10)
            ttk.Label(w, text="Received files are saved in:").pack(anchor="w", padx=10, pady=(10, 0))
            rd = tk.StringVar(value=self.cfg.recv_dir)
            row = ttk.Frame(w)
            row.pack(fill="x", padx=10)
            ttk.Entry(row, textvariable=rd).pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="...", width=3, command=lambda: rd.set(filedialog.askdirectory(parent=w) or rd.get())).pack(side="left")

            def restore_btn():
                if messagebox.askyesno(APP, "Restore original network settings? (administrator permission needed)", parent=w):
                    self.bg(lambda: self.restore(), None, None)
            ttk.Button(w, text="Restore original network settings", command=restore_btn).pack(anchor="w", padx=10, pady=10)

            def save():
                self.cfg.name = name.get().strip() or self.cfg.name
                self.cfg.shared = list(lb.get(0, "end"))
                for p in self.cfg.shared:
                    Path(p).mkdir(parents=True, exist_ok=True)
                self.cfg.recv_dir = rd.get()
                self.cfg.save()
                self.status("Sharing saved. The other PC will see the change within a few seconds.")
                w.destroy()
            ttk.Button(w, text="Save", command=save).pack(side="bottom", pady=10)

        # ---- main loop
        def tick(self):
            try:
                while True:
                    self.ui_q.get_nowait()()
            except queue.Empty:
                pass
            try:
                while True:
                    ev = self.events.get_nowait()
                    if ev[0] == "received":
                        self.status(f"Received from {ev[1]}: {os.path.basename(ev[2])}")
                        self.local.go(self.local.path, quiet=True)
            except queue.Empty:
                pass
            self.refresh_peers()
            self.update_jobs()
            n = len(self.disc.online())
            hint = ""
            if n == 0 and self.eth_up and time.time() - self.started > 25:
                hint = "   |   ! Nothing found - if the other PC sees you, an antivirus here is blocking EasyLAN (click Diagnose)"
            self.net_var.set(f"{self.net_text}   |   {n} computer(s) found{hint}")
            self.ip_var.set("My address: " + (", ".join(self.my_ips) or "none"))
            # keep the other PC's top-level list fresh (picks up newly shared folders)
            if self.cur_peer and self.remote.path == "" and time.time() - self.last_poll > 5:
                self.last_poll = time.time()
                self.remote.go("", quiet=True)
            if (IS_WIN and not self.asked and n == 0 and self.eth_up and not self.eth_ready
                    and time.time() - self.started > 8):
                self.asked = True
                if messagebox.askyesno(APP, "An Ethernet cable is connected but the network is not ready.\n"
                                            "Let EasyLAN prepare it automatically? (Windows will ask for permission.)"):
                    self.fix()
            self.root.after(300, self.tick)

        def run(self):
            self.root.mainloop()

