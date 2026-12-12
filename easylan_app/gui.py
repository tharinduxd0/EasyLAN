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
    entry_info, explain, fmt_code, fmt_size, list_drives, local_ips, log,
)
from .network import Client, Discovery, Server
from .transfers import Job, run_get, run_send
from .windows import diagnose, get_ethernet_adapters, run_elevated


def drag_transfer_direction(source_remote, target_remote):
    if source_remote == target_remote:
        return None
    return "get" if source_remote else "send"


def local_drop_destination(path, entry):
    if entry and entry.get("dir"):
        return os.path.join(path, entry["name"]) if path else entry["name"]
    return path


# --------------------------------------------------------------------------- GUI
if tk:
    class Pane(ttk.Frame):
        def __init__(self, master, app, title, loader, remote):
            super().__init__(master, style="Pane.TFrame")
            self.app, self.loader, self.remote, self.path = app, loader, remote, ""
            self.entries = {}
            header = ttk.Frame(self, style="PaneHeader.TFrame")
            header.pack(fill="x", padx=10, pady=(10, 6))
            ttk.Label(header, text=title, style="PaneTitle.TLabel").pack(side="left")
            ttk.Label(header, text="Other computer" if remote else "This computer",
                      style="PaneSubtitle.TLabel").pack(side="right")

            bar = ttk.Frame(self, style="Pane.TFrame")
            bar.pack(fill="x", padx=10, pady=(0, 8))
            ttk.Button(bar, text="Top", width=5, style="Tool.TButton",
                       command=lambda: self.go("")).pack(side="left")
            ttk.Button(bar, text="Up", width=5, style="Tool.TButton",
                       command=self.up).pack(side="left", padx=(4, 0))
            ttk.Button(bar, text="Refresh", width=8, style="Tool.TButton",
                       command=lambda: self.go(self.path)).pack(side="left", padx=(4, 8))
            self.var = tk.StringVar()
            e = ttk.Entry(bar, textvariable=self.var, style="Path.TEntry")
            e.pack(side="left", fill="x", expand=True, padx=2)
            e.bind("<Return>", lambda _: self.go(self.var.get().strip()))
            table = ttk.Frame(self, style="Pane.TFrame")
            table.pack(fill="both", expand=True, padx=10, pady=(0, 10))
            self.tree = ttk.Treeview(table, columns=("size", "mod"), selectmode="extended",
                                     height=12, style="Files.Treeview")
            self.tree.heading("#0", text="Name")
            self.tree.heading("size", text="Size")
            self.tree.heading("mod", text="Modified")
            self.tree.column("#0", width=270, minwidth=160)
            self.tree.column("size", width=82, anchor="e")
            self.tree.column("mod", width=128, anchor="w")
            sb = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview,
                               style="Modern.Vertical.TScrollbar")
            self.tree.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            self.tree.pack(fill="both", expand=True)
            self.tree.bind("<Double-1>", self.open)
            self.tree.bind("<ButtonPress-1>", self.app.begin_drag)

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
                self.tree.insert("", "end", iid=str(i),
                                 text=("> " if e["dir"] else "  ") + e["name"],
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
            self.queue_condition = threading.Condition()
            self.queue_worker = None
            self.queue_stopping = False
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
            self.drag_state = None
            self.local.go(str(Path.home()))
            threading.Thread(target=self.net_loop, daemon=True).start()
            self.root.after(150, self.tick)
            self.root.bind_all("<B1-Motion>", self.drag_motion, add="+")
            self.root.bind_all("<ButtonRelease-1>", self.end_drag, add="+")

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

        def begin_drag(self, event):
            widget = self.root.winfo_containing(event.x_root, event.y_root)
            pane = self.pane_for_widget(widget)
            if not pane or widget != pane.tree:
                self.drag_state = None
                return
            item = pane.tree.identify_row(event.y)
            if not item or item not in pane.entries:
                self.drag_state = None
                return
            self.drag_state = {
                "pane": pane,
                "item": item,
                "x": event.x_root,
                "y": event.y_root,
                "active": False,
                "entries": None,
            }

        def drag_motion(self, event):
            state = self.drag_state
            if not state:
                return
            if not state["active"]:
                if max(abs(event.x_root - state["x"]), abs(event.y_root - state["y"])) < 6:
                    return
                pane = state["pane"]
                if state["item"] not in pane.tree.selection():
                    pane.tree.selection_set(state["item"])
                entries = pane.selected()
                if not entries:
                    self.drag_state = None
                    return
                state["entries"] = entries
                state["active"] = True
                self.root.configure(cursor="hand2")
            target = self.pane_for_widget(self.widget_at(event.x_root, event.y_root))
            direction = drag_transfer_direction(state["pane"].remote, target.remote) if target else None
            if direction == "send":
                self.status(f"Drop to send {len(state['entries'])} item(s) to {self.cur_peer_name()}")
            elif direction == "get":
                self.status(f"Drop to download {len(state['entries'])} item(s)")
            else:
                self.status("Drag selected files or folders to the opposite computer pane")

        def end_drag(self, event):
            state, self.drag_state = self.drag_state, None
            self.root.configure(cursor="")
            if not state or not state["active"]:
                return
            target = self.pane_for_widget(self.widget_at(event.x_root, event.y_root))
            if not target:
                self.status("Drop cancelled")
                return
            direction = drag_transfer_direction(state["pane"].remote, target.remote)
            if direction == "send":
                paths = [state["pane"].join(entry["name"]) for entry in state["entries"]]
                self.send(paths=paths)
            elif direction == "get":
                target_item = target.tree.identify_row(event.y_root - target.tree.winfo_rooty())
                target_entry = target.entries.get(target_item)
                dest = local_drop_destination(target.path, target_entry)
                self.get(entries=state["entries"], dest_dir=dest or self.cfg.recv_dir)
            else:
                self.status("Drop on the opposite computer pane to transfer these items")

        def widget_at(self, x, y):
            try:
                return self.root.winfo_containing(x, y)
            except tk.TclError:
                return None

        @staticmethod
        def pane_for_widget(widget):
            while widget is not None:
                if isinstance(widget, Pane):
                    return widget
                widget = getattr(widget, "master", None)
            return None

        def cur_peer_name(self):
            if not self.cur_peer:
                return "Other PC"
            peer = self.disc.online().get(self.cur_peer, {})
            return peer.get("name", "Other PC")

        # ---- UI
        def build(self):
            r = self.root
            r.configure(bg="#F4F7FB")
            r.minsize(980, 680)
            r.geometry("1280x820")
            style = ttk.Style(r)
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            style.configure(".", font=("Segoe UI", 9), background="#F4F7FB", foreground="#172033")
            style.configure("TFrame", background="#F4F7FB")
            style.configure("Pane.TFrame", background="#FFFFFF")
            style.configure("PaneHeader.TFrame", background="#FFFFFF")
            style.configure("Card.TFrame", background="#FFFFFF", borderwidth=0, relief="flat")
            style.configure("Header.TFrame", background="#FFFFFF")
            style.configure("PaneTitle.TLabel", background="#FFFFFF", foreground="#172033",
                            font=("Segoe UI", 13, "bold"))
            style.configure("PaneSubtitle.TLabel", background="#FFFFFF", foreground="#7B8799")
            style.configure("Brand.TLabel", background="#FFFFFF", foreground="#172033",
                            font=("Segoe UI", 18, "bold"))
            style.configure("Muted.TLabel", background="#FFFFFF", foreground="#7B8799")
            style.configure("Status.TLabel", background="#EEF5FF", foreground="#315B8A",
                            font=("Segoe UI", 9, "bold"))
            style.configure("Section.TLabel", background="#F4F7FB", foreground="#4B5871",
                            font=("Segoe UI", 8, "bold"))
            style.configure("TButton", background="#FFFFFF", foreground="#31415F",
                            borderwidth=1, focusthickness=0, padding=(10, 7), relief="solid")
            style.map("TButton", background=[("active", "#EDF4FF"), ("pressed", "#DCEAFF")])
            style.configure("Primary.TButton", background="#2563EB", foreground="#FFFFFF",
                            borderwidth=0, padding=(12, 8), font=("Segoe UI", 9, "bold"))
            style.map("Primary.TButton", background=[("active", "#1D4ED8"), ("pressed", "#1E40AF")])
            style.configure("Danger.TButton", background="#FFFFFF", foreground="#B42318",
                            borderwidth=1, padding=(10, 7))
            style.configure("Tool.TButton", background="#F8FAFC", foreground="#4B5871",
                            borderwidth=1, padding=(7, 5))
            style.configure("Path.TEntry", fieldbackground="#F8FAFC", foreground="#29354A",
                            borderwidth=1, padding=(8, 6), relief="solid")
            style.configure("Files.Treeview", background="#FFFFFF", foreground="#273247",
                            fieldbackground="#FFFFFF", borderwidth=0, rowheight=34,
                            font=("Segoe UI", 9))
            style.configure("Files.Treeview.Heading", background="#F1F5F9", foreground="#667085",
                            borderwidth=0, padding=(8, 7), font=("Segoe UI", 9, "bold"))
            style.map("Files.Treeview", background=[("selected", "#DCEAFF")],
                      foreground=[("selected", "#174EA6")])
            style.configure("Transfers.Treeview", background="#FFFFFF", foreground="#273247",
                            fieldbackground="#FFFFFF", borderwidth=0, rowheight=36,
                            font=("Segoe UI", 9))
            style.configure("Transfers.Treeview.Heading", background="#F1F5F9", foreground="#667085",
                            borderwidth=0, padding=(8, 7), font=("Segoe UI", 9, "bold"))
            style.map("Transfers.Treeview", background=[("selected", "#DCEAFF")],
                      foreground=[("selected", "#174EA6")])
            style.configure("Modern.Vertical.TScrollbar", background="#C8D1DF",
                            troughcolor="#F7F9FC", borderwidth=0, arrowsize=0)

            top = ttk.Frame(r, style="Header.TFrame", height=72)
            top.pack(fill="x")
            brand = ttk.Frame(top, style="Header.TFrame")
            brand.pack(side="left", padx=18, pady=12)
            ttk.Label(brand, text="EasyLAN", style="Brand.TLabel").pack(side="left")
            self.net_var = tk.StringVar()
            ttk.Label(top, textvariable=self.net_var, style="Status.TLabel",
                      padding=(10, 7)).pack(side="left", padx=(10, 0), pady=12)
            actions = ttk.Frame(top, style="Header.TFrame")
            actions.pack(side="right", padx=18, pady=12)
            ttk.Button(actions, text="Connect automatically", style="Primary.TButton",
                       command=self.fix).pack(side="left")
            ttk.Button(actions, text="Connect by IP", command=self.connect_ip).pack(side="left", padx=(6, 0))
            ttk.Button(actions, text="Diagnose", command=self.run_diag).pack(side="left", padx=(6, 0))
            ttk.Button(actions, text="Sharing", command=self.sharing).pack(side="left", padx=(6, 0))

            code = ttk.Frame(r, style="TFrame", padding=(18, 10, 18, 8))
            code.pack(fill="x")
            identity = ttk.Frame(code, style="Card.TFrame")
            identity.pack(side="left", fill="x", expand=True)
            ttk.Label(identity, text=self.cfg.name, style="PaneTitle.TLabel",
                      padding=(12, 8, 12, 0)).pack(anchor="w")
            ttk.Label(identity, text="This computer", style="Muted.TLabel",
                      padding=(12, 1, 12, 8)).pack(anchor="w")
            pairing = ttk.Frame(code, style="Card.TFrame")
            pairing.pack(side="right", padx=(10, 0))
            ttk.Label(pairing, text="PAIRING CODE", style="Muted.TLabel",
                      padding=(12, 7, 12, 0)).pack(anchor="w")
            ttk.Label(pairing, text=fmt_code(self.cfg.code),
                      foreground="#2563EB", background="#FFFFFF",
                      font=("Consolas", 16, "bold"), padding=(12, 0, 12, 8)).pack(anchor="w")
            self.ip_var = tk.StringVar()
            ttk.Label(code, textvariable=self.ip_var, style="Muted.TLabel").pack(side="right", padx=14)

            share = ttk.Frame(r, padding=(18, 4, 18, 8), style="TFrame")
            share.pack(fill="x")
            self.full_var = tk.BooleanVar(value=self.cfg.full_access)
            ttk.Checkbutton(share, text="Let the other PC browse ALL my drives (C:, D: ...)",
                            variable=self.full_var, command=self.toggle_full).pack(side="left")
            ttk.Label(share, text="Off = only folders selected in Sharing",
                      style="Muted.TLabel").pack(side="left", padx=(8, 0))

            main = ttk.Frame(r, padding=(18, 4, 18, 8), style="TFrame")
            main.pack(fill="both", expand=True)
            left = ttk.Frame(main, width=210, style="Card.TFrame")
            left.pack(side="left", fill="y", padx=(0, 10))
            left.pack_propagate(False)
            ttk.Label(left, text="Computers", style="PaneTitle.TLabel",
                      padding=(12, 10, 12, 4)).pack(anchor="w")
            self.peer_list = tk.Listbox(left, width=26, height=8, exportselection=False,
                                        bg="#FFFFFF", fg="#273247", selectbackground="#DCEAFF",
                                        selectforeground="#174EA6", activestyle="none",
                                        highlightthickness=0, borderwidth=0, font=("Segoe UI", 9))
            self.peer_list.pack(fill="both", expand=True, padx=8, pady=(4, 8))
            self.peer_list.bind("<<ListboxSelect>>", lambda _: self.connect_selected())
            self.peer_list.bind("<Double-1>", lambda _: self.connect_selected(force=True))
            ttk.Button(left, text="Connect / enter code", style="Primary.TButton",
                       command=lambda: self.connect_selected(force=True)).pack(fill="x", padx=8, pady=(0, 8))
            self.peer_ids, self.peer_sig = [], None
            ttk.Label(left, text="Select a computer, then enter the code shown on that PC.",
                      style="Muted.TLabel", wraplength=190).pack(anchor="w", padx=12, pady=(0, 10))

            panes = ttk.Frame(main)
            panes.pack(side="left", fill="both", expand=True)
            self.local = Pane(panes, self, "This PC", self.local_loader, False)
            self.local.pack(side="left", fill="both", expand=True)
            mid = ttk.Frame(panes, style="TFrame", width=86)
            mid.pack(side="left", fill="y", padx=5)
            ttk.Label(mid, text="TRANSFER", style="Section.TLabel").pack(pady=(66, 8))
            ttk.Button(mid, text="Send >>", style="Primary.TButton",
                       command=self.send).pack(fill="x", pady=(0, 6))
            ttk.Button(mid, text="<< Get", command=self.get).pack(fill="x")
            self.remote = Pane(panes, self, "Other PC", self.remote_loader, True)
            self.remote.pack(side="left", fill="both", expand=True)

            tf = ttk.Frame(r, style="Card.TFrame", padding=(10, 8))
            tf.pack(fill="x", padx=18, pady=(0, 8))
            ttk.Label(tf, text="Transfer queue", style="PaneTitle.TLabel").pack(side="left")
            controls = ttk.Frame(tf, style="Card.TFrame")
            controls.pack(side="right")
            self.pause_btn = ttk.Button(controls, text="Pause", command=self.pause_selected,
                                        state="disabled")
            self.pause_btn.pack(side="left", padx=(0, 6))
            self.resume_btn = ttk.Button(controls, text="Resume", command=self.resume_selected,
                                         state="disabled")
            self.resume_btn.pack(side="left", padx=(0, 6))
            self.cancel_btn = ttk.Button(controls, text="Cancel selected", style="Danger.TButton",
                                         command=self.cancel, state="disabled")
            self.cancel_btn.pack(side="left")
            table_wrap = ttk.Frame(r, style="Card.TFrame")
            table_wrap.pack(fill="x", padx=18, pady=(0, 8))
            self.tx = ttk.Treeview(table_wrap, columns=("kind", "size", "prog", "speed", "status"),
                                   height=5, style="Transfers.Treeview", selectmode="extended")
            for c, t, w in (("#0", "Name", 240), ("kind", "Type", 70), ("size", "Total size", 90),
                            ("prog", "Progress / transferred", 230), ("speed", "Speed", 100),
                            ("status", "Status", 250)):
                self.tx.heading(c, text=t)
                self.tx.column(c, width=w)
            self.tx.bind("<<TreeviewSelect>>", lambda _: self.update_queue_controls())
            self.tx.pack(fill="x", padx=8, pady=8)
            ttk.Label(r, text="Transfers run one at a time in queue order. Queue state is kept for this session only.",
                      style="Muted.TLabel").pack(anchor="w", padx=20, pady=(0, 6))
            self.status_var = tk.StringVar(value="Ready. Plug in the cable and open EasyLAN on the other PC.")
            ttk.Label(r, textvariable=self.status_var, anchor="w",
                      background="#EAF0F8", foreground="#4B5871",
                      padding=(18, 7)).pack(fill="x", side="bottom")

        def toggle_full(self):
            if self.full_var.get():
                if not messagebox.askyesno(APP, "The other PC (anyone with your pairing code) will be able to browse and copy "
                                                "ANY file on all drives of this PC.\n\nEnable full access?"):
                    self.full_var.set(False)
                    return
            self.cfg.full_access = self.full_var.get()
            self.cfg.save()
            self.status("Full drive access " + ("ENABLED" if self.cfg.full_access else "disabled"))
            if IS_WIN and self.cfg.windows_sharing:
                self.sync_windows_sharing()

        def sync_windows_sharing(self):
            def work():
                result = self.cfg.data_dir / "setup_result.json"
                result.unlink(missing_ok=True)
                if not run_elevated("--sync-shares", self.cfg.data_dir):
                    raise RuntimeError("Administrator permission was not granted.")
                for _ in range(80):
                    if result.exists():
                        time.sleep(0.2)
                        return json.loads(result.read_text("utf-8"))
                    time.sleep(0.5)
                raise RuntimeError("Timed out while updating Windows Network shares.")
            self.bg(work,
                    lambda r: self.status("Windows Network sharing updated."),
                    lambda e: (self.status(str(e)), messagebox.showwarning(APP, str(e))))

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
            self.job_rows[job] = self.tx.insert("", "end", text=job.name)

        def enqueue_job(self, job, fn, refresh_pane):
            job.work = fn
            job.refresh_pane = refresh_pane
            self.add_job(job)
            with self.queue_condition:
                self.jobs.append(job)
                if not self.queue_worker or not self.queue_worker.is_alive():
                    self.queue_worker = threading.Thread(target=self.queue_loop, daemon=True)
                    self.queue_worker.start()
                self.queue_condition.notify_all()

        def send(self, paths=None):
            if paths is None:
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
            self.enqueue_job(job, lambda: run_send(job, c, paths), self.remote)

        def get(self, entries=None, dest_dir=None):
            sel = self.remote.selected() if entries is None else entries
            if not sel or not self.cur_peer:
                self.status("Select a computer, then select files/folders in 'Other PC' first.")
                return
            try:
                c = self.client()
            except Exception as e:
                self.status(str(e))
                return
            dest = dest_dir or self.local.path or self.cfg.recv_dir
            items = [(e["name"], self.remote.join(e["name"]), e["dir"], e["size"]) for e in sel]
            job = Job("Get", sel[0]["name"] + (f" (+{len(sel) - 1})" if len(sel) > 1 else ""))
            self.status(f"Downloading into: {dest}")
            self.enqueue_job(job, lambda: run_get(job, c, items, dest), self.local)

        def queue_loop(self):
            while True:
                with self.queue_condition:
                    job = next((item for item in self.jobs if item.state == Job.QUEUED), None)
                    while job is None and not self.queue_stopping:
                        self.queue_condition.wait()
                        job = next((item for item in self.jobs if item.state == Job.QUEUED), None)
                    if self.queue_stopping:
                        return
                    if not job.start():
                        continue
                try:
                    job.work()
                except Cancelled:
                    job.finish(Job.CANCELLED)
                except Exception as e:
                    log(f"job failed: {e!r}")
                    job.finish(Job.FAILED, explain(e))
                else:
                    job.finish(Job.COMPLETED)
                self.ui_q.put(lambda pane=job.refresh_pane: pane.go(pane.path, quiet=True))
                with self.queue_condition:
                    self.queue_condition.notify_all()

        def selected_jobs(self):
            rows = set(self.tx.selection())
            return [job for job, row in self.job_rows.items() if row in rows]

        def update_queue_controls(self):
            selected = self.selected_jobs()
            self.pause_btn.configure(state="normal" if any(
                job.state in (Job.QUEUED, Job.TRANSFERRING) for job in selected) else "disabled")
            self.resume_btn.configure(state="normal" if any(
                job.state == Job.PAUSED for job in selected) else "disabled")
            self.cancel_btn.configure(state="normal" if any(
                job.state not in Job.TERMINAL and job.state != Job.CANCELLING for job in selected)
                else "disabled")

        def pause_selected(self):
            paused = sum(job.pause() for job in self.selected_jobs())
            with self.queue_condition:
                self.queue_condition.notify_all()
            self.status(f"Paused {paused} transfer(s)." if paused else "No selected transfer can be paused.")
            self.update_queue_controls()

        def resume_selected(self):
            resumed = sum(job.resume() for job in self.selected_jobs())
            with self.queue_condition:
                self.queue_condition.notify_all()
            self.status(f"Resumed {resumed} transfer(s)." if resumed else "No selected transfer can be resumed.")
            self.update_queue_controls()

        def cancel(self):
            cancelled = sum(job.request_cancel() for job in self.selected_jobs())
            with self.queue_condition:
                self.queue_condition.notify_all()
            self.status(f"Cancelled {cancelled} transfer(s)." if cancelled else "No selected transfer can be cancelled.")
            self.update_queue_controls()

        def update_jobs(self):
            for j, iid in self.job_rows.items():
                j.tick()
                if j.total:
                    pct = f"{100 * min(j.done, j.total) / j.total:.0f}%"
                elif j.state == Job.COMPLETED:
                    pct = "100%"
                elif j.state == Job.QUEUED:
                    pct = "Waiting"
                else:
                    pct = "Preparing"
                total = fmt_size(j.total) if j.total or j.state != Job.QUEUED else "—"
                progress = f"{pct} · {fmt_size(j.done)} / {total}"
                status = {
                    Job.QUEUED: "Waiting",
                    Job.PAUSED: "Paused",
                    Job.CANCELLING: "Cancelling",
                    Job.CANCELLED: "Cancelled",
                    Job.COMPLETED: "Completed",
                    Job.FAILED: f"Failed: {j.error}",
                }.get(j.state, f"Transferring · {j.status}")
                if j.state == Job.COMPLETED and j.t_end is not None:
                    status += f" · {j.active_time:.1f}s"
                elif j.state == Job.TRANSFERRING and j.speed > 0 and j.total:
                    status += f" · {max(0, (j.total - j.done) / j.speed):.0f}s left"
                spd = f"{fmt_size(j.speed)}/s" if j.speed > 0 else ""
                self.tx.item(iid, values=(j.kind, total, progress, spd, status))
            self.update_queue_controls()

        def stop_queue(self):
            with self.queue_condition:
                self.queue_stopping = True
                for job in self.jobs:
                    job.request_cancel()
                self.queue_condition.notify_all()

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
            self.stop_queue()
            self.root.destroy()

        # ---- sharing dialog
        def sharing(self):
            w = tk.Toplevel(self.root)
            w.title("Sharing & settings")
            w.geometry("620x560")
            w.configure(bg="#F4F7FB")
            w.minsize(540, 500)
            w.transient(self.root)
            ttk.Label(w, text="Sharing settings", style="PaneTitle.TLabel",
                      padding=(16, 14, 16, 8)).pack(anchor="w")
            ttk.Label(w, text="Computer name").pack(anchor="w", padx=16, pady=(4, 4))
            name = tk.StringVar(value=self.cfg.name)
            ttk.Entry(w, textvariable=name, style="Path.TEntry").pack(fill="x", padx=16)
            ttk.Label(w, text="Shared folders").pack(anchor="w", padx=16, pady=(14, 4))
            folders = ttk.Frame(w, style="Card.TFrame")
            folders.pack(fill="both", expand=True, padx=16)
            lb = tk.Listbox(folders, height=7, bg="#FFFFFF", fg="#273247",
                            selectbackground="#DCEAFF", selectforeground="#174EA6",
                            activestyle="none", highlightthickness=0, borderwidth=0,
                            font=("Segoe UI", 9))
            lb.pack(fill="both", expand=True, padx=8, pady=8)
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
            bar.pack(anchor="w", padx=16, pady=6)
            ttk.Button(bar, text="Add folder", command=add).pack(side="left")
            ttk.Button(bar, text="Remove", style="Danger.TButton", command=rem).pack(side="left", padx=(6, 0))
            windows_sharing = tk.BooleanVar(value=self.cfg.windows_sharing)
            ttk.Checkbutton(w, text="Show shared folders in Windows File Explorer Network",
                            variable=windows_sharing).pack(anchor="w", padx=16, pady=(8, 0))
            ttk.Label(w, text="For access to every drive, enable 'ALL my drives' on the main window.",
                      style="Muted.TLabel").pack(anchor="w", padx=16)
            ttk.Label(w, text="Download destination").pack(anchor="w", padx=16, pady=(12, 4))
            rd = tk.StringVar(value=self.cfg.recv_dir)
            row = ttk.Frame(w)
            row.pack(fill="x", padx=16)
            ttk.Entry(row, textvariable=rd, style="Path.TEntry").pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="Browse", command=lambda: rd.set(filedialog.askdirectory(parent=w) or rd.get())).pack(side="left", padx=(6, 0))

            def restore_btn():
                if messagebox.askyesno(APP, "Restore original network settings? (administrator permission needed)", parent=w):
                    self.bg(lambda: self.restore(), None, None)
            ttk.Button(w, text="Restore original network settings", command=restore_btn).pack(anchor="w", padx=16, pady=12)

            def save():
                self.cfg.name = name.get().strip() or self.cfg.name
                self.cfg.shared = list(lb.get(0, "end"))
                for p in self.cfg.shared:
                    Path(p).mkdir(parents=True, exist_ok=True)
                self.cfg.windows_sharing = bool(windows_sharing.get())
                self.cfg.recv_dir = rd.get()
                self.cfg.save()
                self.status("Sharing saved. The other PC will see the change within a few seconds.")
                w.destroy()
                if IS_WIN:
                    self.sync_windows_sharing()
            ttk.Button(w, text="Save changes", style="Primary.TButton", command=save).pack(side="bottom", pady=14)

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

