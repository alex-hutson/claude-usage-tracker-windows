# Claude Usage Tracker — Windows

A lightweight Windows system tray app that shows your real-time Claude AI usage at a glance.

![System tray icon showing session and weekly usage bars](screenshot.png)

![Hover tooltip showing Session: 74%, Weekly: 21%, Resets: 17:50](screenshot-hover.png)

## What it shows

The icon displays two colour-coded progress bars:

- **S** — Session usage (5-hour rolling window)
- **W** — Weekly usage (7-day rolling total)

Colours shift green → amber → orange → red as usage increases. Hover over the icon for a full summary: the session reset time and the day, date and time of the weekly reset.

Right-click the icon for a menu with:
- Session %, Weekly %, and Sonnet % readouts
- Refresh Now
- Set Session Key
- Open claude.ai
- Start with Windows toggle
- Quit

## Requirements

- Windows 10 or 11
- **Python from [python.org](https://python.org)** (not the Windows Store version — the Store version blocks system tray access)
- A paid Claude plan: Pro, Max, Team or Enterprise

## Installation

**1. Install Python from python.org**

Download from https://www.python.org/downloads/ and during install make sure to tick **"Add Python to environment variables"** on the Advanced Options screen.

**2. Install dependencies**

Open PowerShell in the project folder and run:

```powershell
python -m pip install pystray pillow requests curl_cffi
```

Or run `install.bat` from the folder.

**3. Start the app**

```powershell
Start-Process -FilePath "C:\Users\<you>\AppData\Local\Programs\Python\Python314\pythonw.exe" -ArgumentList "`"<full path to claude_tray.py>`""
```

Replace `<you>` with your Windows username and `<full path to claude_tray.py>` with the actual path to the script.

On first run, a dialog will prompt you for your session key. If your login belongs to more than one organisation (for example a personal one and a work Team or Enterprise one), it then asks which organisation to track. Pick the one whose usage you want to see.

## Getting your session key

1. Open [https://claude.ai](https://claude.ai) in Chrome or Edge
2. Press **F12** → **Application** tab → **Cookies** → click `https://claude.ai`
3. Find the row called `sessionKey`
4. Double-click its Value cell and copy the full text (starts with `sk-ant-sid01-...`)

Your session key is stored locally at `~/.claude_usage_tracker.json`. It is never sent anywhere except to `claude.ai` directly.

> **Security note:** Treat your session key like a password. Do not share it or commit it to version control.

## Several accounts or organisations

Run one copy per account or organisation, each with its own profile, label and tray icon:

```powershell
pythonw claude_tray.py --profile personal --label "Personal"
pythonw claude_tray.py --profile work --label "Work"
```

Each profile keeps its own settings file (`~/.claude_usage_tracker-<profile>.json`), session key and organisation, gets a coloured border so you can tell the icons apart, and has its own Start with Windows entry. With no `--profile`, the original single-account settings file is used.

If one login belongs to both organisations, both profiles use the same session key, so when it expires, update it in each profile (right-click each icon, then Set Session Key).

## Auto-start with Windows

Right-click the tray icon and select **Start with Windows** to toggle automatic launch on login.

Alternatively, run this PowerShell command once to create a startup shortcut:

```powershell
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Claude Usage Tracker.lnk")
$shortcut.TargetPath = "C:\Users\<you>\AppData\Local\Programs\Python\Python314\pythonw.exe"
$shortcut.Arguments = '"<full path to claude_tray.py>"'
$shortcut.WorkingDirectory = "<folder containing claude_tray.py>"
$shortcut.Description = "Claude Usage Tracker"
$shortcut.Save()
```

## Antivirus note

Some antivirus tools (including Avast) may flag `.bat` files in this folder as a false positive (`IDP.Generic`). This is a known issue with batch files that launch Python scripts. The Python script itself (`claude_tray.py`) is safe to inspect — all source code is visible. Add the folder to your antivirus exclusions if needed.

## How it works

The app calls the Claude API endpoint your browser uses:

```
GET https://claude.ai/api/organizations/{org_id}/usage
```

authenticated with your `sessionKey` cookie. No third-party services are involved.

Usage data refreshes every 60 seconds.

## Inspired by

The [macOS Claude Usage Tracker](https://github.com/hamed-elfayome/Claude-Usage-Tracker) by [@hamed-elfayome](https://github.com/hamed-elfayome).

## Licence

MIT

## Updating your session key

Session keys expire when you log out of claude.ai or after a period of inactivity. When the icon shows an error or stops updating, you need to rotate the key.

The most reliable way is via PowerShell:

```powershell
$cfg = Get-Content "$env:USERPROFILE\.claude_usage_tracker.json" | ConvertFrom-Json
$cfg.session_key = "YOUR_NEW_KEY_HERE"
$cfg | ConvertTo-Json | Set-Content "$env:USERPROFILE\.claude_usage_tracker.json"
```

Then restart the app:

```powershell
Get-Process pythonw | Stop-Process
Start-Process -FilePath "C:\Users\<you>\AppData\Local\Programs\Python\Python314\pythonw.exe" -ArgumentList "`"<full path to claude_tray.py>`""
```

To get a new session key, log out and back in to claude.ai, then follow the cookie steps above.

## Troubleshooting

**Icon appears twice after Windows login**

You may have two startup entries — one `.lnk` shortcut and one `.bat` file. Check with:

```powershell
dir "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup"
```

If you see both `Claude Usage Tracker.lnk` and `claude_usage_tracker.bat`, delete the `.bat`:

```powershell
del "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\claude_usage_tracker.bat"
```

**Icon doesn't appear at all**

Make sure you are using Python from [python.org](https://python.org) and not the Windows Store version. Check with:

```powershell
python -c "import sys; print(sys.executable)"
```

The path should contain `Programs\Python` not `WindowsApps`. If it shows `WindowsApps`, uninstall the Store version and reinstall from python.org with "Add Python to environment variables" ticked.

**Icon shows empty bars or a red "!"**

Hover over the icon to read the reason. Each copy also writes a one-line status file next to its settings file in your user folder: `.claude_usage_tracker.log`, or `.claude_usage_tracker-<profile>.log` for a profile. It shows Claude's latest usage reply (percentages and reset times) or the latest error, and never contains your session key. "Session expired" means you need to paste a new session key (Set Session Key...).

"Blocked by Cloudflare check" means claude.ai's bot protection refused the request. Your key is fine. The tracker uses `curl_cffi` to connect the way Chrome does, which avoids this; if you see it, check `curl_cffi` is installed (`python -m pip install curl_cffi`). Without it the tracker falls back to `requests`, which Cloudflare often blocks.

**"Session: no limit on this plan"**

Some plans have no 5-hour session limit, only a weekly one. Claude then sends no session figures, so the top bar stays empty and the tooltip shows the weekly percentage and its reset date. "Session 0%, no window open" means the plan has a session limit but you have not used Claude since the last window ended.

If you are on an older version and the icon is stuck on empty bars with no "!", update `claude_tray.py`: older versions could stop refreshing silently when Claude's usage data changed shape.

**Avast flags a file as IDP.Generic**

This is a false positive on batch files that launch Python scripts. Add the `claude_usage_tracker` folder to your Avast exclusions list, or simply run the app directly via PowerShell rather than using a `.bat` launcher.

## Creating a desktop shortcut

To create a desktop shortcut for manually launching the app, run this in PowerShell:

```powershell
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut("$env:USERPROFILE\Desktop\Claude Usage Tracker.lnk")
$shortcut.TargetPath = "C:\Users\<you>\AppData\Local\Programs\Python\Python314\pythonw.exe"
$shortcut.Arguments = '"<full path to claude_tray.py>"'
$shortcut.WorkingDirectory = "<folder containing claude_tray.py>"
$shortcut.Description = "Claude Usage Tracker"
$shortcut.Save()
```
