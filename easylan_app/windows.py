"""Windows network setup, firewall, elevation, and diagnostics."""
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .core import (
    APP, IS_WIN, NO_WINDOW, TCP_PORT, UDP_PORT, default_data_dir, fmt_code,
    local_ips, log, make_link_ip,
)

# --------------------------------------------------------------------------- Windows network setup
def ps(cmd, timeout=40):
    # stdin=DEVNULL is REQUIRED when running under pythonw (no console), otherwise it fails silently
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                       capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        log(f"powershell failed ({r.returncode}): {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def netsh(*args):
    try:
        r = subprocess.run(["netsh", *args], capture_output=True, text=True, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL)
    except Exception as e:
        log(f"netsh error: {e}")
        return False, str(e)
    if r.returncode != 0:
        log(f"netsh {' '.join(args)} -> {(r.stdout + r.stderr).strip()[:200]}")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def get_ethernet_adapters():
    if not IS_WIN:
        return []
    cmd = ("Get-NetAdapter -Physical | Where-Object {$_.MediaType -eq '802.3'} | ForEach-Object { "
           "$i=$_.ifIndex; $ip=@(Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue "
           "| ForEach-Object {$_.IPAddress}); "
           "$d=(Get-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue).Dhcp; "
           "[pscustomobject]@{Name=$_.Name;Index=$i;Status=[string]$_.Status;Ips=$ip;Dhcp=[string]$d} } "
           "| ConvertTo-Json -Compress")
    try:
        out = ps(cmd)
        if not out:
            return []
        data = json.loads(out)
        data = data if isinstance(data, list) else [data]
        for a in data:
            if isinstance(a.get("Ips"), str):
                a["Ips"] = [a["Ips"]]
            a["Ips"] = a.get("Ips") or []
        return data
    except Exception as e:
        log(f"get_ethernet_adapters error: {e}")
        return []


def firewall_rules(program=None):
    netsh("advfirewall", "firewall", "delete", "rule", "name=EasyLAN-TCP")
    netsh("advfirewall", "firewall", "delete", "rule", "name=EasyLAN-UDP")
    remote = "remoteip=LocalSubnet,169.254.0.0/16"
    ok1, m1 = netsh("advfirewall", "firewall", "add", "rule", "name=EasyLAN-TCP", "dir=in", "action=allow",
                    "protocol=TCP", f"localport={TCP_PORT}", remote, "profile=any")
    ok2, m2 = netsh("advfirewall", "firewall", "add", "rule", "name=EasyLAN-UDP", "dir=in", "action=allow",
                    "protocol=UDP", f"localport={UDP_PORT}", remote, "profile=any")
    return ok1 and ok2


def setup_main(data_dir):
    """Runs elevated (admin)."""
    res = {"ok": True, "log": [], "changes": []}
    try:
        link = make_link_ip()
        res["log"].append("Firewall rules for EasyLAN ports: " + ("OK" if firewall_rules() else "failed"))
        ads = [a for a in get_ethernet_adapters() if a["Status"] == "Up"]
        if not ads:
            res["log"].append("No connected Ethernet cable detected.")
        for a in ads:
            name, ips, dhcp = a["Name"], a["Ips"], a["Dhcp"].lower() == "enabled"
            if any(i.startswith("169.254.") for i in ips):
                res["log"].append(f"{name}: already has a link-local address.")
            elif dhcp and ips:
                res["log"].append(f"{name}: has a DHCP lease (router/switch network) - left unchanged.")
            elif dhcp:
                ok, m = netsh("interface", "ipv4", "set", "address", f"name={name}", "static", link, "255.255.0.0")
                res["log"].append(f"{name}: assigned {link} ({'OK' if ok else m})")
                if ok:
                    res["changes"].append({"type": "dhcp_to_static", "name": name, "ip": link})
            else:
                ok, m = netsh("interface", "ipv4", "add", "address", f"name={name}", link, "255.255.0.0")
                res["log"].append(f"{name}: added {link} alongside existing settings ({'OK' if ok else m})")
                if ok:
                    res["changes"].append({"type": "added", "name": name, "ip": link})
    except Exception as e:
        res["ok"] = False
        res["log"].append(f"Error: {e}")
    (Path(data_dir) / "setup_result.json").write_text(json.dumps(res), "utf-8")


def restore_main(data_dir):
    res = {"ok": True, "log": [], "restored": True}
    try:
        cfgf = Path(data_dir) / "config.json"
        changes = json.loads(cfgf.read_text("utf-8")).get("changes", [])
        for c in changes:
            if c["type"] == "added":
                ok, m = netsh("interface", "ipv4", "delete", "address", f"name={c['name']}", f"addr={c['ip']}")
            else:
                ok, m = netsh("interface", "ipv4", "set", "address", f"name={c['name']}", "source=dhcp")
            res["log"].append(f"{c['name']}: restored ({'OK' if ok else m})")
    except Exception as e:
        res["ok"] = False
        res["log"].append(f"Error: {e}")
    (Path(data_dir) / "setup_result.json").write_text(json.dumps(res), "utf-8")


def run_elevated(flag, data_dir):
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, f'{flag} --data "{data_dir}"'
    else:
        entrypoint = Path(__file__).resolve().parent.parent / "easylan.py"
        exe, params = sys.executable, f'"{entrypoint}" {flag} --data "{data_dir}"'
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 0) > 32


def av_products():
    if not IS_WIN:
        return []
    try:
        out = ps("Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | "
                 "ForEach-Object { $_.displayName }")
        return [x.strip() for x in out.splitlines() if x.strip()]
    except Exception as e:
        log(f"av_products error: {e}")
        return []


def diagnose(app):
    L = [f"Computer name: {app.cfg.name}", f"Pairing code: {fmt_code(app.cfg.code)}",
         f"Local IPv4 addresses: {', '.join(local_ips()) or 'none'}", ""]
    if IS_WIN:
        ads = get_ethernet_adapters()
        if not ads:
            L.append("[!] No physical Ethernet adapter found. Check the adapter is enabled in Device Manager.")
        for a in ads:
            L.append(f"Adapter '{a['Name']}': {a['Status']}, IPv4: {', '.join(a['Ips']) or 'none'}, DHCP: {a['Dhcp']}")
        if ads and not any(a["Status"] == "Up" for a in ads):
            L.append("[!] Cable not detected. Check both ends, that the other PC is powered on, and the port LEDs.")
        av = [x for x in av_products() if "defender" not in x.lower()]
        if av:
            L += ["", f"Security software on this PC: {', '.join(av)}",
                  "[!] Third-party antivirus firewalls often block EasyLAN. Allow UDP 45454 and TCP 45455,",
                  "    or allow EasyLAN/Python in its firewall settings."]
    peers = app.disc.online()
    L.append("")
    L.append(f"Other EasyLAN computers seen: {len(peers)}")
    for p in peers.values():
        extra = ""
        if not p.get("manual") and not p.get("sees_me") and time.time() - p.get("first", time.time()) > 15:
            extra = "   <-- it CANNOT see this PC (this PC's firewall/antivirus blocks incoming EasyLAN traffic)"
        L.append(f"  - {p['name']} at {p['ip']}{extra}")
    if not peers:
        L += ["", "[!] The other computer is not visible. Try:",
              "  1. Make sure EasyLAN is running on the OTHER PC too.",
              "  2. Click 'Connect automatically' on BOTH PCs (needs administrator permission).",
              "  3. If the other PC already shows THIS PC, an antivirus/firewall here is blocking incoming traffic:",
              "     allow EasyLAN, or use 'Connect by IP...' (type the address shown on the other PC).",
              "  4. Wait up to a minute - Windows can take time to settle a new cable."]
    L += ["", f"Log file: {default_data_dir() / 'easylan.log'}"]
    return "\n".join(L)


