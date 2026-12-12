# Pixoo64 × PS5

The Pixoo64 screen is **off** unless the PS5 is on. While it's on, it shows the game's PSN tile art as a full-screen background with three lines of outlined text, centred vertically:

1. **Title** of the game you're playing
2. **Time** (24-hour)
3. **Play time** in the current game, e.g. `2 HRS 23 MIN`

How it works:
- **PS5 on/off**: the console's local discovery protocol (UDP 9302), checked every 5 s. Rest mode counts as off.
- **Game and art**: your PSN "now playing" presence, checked every 30 s. The play timer starts when a new game appears and survives restarts (`state.json`). On the PS5 home screen it shows "PLAYSTATION 5" and the time since the console turned on.
- **Pixoo**: one frame is sent when the minute changes or the game changes.

## Setup

1. **NPSSO token** (for the game name): sign in at https://www.playstation.com, then open
   https://ca.account.sony.com/api/v1/ssocookie and copy the `npsso` value into `config.json` → `psn_npsso`.
   It lasts about 2 months; when the game name disappears, grab a new one. Treat it like a password.
2. `cp config.example.json config.json`, then set `pixoo_ip` and `ps5_ip` to the devices' IP addresses or local names. Give both a DHCP reservation so they don't change. If `ps5_ip` is blank, it falls back to a broadcast search.
3. On an always-on Mac: `./install.sh`. It creates `.venv`, installs a LaunchAgent (`com.pixoo64.ps5`) that runs at login and restarts if it crashes, and logs to `pixoo_ps5.log` (rotated at 1 MB, three old files kept, so about 4 MB at most). Anything printed outside the logger, such as a crash at startup, goes to `pixoo_ps5.err.log`. Stop it with `launchctl bootout gui/$(id -u)/com.pixoo64.ps5`.

Notes:
- It's a LaunchAgent, so it runs only while a user is logged in, and the Mac shouldn't sleep. With FileVault on, log in after a restart.
- If the log shows the Pixoo or PS5 unreachable, allow Python under System Settings → Privacy & Security → **Local Network**.
- Only run one copy at a time, or two Macs will fight over the Pixoo.

## Config (`config.json`)

| Key | What it does |
| --- | --- |
| `art_brightness` | Background art brightness (0–1), default 0.95 |
| `text_gap` | Pixels between title / time / play time, default 7 |
| `clock_24h` | 24-hour clock, default true |
| `brightness` | Pixoo panel brightness (0–100) |
| `art_source` | `"psn"` (tile art, default) or `"igdb"` (IGDB covers; needs `igdb_client_id` / `igdb_client_secret`) |
| `art_overrides` | Per-game art, e.g. `{"Elden Ring": {"igdb_image": "co4jni", "focus_x": 0.5}}` or `{"url": "..."}` |

Preview a frame without the device: `.venv/bin/python pixoo_ps5.py preview "Game Name" 83` → `preview.png`.
