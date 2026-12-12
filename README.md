# EasyLAN

Windows application for transferring files between two PCs over a direct Ethernet connection.

![Platform](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Status](https://img.shields.io/badge/status-stable-brightgreen)

## Overview

EasyLAN configures a link-local Ethernet connection, discovers the other PC, authenticates the connection with a pairing code, and supports browsing and transferring files and folders.

The application uses Python's standard library and provides a Windows desktop interface.

## Features

- Automatic link-local IPv4 configuration for directly connected Ethernet adapters.
- Automatic peer discovery over UDP.
- Manual connection by IP address.
- Two-way file and folder browsing.
- Drag files and folders between the local and remote panes to send or download them.
- File transfers streamed in 1 MB chunks.
- SHA-256 verification after transfer.
- Retry and resume support for interrupted transfers.
- Pause and resume active or queued transfers while preserving partial-file progress.
- A sequential transfer queue with per-job status, progress, speed, and remaining-time estimates.
- Transfer progress, speed, remaining time, and cancellation.
- Six-digit pairing code with mutual challenge-response authentication.
- Configurable shared folders.
- Windows File Explorer Network sharing for configured folders and optional drives.
- Optional access to all local drives.
- Network diagnostics.
- Restore support for network settings changed by EasyLAN.
- No third-party Python dependencies.

## Architecture

### Connection sequence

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

### Network configuration

When **Connect automatically** is selected, EasyLAN requests administrator permission and prepares the connected Ethernet adapter.

```mermaid
flowchart TD
    S[Ethernet cable detected] --> Q1{"Adapter already has a 169.254.x.x address?"}
    Q1 -- Yes --> L1[Leave unchanged]
    Q1 -- No --> Q2{"DHCP enabled?"}
    Q2 -- "Yes, with a valid lease" --> L2[Leave unchanged]
    Q2 -- "Yes, without a lease" --> A1["Assign 169.254.x.y / 16"]
    Q2 -- "No, static IP" --> A2["Add 169.254.x.y / 16 alongside the existing address"]
    L1 --> F
    L2 --> F
    A1 --> F
    A2 --> F
    F["Add firewall rules for EasyLAN ports"]
```

EasyLAN does not disable Windows Firewall or change the network profile.

| Port | Protocol | Purpose |
|---|---|---|
| 45454 | UDP | Peer discovery |
| 45455 | TCP | Authentication, browsing, and file transfer |

## Requirements

- Two PCs running Windows 10 or Windows 11.
- Python 3.9 or newer on both PCs.
- An Ethernet cable.
- Python added to `PATH` during installation.

Python for Windows: https://www.python.org/downloads/windows/

## Installation and launch

### Windows executable

Download `EasyLAN-v1.2.0-Windows-x64.exe` from the [GitHub Releases page](https://github.com/tharinduxd0/EasyLAN/releases). Double-click the executable to launch EasyLAN; no Python installation or manual dependency setup is required.

Windows SmartScreen or antivirus software may warn about an unsigned executable. Verify the downloaded file by matching the SHA-256 checksum published with the release before running it.

1. Copy the project folder to both PCs.
2. Connect the PCs using an Ethernet cable.
3. Run `Start-EasyLAN.bat` on each PC, or launch the application with:

   ```bat
   pythonw easylan.py
   ```

4. If the Ethernet connection is not configured, select **Connect automatically** on both PCs and approve the administrator prompts.
5. The peer should appear under **Computers found** after discovery completes.

## Usage

### Pairing

Each PC displays its own pairing code. Select the other PC and enter the code displayed on that PC.

For two-way browsing, complete pairing in both directions. The pairing code is saved after a successful connection.

### File transfers

Drag selected files or folders from **This PC** to **Other PC** to send them to the other computer. They are saved in that computer's configured download destination.

Drag selected remote items from **Other PC** to **This PC** to download them. Dropping on a local folder downloads there; dropping on a file or blank space uses the currently open local folder. If the local pane is at its root, downloads use the configured EasyLAN download destination unless you drop directly on a drive.

You can also use the **Send >>** and **<< Get** buttons as before. Use Ctrl-click or Shift-click to select multiple items before dragging.

Every send or download is added to the **Transfer queue** and runs in FIFO order, one transfer at a time. Select one or more queue rows and use **Pause**, **Resume**, or **Cancel selected**. An active transfer pauses at a safe chunk boundary; resuming continues from its local or remote partial file rather than restarting completed bytes. A queued item can be paused; the scheduler may run later, unpaused items while it waits. Pausing the active item keeps the single transfer slot occupied until it is resumed or cancelled.

Queue statuses include **Waiting**, **Transferring**, **Paused**, **Completed**, **Failed**, **Cancelling**, and **Cancelled**. The queue is held in memory for the current application session and is not restored after restarting EasyLAN. Partial data from interrupted transfers may be reused by starting the same transfer again.

| Operation | Action |
|---|---|
| Send files or folders | Select items in **This PC** and select **Send >>** |
| Download files or folders | Open the destination in **This PC**, select items in **Other PC**, and select **<< Get** |
| Pause or resume queued work | Select one or more eligible queue rows and select **Pause** or **Resume** |
| Cancel queued or active work | Select queue rows and select **Cancel selected** |
| Navigate to the parent folder | Select **Up** |
| Navigate to the root folder | Select **Top** |

Received files are saved to:

```text
%USERPROFILE%\Downloads\EasyLAN\<sender name>\
```

The destination can be changed in **Sharing...**.

### Shared folders

The default shared directory is:

```text
%USERPROFILE%\EasyLAN Shared
```

Additional folders can be added through **Sharing... → Add folder**.

The **Let the other PC browse ALL my drives** option grants access to all local drives and the Desktop, Documents, Downloads, and Pictures directories.

### Windows File Explorer Network

Selecting **Connect automatically** also prepares Windows network discovery and creates SMB shares for the folders selected in **Sharing**. The shares appear in File Explorer under **Network** and can be opened directly with `\\ComputerName\ShareName`.

Windows Network sharing can be disabled in **Sharing & settings** with **Show shared folders in Windows File Explorer Network**. When **Let the other PC browse ALL my drives** is enabled, EasyLAN also creates Windows shares for each connected drive.

Changing shared folders, the Windows sharing option, or full-drive access requires administrator approval in the Windows permission prompt.

### Application data

| Data | Location |
|---|---|
| Settings and pairing codes | `%APPDATA%\EasyLAN\config.json` |
| Application log | `%APPDATA%\EasyLAN\easylan.log` |
| Received files | `%USERPROFILE%\Downloads\EasyLAN\` |

### Restore network settings

Use **Sharing... → Restore original network settings** to restore the network configuration saved by EasyLAN.

The application can also offer to restore the settings when it closes.

## Security

EasyLAN is intended for direct Ethernet connections between PCs controlled by the user.

- **Authentication:** Mutual challenge-response authentication using the six-digit pairing code and HMAC-SHA-256. The pairing code is not transmitted.
- **Brute-force protection:** Five failed pairing attempts from one address result in a one-minute lockout.
- **Path validation:** File operations are restricted to configured shared directories. Path traversal attempts are rejected.
- **Integrity:** Transferred files are verified using SHA-256.

**Transfers are not encrypted.** Use EasyLAN only on a direct, trusted connection. Do not use it on public or shared networks. Enabling access to all drives grants the connected PC read access to those locations.

## Troubleshooting

Run **Diagnose** to check the Ethernet adapter, cable connection, security software, firewall configuration, and peer visibility.

| Symptom | Possible cause | Resolution |
|---|---|---|
| `Ethernet: no cable detected` | Cable disconnected, port issue, or disabled adapter | Check both cable connections, port LEDs, and adapter status in Windows Settings. |
| This PC shows zero computers, but the other PC can see it | Incoming traffic blocked by antivirus firewall | Allow UDP 45454 and TCP 45455 in the antivirus firewall, or use **Connect by IP...**. |
| Neither PC detects the other | Network setup has not completed on both PCs | Select **Connect automatically** on both PCs and wait for discovery. |
| `Wrong pairing code` | The code for the local PC was entered | Enter the code displayed on the remote PC. |
| Connection timed out | Firewall or antivirus blocks the connection | Check the firewall configuration on the remote PC. |
| A shared folder is not visible | The file list has not refreshed | Wait for the refresh interval or select **Top** / **Refresh**. |
| `Too many wrong codes` | Pairing lockout triggered | Wait one minute before retrying. |

### Connect by IP

If discovery is blocked, select **Connect by IP...** on the PC initiating the connection. Enter the IP address displayed in the other PC's EasyLAN window and that PC's pairing code.

## Project structure

```text
EasyLAN/
├── easylan.py               # Compatibility launcher
├── easylan_app/
│   ├── __init__.py          # Application package
│   ├── __main__.py          # Package entry point
│   ├── core.py              # Configuration, protocol, and filesystem helpers
│   ├── gui.py               # Tkinter user interface
│   ├── main.py              # Application and setup command dispatch
│   ├── network.py           # Peer discovery and client/server connections
│   ├── transfers.py         # Transfer jobs and resumable file operations
│   └── windows.py           # Windows network setup and diagnostics
├── tests/
│   ├── __init__.py
│   ├── test_core.py         # Core and transfer tests
│   ├── test_main.py         # Application entry-point tests
│   ├── test_gui.py          # File browser interaction tests
│   └── test_transfers.py    # Pause/resume and queue integration tests
├── Build-EXE-optional.bat   # Optional PyInstaller build
├── Start-EasyLAN.bat        # Windows launcher
└── README.md
```

The `easylan_app` package separates configuration and protocol helpers, networking, transfers, Windows network management, and the Tkinter interface. The root `easylan.py` script remains as a compatibility launcher.

## Build standalone executable

Run:

```bat
Build-EXE-optional.bat
```

The script installs PyInstaller and builds:

```text
dist\EasyLAN-v1.2.0-Windows-x64.exe
```

Unsigned executables may trigger Windows SmartScreen or antivirus warnings.

## Tests

Run:

```bash
python -m unittest discover -s tests -v
```

The suite covers configuration persistence, application command dispatch, drag/drop routing, queue ordering and failure recovery, cancellation and repeated pause/resume actions, plus real loopback-server uploads and downloads paused mid-file and verified after resume. It does not simulate physical mouse input, Windows adapter configuration, firewall rules, administrator elevation, or physical Ethernet connections.

## Roadmap

- [x] Automatic discovery and pairing
- [x] Two-way file and folder transfer with SHA-256 verification
- [x] Resume after interruption
- [x] Automatic link-local IP configuration and firewall rules
- [x] Diagnostics and manual IP connection
- [x] Restore network settings
- [x] Drag and drop between the local and remote file panes
- [x] Pause and resume controls
- [x] Sequential transfer queue
- [ ] Encrypted transport (TLS)
- [ ] Signed Windows installer
- [ ] macOS and Linux support

## Contributing

1. Fork the repository and create a branch.
2. Make the changes. Keep `easylan.py` dependency-free.
3. Run the test suite:

   ```bash
   python -m unittest discover -s tests -v
   ```

4. Open a pull request with a summary of the changes and test results. Include the Windows version for changes involving networking.

## Support

Report bugs through GitHub Issues. Include:

- Windows versions on both PCs.
- Whether either PC uses third-party antivirus software.
- The output from **Diagnose**.
- `%APPDATA%\EasyLAN\easylan.log`.

Report security vulnerabilities privately rather than posting exploit details publicly.

## License

No license file is currently included. All rights are reserved by the author unless a license is added to the repository.

## Acknowledgments

EasyLAN uses Python standard-library modules, including `tkinter`, `socket`, `hashlib`, and `hmac`.
