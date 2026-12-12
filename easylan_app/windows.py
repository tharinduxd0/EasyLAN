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
    list_drives, local_ips, log, make_link_ip,
)


def share_name(path):
    name = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in Path(path).name or "EasyLAN").strip(" .")
    name = name or "EasyLAN"
    return f"EasyLAN-{name}"[:80]


def managed_share_items(cfg):
    items = []
    seen = set()
    for path in cfg.shared:
        p = Path(path)
        if p.is_dir():
            name = share_name(p)
            base = name
            n = 2
            while name.lower() in seen:
                name = f"{base}-{n}"[:80]
                n += 1
            seen.add(name.lower())
            items.append({"name": name, "path": str(p)})
    if cfg.full_access:
        for drive in list_drives():
            p = Path(drive)
            name = f"EasyLAN-{drive[:1].upper()}-Drive"
            if name.lower() not in seen:
                seen.add(name.lower())
                items.append({"name": name, "path": str(p)})
    return items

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


def windows_network_sharing(cfg):
    """Enable private-network discovery and synchronize EasyLAN SMB shares."""
    res = {"ok": True, "log": []}
    if not IS_WIN:
        res["ok"] = False
        res["log"].append("Windows Network sharing is available on Windows only.")
        return res

    script = r'''
$ErrorActionPreference = 'Stop'
$managedDescription = 'EasyLAN managed share'

Get-SmbShare -ErrorAction SilentlyContinue |
  Where-Object { $_.Description -eq $managedDescription } |
  ForEach-Object { Remove-SmbShare -Name $_.Name -Force -ErrorAction SilentlyContinue }

$items = ConvertFrom-Json -InputObject $env:EASYLAN_SHARE_ITEMS
if ($env:EASYLAN_WINDOWS_SHARING -eq '1') {
  foreach ($item in $items) {
    if (Test-Path -LiteralPath $item.path -PathType Container) {
      New-SmbShare -Name $item.name -Path $item.path -Description $managedDescription `
        -FolderEnumerationMode AccessBased -CachingMode None -FullAccess 'Everyone' `
        -ErrorAction SilentlyContinue | Out-Null
    }
  }
}
'''
    env = os.environ.copy()
    env["EASYLAN_WINDOWS_SHARING"] = "1" if cfg.windows_sharing else "0"
    env["EASYLAN_SHARE_ITEMS"] = json.dumps(managed_share_items(cfg))
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, timeout=40, creationflags=NO_WINDOW,
            stdin=subprocess.DEVNULL, env=env,
        )
        if r.returncode != 0:
            res["ok"] = False
            res["log"].append((r.stderr or r.stdout).strip()[:300] or "Windows share configuration failed.")
        else:
            res["log"].append("Windows Network sharing synchronized.")
    except Exception as e:
        res["ok"] = False
        res["log"].append(f"Windows share configuration failed: {e}")

    net = netsh("advfirewall", "firewall", "set", "rule",
                "group=File and Printer Sharing", "new", "enable=Yes", "profile=private")
    if net[0]:
        res["log"].append("File and Printer Sharing firewall rules: OK")
    else:
        res["log"].append("File and Printer Sharing firewall rules: failed")

    try:
        ps("Set-Service -Name LanmanServer -StartupType Automatic -ErrorAction SilentlyContinue; "
           "Start-Service -Name LanmanServer -ErrorAction SilentlyContinue; "
           "Set-Service -Name fdPHost -StartupType Automatic -ErrorAction SilentlyContinue; "
           "Start-Service -Name fdPHost -ErrorAction SilentlyContinue; "
           "Set-Service -Name fdResPub -StartupType Automatic -ErrorAction SilentlyContinue; "
           "Start-Service -Name fdResPub -ErrorAction SilentlyContinue")
        res["log"].append("Network discovery services: started")
    except Exception as e:
        res["log"].append(f"Network discovery services: {e}")
    return res


def setup_main(data_dir):
    """Runs elevated (admin)."""
    res = {"ok": True, "log": [], "changes": []}
    try:
        from .core import Config
        cfg = Config(data_dir)
        link = make_link_ip()
        res["log"].append("Firewall rules for EasyLAN ports: " + ("OK" if firewall_rules() else "failed"))
        ads = [a for a in get_ethernet_adapters() if a["Status"] == "Up"]
        if not ads:
            res["log"].append("No connected Ethernet cable detected.")
        for a in ads:
            name, ips, dhcp = a["Name"], a["Ips"], a["Dhcp"].lower() == "enabled"
            try:
                profile_cmd = (
                    f"$p = Get-NetConnectionProfile -InterfaceIndex {int(a['Index'])} -ErrorAction SilentlyContinue; "
                    f"if ($p -and $p.NetworkCategory -ne 'Private') {{ "
                    f"[pscustomobject]@{{Name='{name.replace(chr(39), chr(39)*2)}';Index={int(a['Index'])};"
                    f"Category=[string]$p.NetworkCategory}} | ConvertTo-Json -Compress "
                    f"; Set-NetConnectionProfile -InterfaceIndex {int(a['Index'])} -NetworkCategory Private }} "
                    f"elseif ($p) {{ [pscustomobject]@{{Name='{name.replace(chr(39), chr(39)*2)}';"
                    f"Index={int(a['Index'])};Category=[string]$p.NetworkCategory}} | ConvertTo-Json -Compress }}"
                )
                profile = ps(profile_cmd)
                if profile:
                    old_profile = json.loads(profile)
                    if old_profile.get("Category", "").lower() != "private":
                        res["changes"].append({
                            "type": "profile",
                            "name": name,
                            "index": int(a["Index"]),
                            "category": old_profile["Category"],
                        })
                        res["log"].append(f"{name}: set network profile to Private.")
                    else:
                        res["log"].append(f"{name}: network profile is already Private.")
            except Exception as e:
                res["log"].append(f"{name}: could not configure the network profile: {e}")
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
        sharing = windows_network_sharing(cfg)
        res["ok"] = res["ok"] and sharing["ok"]
        res["log"].extend(sharing["log"])
    except Exception as e:
        res["ok"] = False
        res["log"].append(f"Error: {e}")
    (Path(data_dir) / "setup_result.json").write_text(json.dumps(res), "utf-8")


def sync_shares_main(data_dir):
    res = {"ok": True, "log": [], "changes": []}
    try:
        from .core import Config
        cfg = Config(data_dir)
        sharing = windows_network_sharing(cfg)
        res["ok"] = sharing["ok"]
        res["log"].extend(sharing["log"])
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
            if c["type"] == "profile":
                category = c.get("category", "Public").replace("'", "''")
                ps(f"Set-NetConnectionProfile -InterfaceIndex {int(c['index'])} -NetworkCategory '{category}'")
                res["log"].append(f"{c['name']}: network profile restored to {category}.")
            elif c["type"] == "added":
                ok, m = netsh("interface", "ipv4", "delete", "address", f"name={c['name']}", f"addr={c['ip']}")
            else:
                ok, m = netsh("interface", "ipv4", "set", "address", f"name={c['name']}", "source=dhcp")
                res["log"].append(f"{c['name']}: restored ({'OK' if ok else m})")
        ps("$d='EasyLAN managed share'; Get-SmbShare -ErrorAction SilentlyContinue | "
           "Where-Object { $_.Description -eq $d } | "
           "ForEach-Object { Remove-SmbShare -Name $_.Name -Force -ErrorAction SilentlyContinue }")
        res["log"].append("EasyLAN Windows Network shares removed.")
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


