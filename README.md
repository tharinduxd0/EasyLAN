<div align="center">

# EasyLAN

**Connect two Windows PCs with one Ethernet cable and transfer files in minutes.**
No IPv4 settings. No sharing wizards. No networking knowledge.

![Platform](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Status](https://img.shields.io/badge/status-beta-orange)

[Quick start](#rocket-quick-start) ·
[How it works](#building_construction-how-it-works) ·
[Troubleshooting](#wrench-troubleshooting) ·
[Security](#lock-security-model)

<img src="assets/screenshot.png" alt="EasyLAN main window: this PC on the left, the other PC on the right, transfers at the bottom" width="860" />

</div>

---

## :book: Overview

Connecting two computers with an RJ45 cable *should* be simple. In practice it means opening adapter
properties, typing IPv4 addresses and subnet masks on both machines, fighting Windows Firewall, switching
the network profile to Private, and enabling file sharing, and even then the other PC often doesn't show up.

**EasyLAN removes all of that.** Run it on both PCs, plug in the cable, and the two computers find each
other, pair with a short code, and let you browse, send and download files and folders.

**Who it's for:** anyone moving large amounts of data between a desktop and a laptop (new PC setup,
backups, photos, game libraries, project folders) who doesn't want to configure a network by hand.

> [!NOTE]
> EasyLAN is in **beta**. The transfer engine has automated tests (see [Testing](#test_tube-testing)).
> The Windows-specific parts (automatic IP preparation, firewall rules, the desktop UI) need
> validation on more hardware, so please [report problems](#grey_question-support) you find.

## :sparkles: Features

- **Automatic connection:** prepares the Ethernet adapter with a link-local (`169.254.x.x`) address,
  so you never edit IPv4 settings.
- **Automatic discovery:** each PC finds the other over the cable. There are no IP addresses to type
  (and a *Connect by IP* fallback if an antivirus blocks discovery).
- **Two-way browsing and transfers:** both PCs can browse the other and send or download files
  **and whole folders**.
- **Large files:** streamed in 1 MB chunks, so multi-GB files don't need to fit in memory.
- **Verified:** every file is checked with SHA-256 after transfer.
- **Resumable:** interrupted transfers retry and continue where they stopped.
- **Live progress:** percentage, speed, time remaining and cancel.
- **Pairing code:** a 6-digit code per PC; every connection must prove it knows the code.
- **You choose what is visible:** share specific folders, or explicitly tick *"browse ALL my drives"*.
- **Built-in diagnostics:** the **Diagnose** button explains *why* the other PC isn't visible
  (cable, adapter, antivirus, or firewall).
- **Reversible:** every network change EasyLAN makes can be undone from the app.
- **Zero dependencies:** one Python file using only the standard library.

## :building_construction: How it works

```mermaid
sequenceDiagram
    participant A as PC A
    participant B as PC B
    A-->>B: UDP broadcast "EasyLAN is here" (port 45454)
    B-->>A: UDP broadcast "EasyLAN is here" (port 45454)
    A->>B: TCP connect (port 45455)
    B->>A: Random challenge
    A->>B: Proof of pairing code + own challenge
    B->>A: Proof of pairing code (mutual check)
    A->>B: list / get / put request
    B-->>A: File data + SHA-256 for verification
```

When you click **Connect automatically** (or accept the prompt), EasyLAN asks Windows for administrator
permission once and prepares each connected Ethernet adapter:

```mermaid
flowchart TD
    S[Ethernet cable detected] --> Q1{"Adapter already has a 169.254.x.x address?"}
    Q1 -- Yes --> L1[Leave unchanged]
    Q1 -- No --> Q2{"DHCP enabled?"}
    Q2 -- "Yes, with a real lease (router or switch)" --> L2[Leave unchanged]
    Q2 -- "Yes, no lease" --> A1["Assign 169.254.x.y / 16 (restorable)"]
    Q2 -- "No, static IP" --> A2["Add 169.254.x.y / 16 next to your existing address"]
    L1 --> F
    L2 --> F
    A1 --> F
    A2 --> F
    F["Add firewall rules for EasyLAN's two ports only"]
```

Windows Firewall is **never** turned off, and the network profile is not changed.

| Port | Protocol | Purpose |
|---|---|---|
| 45454 | UDP | Discovery broadcasts |
| 45455 | TCP | Authentication, browsing, file transfer |

## :rocket: Quick start

### Prerequisites

- Two PCs running **Windows 10 or 11**
- **Python 3.9 or newer** on both ([python.org/downloads](https://www.python.org/downloads/windows/)),
  with **"Add python.exe to PATH"** ticked during installation
- One Ethernet cable (a normal one works; modern adapters auto-detect crossover)

### Run it

1. Copy this folder to **both** PCs (for example on a USB drive).
2. Plug the Ethernet cable into both PCs and wait ~10 seconds for the link lights.
3. On each PC, double-click **`Start-EasyLAN.bat`** (or run `pythonw easylan.py`).
4. If EasyLAN says the network isn't ready, or if the PCs don't see each other, click
   **Connect automatically** on **both** PCs and accept the Windows administrator prompt.
5. Within about 30 seconds, the other PC appears under **Computers found**.

## :computer: Usage

### Pair the two PCs (first time only)

Each PC shows its own **pairing code** in green under the title bar. On PC A, click PC B's name and
enter the code **shown on PC B**. For two-way browsing, repeat in the other direction.
The code is remembered after the first successful connection.

### Send and receive

| I want to... | Do this |
|---|---|
| Send files or folders to the other PC | Select them in **This PC** (left) → **Send >>** |
| Download from the other PC | Open the destination folder in **This PC**, select items in **Other PC** (right) → **<< Get** |
| Stop a transfer | Select it in **Transfers** → **Cancel selected** |
| Go back / jump to the top | **Up** / **Top** above each file list |

Files you **send** arrive in `Downloads\EasyLAN\<sender name>\` on the receiving PC
(changeable in **Sharing...**).

### Choose what the other PC can see

- By default only `%USERPROFILE%\EasyLAN Shared` is visible. Add more via **Sharing... → Add folder**.
- To let the other PC browse everything, tick **"Let the other PC browse ALL my drives"** on the main
  window. It then sees every drive plus Desktop, Documents, Downloads and Pictures shortcuts.

### Data and file locations

| What | Where |
|---|---|
| Settings, pairing codes | `%APPDATA%\EasyLAN\config.json` |
| Log file (send this with bug reports) | `%APPDATA%\EasyLAN\easylan.log` |
| Received files | `%USERPROFILE%\Downloads\EasyLAN\` |

### Undo network changes

Use **Sharing... → Restore original network settings**. EasyLAN also offers to restore them when you
close the app, if it changed anything.

## :lock: Security model

EasyLAN is designed for a **private, point-to-point cable between two PCs you control**.

- **Authentication:** challenge-response using the 6-digit pairing code (HMAC-SHA-256), verified in
  both directions. The code itself is never sent over the wire.
- **Brute-force protection:** 5 wrong codes from one address locks it out for 1 minute.
- **Path safety:** requests are confined to the folders you chose to share; `..` and other escapes are
  rejected (covered by tests).
- **Integrity:** SHA-256 verification of every transferred file.

> [!WARNING]
> **Traffic is not encrypted.** That is acceptable on a direct cable but not on a shared or untrusted
> network. A 6-digit code is also weak against a determined attacker who can watch the cable.
> Do not use EasyLAN over public networks, and treat **"browse ALL my drives"** as giving the other
> PC full read access to your machine.

## :wrench: Troubleshooting

Click **Diagnose** first: it checks the adapter, the cable, your security software and which
computers can see each other.

| Symptom | Likely cause | Fix |
|---|---|---|
| "Ethernet: no cable detected" | Cable, port or disabled adapter | Re-seat both ends, check the port LEDs, enable the adapter in Windows Settings |
| This PC shows **0 computers**, but the other PC *does* see this one (it shows "! can't see you") | **Antivirus firewall blocks incoming traffic** (a very common cause) | Allow UDP 45454 and TCP 45455 in the antivirus firewall, or pause it while transferring, or use **Connect by IP...** |
| Neither PC sees the other | EasyLAN not yet prepared on both | Click **Connect automatically** on **both** PCs; wait ~30 s |
| "Wrong pairing code" | Typed this PC's code instead of the other's | Enter the code shown on the **other** PC |
| "...did not answer (timed out)" | Firewall/antivirus on the other PC | As above |
| The folder I just shared isn't visible | List not refreshed yet | It refreshes every ~5 s; or click **Top** / **Refresh** |
| "Too many wrong codes" | 5 failed attempts | Wait one minute |

### Connect by IP (when discovery is blocked)

On the PC that can't see the other: **Connect by IP...** → enter the address shown at the top of the
**other** PC's window (e.g. `169.254.12.34`) and its pairing code. Outgoing connections are usually not
blocked by antivirus software.

## :file_folder: Project structure

```text
EasyLAN/
├── easylan.py               # The whole application (UI, networking, transfer engine)
├── Start-EasyLAN.bat        # Double-click launcher for Windows
├── Build-EXE-optional.bat   # Builds a single EasyLAN.exe with PyInstaller
├── tests/
│   └── test_core.py         # Scripted tests for the transfer engine
├── assets/
│   └── screenshot.png
└── README.md
```

`easylan.py` is organised in clearly separated layers: configuration → wire protocol → server /
client → discovery → transfer jobs → Windows network setup → tkinter UI.

## :package: Build a standalone EXE (optional)

If you'd rather not install Python on the second PC, build once and copy the result:

```bat
Build-EXE-optional.bat
```

This installs PyInstaller and produces `dist\EasyLAN.exe`. Unsigned executables can trigger
SmartScreen or antivirus warnings, which is expected for self-built programs.

## :test_tube: Testing

```bash
python tests/test_core.py
```

The script starts two EasyLAN servers on `localhost` and verifies: pairing-code authentication, wrong-code
rejection, brute-force lockout, folder browsing, **folder** upload and download of multi-MB files,
resuming a partial download, automatic retry after a corrupted partial upload, and rejection of
path-traversal attempts.

**Not covered by automated tests:** the Windows-specific code (adapter configuration, firewall rules,
administrator elevation) and real-cable behaviour. These are validated manually.

## :compass: Roadmap

- [x] Automatic discovery and pairing
- [x] Two-way file and folder transfer with SHA-256 verification
- [x] Resume after interruption
- [x] Automatic link-local IP preparation and firewall rules (Windows)
- [x] Diagnostics, *Connect by IP*, restore network settings
- [ ] Drag and drop
- [ ] Encrypted transport (TLS)
- [ ] Pause / resume buttons and a transfer queue
- [ ] Signed Windows installer
- [ ] macOS and Linux support

## :handshake: Contributing

Bug reports and pull requests are welcome.

1. Fork the repository and create a branch.
2. Make your change; keep `easylan.py` dependency-free (standard library only).
3. Run `python tests/test_core.py`.
4. Open a pull request describing what changed and how you tested it, including your Windows version if
   the change touches networking.

## :grey_question: Support

Open a GitHub issue and include: your Windows versions on both PCs, whether either has third-party
antivirus, the output of **Diagnose**, and `%APPDATA%\EasyLAN\easylan.log`.

If you find a security vulnerability, please do **not** post details publicly; contact the maintainer
privately first.

## :page_facing_up: License

No license has been selected yet. Until a `LICENSE` file is added to this repository, all rights are
reserved by the author. Add a license (for example MIT or Apache-2.0) before encouraging others to
reuse or redistribute the code.

## :pray: Acknowledgments

Built with the Python standard library only (`tkinter`, `socket`, `hashlib`, `hmac`).