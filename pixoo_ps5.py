#!/usr/bin/env python3
"""Pixoo64 PS5 companion.

Screen stays OFF while the PS5 is off / in rest mode. When the PS5 is on it shows:
  - the current time (big)
  - how long you've been playing the current game
  - the game's name, over a dimmed copy of the game's icon

Power state comes from the PS5's local discovery protocol (UDP 9302).
The game title comes from your PlayStation Network presence (needs an NPSSO token).
"""
from __future__ import annotations

import base64
import io
import json
import logging
import logging.handlers
import socket
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageEnhance

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
STATE_PATH = HERE / "state.json"

log = logging.getLogger("pixoo_ps5")

# ---------------------------------------------------------------------------
# Tiny 3x5 pixel font (variable width) so text is crisp on a 64x64 panel.
# ---------------------------------------------------------------------------
_G = {
    "A": [".#.", "#.#", "###", "#.#", "#.#"], "B": ["##.", "#.#", "##.", "#.#", "##."],
    "C": [".##", "#..", "#..", "#..", ".##"], "D": ["##.", "#.#", "#.#", "#.#", "##."],
    "E": ["###", "#..", "##.", "#..", "###"], "F": ["###", "#..", "##.", "#..", "#.."],
    "G": [".##", "#..", "#.#", "#.#", ".##"], "H": ["#.#", "#.#", "###", "#.#", "#.#"],
    "I": ["###", ".#.", ".#.", ".#.", "###"], "J": ["..#", "..#", "..#", "#.#", ".#."],
    "K": ["#.#", "#.#", "##.", "#.#", "#.#"], "L": ["#..", "#..", "#..", "#..", "###"],
    "M": ["#...#", "##.##", "#.#.#", "#...#", "#...#"], "N": ["#..#", "##.#", "#.##", "#..#", "#..#"],
    "O": [".#.", "#.#", "#.#", "#.#", ".#."], "P": ["##.", "#.#", "##.", "#..", "#.."],
    "Q": [".#.", "#.#", "#.#", "##.", ".##"], "R": ["##.", "#.#", "##.", "#.#", "#.#"],
    "S": [".##", "#..", ".#.", "..#", "##."], "T": ["###", ".#.", ".#.", ".#.", ".#."],
    "U": ["#.#", "#.#", "#.#", "#.#", "###"], "V": ["#.#", "#.#", "#.#", "#.#", ".#."],
    "W": ["#...#", "#...#", "#.#.#", "##.##", "#...#"], "X": ["#.#", "#.#", ".#.", "#.#", "#.#"],
    "Y": ["#.#", "#.#", ".#.", ".#.", ".#."], "Z": ["###", "..#", ".#.", "#..", "###"],
    "0": ["###", "#.#", "#.#", "#.#", "###"], "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["##.", "..#", ".#.", "#..", "###"], "3": ["##.", "..#", ".#.", "..#", "##."],
    "4": ["#.#", "#.#", "###", "..#", "..#"], "5": ["###", "#..", "##.", "..#", "##."],
    "6": [".##", "#..", "###", "#.#", "###"], "7": ["###", "..#", ".#.", ".#.", ".#."],
    "8": ["###", "#.#", "###", "#.#", "###"], "9": ["###", "#.#", "###", "..#", "##."],
    ":": [".", "#", ".", "#", "."], ".": [".", ".", ".", ".", "#"],
    ",": [".", ".", ".", "#", "#"], "'": ["#", "#", ".", ".", "."],
    "!": ["#", "#", "#", ".", "#"], "-": ["...", "...", "###", "...", "..."],
    "&": [".#.", "#.#", ".#.", "#.#", ".##"], "?": ["##.", "..#", ".#.", "...", ".#."],
    "/": ["..#", "..#", ".#.", "#..", "#.."], "+": ["...", ".#.", "###", ".#.", "..."],
    "(": [".#", "#.", "#.", "#.", ".#"], ")": ["#.", ".#", ".#", ".#", "#."],
    " ": ["..", "..", "..", "..", ".."],
}


def clean_text(s: str) -> str:
    s = s.replace("™", "").replace("®", "").replace("’", "'").replace("–", "-").replace("—", "-")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return "".join(c if c.upper() in _G else " " for c in s.upper()).strip()


def text_width(s: str, scale: int = 1, gap: int | None = None) -> int:
    if not s:
        return 0
    gap = scale if gap is None else gap
    return sum(len(_G[c][0]) * scale + gap for c in s) - gap


def draw_text(img: Image.Image, x: int, y: int, s: str, color, scale: int = 1, shadow=False, gap: int | None = None):
    px = img.load()
    w, h = img.size

    def plot(cx, cy, col):
        for dx in range(scale):
            for dy in range(scale):
                xx, yy = cx + dx, cy + dy
                if 0 <= xx < w and 0 <= yy < h:
                    px[xx, yy] = col

    gap = scale if gap is None else gap
    passes = [((1, 1), (0, 0, 0)), ((0, 0), color)] if shadow else [((0, 0), color)]
    for (ox, oy), col in passes:
        cx = x
        for c in s:
            g = _G[c]
            for ry, row in enumerate(g):
                for rx, bit in enumerate(row):
                    if bit == "#":
                        plot(cx + rx * scale + ox, y + ry * scale + oy, col)
            cx += len(g[0]) * scale + gap


def bold_width(s: str) -> int:
    """Width of title text: glyphs separated by 2px so each keeps its own outline."""
    return sum(len(_G[c][0]) + 2 for c in s) - 2 if s else 0


def draw_outlined(img: Image.Image, x: int, y: int, s: str, fill, outline, scale: int = 1, gap: int | None = None):
    """Text with a 1px outline all round, LED-sign style, so it reads over busy art."""
    from PIL import ImageFilter
    mask = Image.new("L", img.size, 0)
    draw_text(mask, x, y, s, 255, scale=scale, gap=gap)
    ring = mask.filter(ImageFilter.MaxFilter(3))
    img.paste(Image.new("RGB", img.size, outline), (0, 0), ring)
    img.paste(Image.new("RGB", img.size, fill), (0, 0), mask)


def wrap(s: str, max_w: int, max_lines: int, measure=None) -> list[str]:
    text_width = measure or globals()["text_width"]
    lines, cur = [], ""
    for word in s.split():
        while text_width(word) > max_w:  # hard-split very long words
            cut = len(word)
            while text_width(word[:cut]) > max_w:
                cut -= 1
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:cut])
            word = word[cut:]
        cand = f"{cur} {word}".strip()
        if text_width(cand) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and text_width(last + "..") > max_w:
            last = last[:-1].rstrip()
        lines[-1] = last + ".."
    return lines


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
_art_cache: dict[str, Image.Image | None] = {}


def fetch_art(url: str | None) -> Image.Image | None:
    """Download artwork (any aspect ratio), cached by URL."""
    if not url:
        return None
    if url not in _art_cache:
        try:
            r = requests.get(url, timeout=15)
            r.raise_for_status()
            im = Image.open(io.BytesIO(r.content)).convert("RGB")
            im.thumbnail((720, 720), Image.LANCZOS)
            # LEDs wash out colour; a touch of saturation keeps small art punchy.
            _art_cache[url] = ImageEnhance.Color(im).enhance(1.15)
        except Exception as e:  # noqa: BLE001
            log.warning("art fetch failed: %s", e)
            _art_cache[url] = None
    return _art_cache[url]


def fit_art(im: Image.Image, w: int, h: int, focus_x: float = 0.5, focus_y: float = 0.5) -> Image.Image:
    """Crop to the w:h aspect ratio around a focus point, then shrink to w x h."""
    target = w / h
    if im.width / im.height > target:  # too wide -> trim sides
        cw, ch = round(im.height * target), im.height
    else:  # too tall -> trim top/bottom
        cw, ch = im.width, round(im.width / target)
    left = min(max(0, round(focus_x * im.width - cw / 2)), im.width - cw)
    top = min(max(0, round(focus_y * im.height - ch / 2)), im.height - ch)
    return im.crop((left, top, left + cw, top + ch)).resize((w, h), Image.LANCZOS)


def fmt_clock(now: datetime, use_24h: bool) -> str:
    if use_24h:
        return now.strftime("%H:%M")
    h = now.hour % 12 or 12
    return f"{h}:{now.minute:02d}"


def elapsed_parts(seconds: float) -> list[tuple[str, str]]:
    """-> [("2", "HRS"), ("23", "MIN")] style (number, unit) pairs."""
    m = int(seconds // 60)
    h, m = divmod(m, 60)
    parts = []
    if h:
        parts.append((str(h), "HR" if h == 1 else "HRS"))
    parts.append((str(m), "MIN"))
    return parts


def fmt_elapsed(seconds: float) -> str:
    return " ".join(f"{n} {u}" for n, u in elapsed_parts(seconds))


def dominant_hue(art: Image.Image | None) -> float:
    """Hue (0-1) of the most common reasonably colourful colour in the art."""
    import colorsys
    if art is None:
        return 0.62  # soft blue
    q = art.resize((48, 48)).quantize(colors=12).convert("RGB")
    best, best_score = 0.62, -1.0
    for count, (r, g, b) in q.getcolors(48 * 48) or []:
        h, l, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if l < 0.15 or l > 0.85 or sat < 0.2:
            continue
        score = count * sat * sat
        if score > best_score:
            best, best_score = h, score
    return best


def hls(h: float, l: float, s: float) -> tuple[int, int, int]:
    import colorsys
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return int(r * 255), int(g * 255), int(b * 255)


def render(now: datetime, elapsed_s: float, title: str, art: Image.Image | None, cfg: dict,
           focus: tuple[float, float] = (0.5, 0.5)) -> Image.Image:
    hue = dominant_hue(art)
    if art is not None:
        img = fit_art(art, 64, 64, *focus)
        img = ImageEnhance.Brightness(img).enhance(cfg.get("art_brightness", 0.75))
    else:
        img = Image.new("RGB", (64, 64), hls(hue, 0.35, 0.8))

    dark = hls(hue, 0.12, 0.9)  # outline: deep shade of the art's main colour
    white = (255, 255, 255)
    accent = hls(hue, 0.85, 1.0)

    lines = wrap(clean_text(title) or "PLAYSTATION 5", 62, 3, measure=bold_width)
    clock = fmt_clock(now, cfg.get("clock_24h", True))
    parts = elapsed_parts(elapsed_s)

    title_h = len(lines) * 8 - 3          # 5px glyphs, 3px between lines
    clock_h, play_h = 15, 10
    # Shrink the gaps if a long (3-line) title needs the room.
    gap = min(cfg.get("text_gap", 7), (60 - title_h - clock_h - play_h) // 2)
    # Centre the whole TITLE / TIME / PLAY TIME stack vertically.
    y = max(2, (64 - (title_h + clock_h + play_h + 2 * gap)) // 2)

    # TITLE
    for line in lines:
        draw_outlined(img, (64 - bold_width(line)) // 2, y, line, white, dark, gap=2)
        y += 8
    y += gap - 3

    # TIME (big)
    cw = text_width(clock, 3, gap=2)
    if cw > 62:
        cw = text_width(clock, 3, gap=1)
        draw_outlined(img, (64 - cw) // 2, y, clock, white, dark, scale=3, gap=1)
    else:
        draw_outlined(img, (64 - cw) // 2, y, clock, white, dark, scale=3, gap=2)
    y += clock_h + gap

    # PLAY TIME: big numbers, small units, e.g. "2 HRS 23 MIN"
    total = sum(text_width(n, 2, gap=1) + 2 + text_width(u) for n, u in parts) + 4 * (len(parts) - 1)
    x = (64 - total) // 2
    for n, u in parts:
        draw_outlined(img, x, y, n, accent, dark, scale=2, gap=1)
        x += text_width(n, 2, gap=1) + 2
        draw_outlined(img, x, y + 5, u, accent, dark)
        x += text_width(u) + 4
    return img


# ---------------------------------------------------------------------------
# Pixoo64 local HTTP API
# ---------------------------------------------------------------------------
class Pixoo:
    def __init__(self, ip: str, brightness: int | None):
        self.url = f"http://{ip}/post"
        self.brightness = brightness
        self.screen_on: bool | None = None
        self.last_frame: bytes | None = None
        self.pic_id: int | None = None

    def _post(self, payload: dict) -> dict:
        r = requests.post(self.url, json=payload, timeout=5)
        r.raise_for_status()
        data = r.json()
        if data.get("error_code", 0) != 0:
            raise RuntimeError(f"Pixoo error: {data}")
        return data

    def set_screen(self, on: bool):
        if self.screen_on == on:
            return
        self._post({"Command": "Channel/OnOffScreen", "OnOff": 1 if on else 0})
        if on and self.brightness is not None:
            self._post({"Command": "Channel/SetBrightness", "Brightness": self.brightness})
        self.screen_on = on
        if not on:
            self.last_frame = None
        log.info("Pixoo screen %s", "ON" if on else "OFF")

    def show(self, img: Image.Image):
        raw = img.convert("RGB").tobytes()
        if raw == self.last_frame:
            return
        # The Pixoo misbehaves if PicID grows forever, so reset the counter now and then.
        if self.pic_id is None or self.pic_id >= 30:
            self._post({"Command": "Draw/ResetHttpGifId"})
            self.pic_id = 0
        self.pic_id += 1
        self._post({
            "Command": "Draw/SendHttpGif", "PicNum": 1, "PicWidth": 64, "PicOffset": 0,
            "PicID": self.pic_id, "PicSpeed": 1000, "PicData": base64.b64encode(raw).decode(),
        })
        self.last_frame = raw


# ---------------------------------------------------------------------------
# PS5 power state via Device Discovery Protocol
# ---------------------------------------------------------------------------
DDP_PROBE = b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n"


def ps5_status(ip: str | None, timeout: float = 2.0) -> str:
    """Returns 'on', 'standby' or 'off' (no answer)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        if ip:
            s.sendto(DDP_PROBE, (ip, 9302))
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(DDP_PROBE, ("255.255.255.255", 9302))
        while True:
            data, _ = s.recvfrom(2048)
            text = data.decode(errors="replace")
            if "host-type:PS5" not in text:
                continue
            first = text.splitlines()[0]
            if " 200 " in first:
                return "on"
            if " 620 " in first:
                return "standby"
            return "off"
    except (socket.timeout, OSError):
        return "off"
    finally:
        s.close()


# ---------------------------------------------------------------------------
# PSN presence (what game is running)
# ---------------------------------------------------------------------------
class PSN:
    def __init__(self, npsso: str):
        from psnawp_api import PSNAWP  # imported lazily so the script runs without it

        self.api = PSNAWP(npsso)
        me = self.api.me()
        self.user = self.api.user(account_id=me.account_id)
        log.info("PSN signed in as %s", me.online_id)

    def now_playing(self) -> tuple[str | None, str | None]:
        """Returns (title, icon_url) or (None, None) if no game is running."""
        p = self.user.get_presence().get("basicPresence", {})
        games = p.get("gameTitleInfoList") or []
        if not games:
            return None, None
        g = next((g for g in games if g.get("launchPlatform", "").upper() == "PS5"), games[0])
        return g.get("titleName"), g.get("conceptIconUrl") or g.get("npTitleIconUrl")


# ---------------------------------------------------------------------------
# Artwork: per-game overrides -> IGDB cover -> PSN tile
# ---------------------------------------------------------------------------
IGDB_CACHE_PATH = HERE / "igdb_cache.json"
IGDB_IMG = "https://images.igdb.com/igdb/image/upload/t_720p/{}.jpg"


class IGDB:
    def __init__(self, client_id: str, client_secret: str):
        self.client_id, self.client_secret = client_id, client_secret
        self.token, self.token_expires = None, 0.0
        try:
            self.cache = json.loads(IGDB_CACHE_PATH.read_text())
        except Exception:  # noqa: BLE001
            self.cache = {}

    def _query(self, endpoint: str, body: str) -> list:
        if not self.token or time.time() > self.token_expires:
            r = requests.post("https://id.twitch.tv/oauth2/token", timeout=15, params={
                "client_id": self.client_id, "client_secret": self.client_secret,
                "grant_type": "client_credentials"})
            r.raise_for_status()
            data = r.json()
            self.token, self.token_expires = data["access_token"], time.time() + data["expires_in"] - 3600
        r = requests.post(f"https://api.igdb.com/v4/{endpoint}", data=body, timeout=15, headers={
            "Client-ID": self.client_id, "Authorization": f"Bearer {self.token}"})
        r.raise_for_status()
        return r.json()

    def cover_id(self, title: str) -> str | None:
        if title in self.cache:
            return self.cache[title]
        name = title.replace("™", "").replace("®", "").replace('"', "").strip()
        games = self._query("games", f'search "{name}"; fields name,cover.image_id; where cover != null; limit 10;')
        norm = lambda t: "".join(c for c in t.lower() if c.isalnum())
        g = next((g for g in games if norm(g["name"]) == norm(name)), games[0] if games else None)
        image_id = g["cover"]["image_id"] if g else None
        log.info("IGDB cover for %s: %s (%s)", title, image_id, g["name"] if g else "no match")
        self.cache[title] = image_id
        IGDB_CACHE_PATH.write_text(json.dumps(self.cache, indent=2))
        return image_id


def resolve_art(title: str | None, psn_icon: str | None, cfg: dict, igdb: IGDB | None) -> dict:
    """Returns {"url", "focus_x", "focus_y"} for the game's artwork."""
    if not title:
        return {"url": None}
    ov = (cfg.get("art_overrides") or {}).get(title)
    if isinstance(ov, str):
        ov = {"igdb_image": ov}
    if ov:
        url = ov.get("url") or IGDB_IMG.format(ov["igdb_image"])
        return {"url": url, "focus_x": ov.get("focus_x", 0.5), "focus_y": ov.get("focus_y", 0.5)}
    if igdb and cfg.get("art_source", "psn") == "igdb":
        try:
            cid = igdb.cover_id(title)
            if cid:
                return {"url": IGDB_IMG.format(cid)}
        except Exception as e:  # noqa: BLE001
            log.warning("IGDB lookup failed: %s", e)
    return {"url": psn_icon}


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:  # noqa: BLE001
        return {}


def save_state(state: dict):
    STATE_PATH.write_text(json.dumps(state))


LOG_PATH = HERE / "pixoo_ps5.log"
LOG_MAX_BYTES = 1_000_000   # rotate at ~1 MB
LOG_BACKUPS = 3             # keep pixoo_ps5.log.1 .. .3, so at most ~4 MB in all


def setup_logging():
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS)
    ]
    if sys.stderr.isatty():  # running by hand: also echo to the terminal
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def main():
    setup_logging()
    cfg = json.loads(CONFIG_PATH.read_text())
    pixoo = Pixoo(cfg["pixoo_ip"], cfg.get("brightness"))
    ps5_ip = cfg.get("ps5_ip") or None
    poll_s = cfg.get("ps5_poll_seconds", 5)
    psn_poll_s = cfg.get("psn_poll_seconds", 30)
    # If the same game reappears within this many seconds, keep its original play timer.
    resume_s = cfg.get("resume_grace_seconds", 600)

    psn: PSN | None = None
    npsso = (cfg.get("psn_npsso") or "").strip()
    psn_retry_at = 0.0

    igdb = IGDB(cfg["igdb_client_id"], cfg["igdb_client_secret"]) if cfg.get("igdb_client_id") else None

    state = load_state()  # {"on_since", "title", "title_since", "icon", "art"}
    misses = 0
    last_psn = 0.0

    while True:
        loop_start = time.time()
        try:
            status = ps5_status(ps5_ip)
            # A missing reply can be a dropped packet; need 3 in a row to count as off.
            if status == "off":
                misses += 1
                is_on = misses < 3 and bool(state.get("on_since"))
            else:
                misses = 0
                is_on = status == "on"

            if not is_on:
                if state.get("on_since"):
                    log.info("PS5 is %s", status)
                    state = {}
                    save_state(state)
                pixoo.set_screen(False)
            else:
                now = time.time()
                if not state.get("on_since"):
                    log.info("PS5 is on")
                    state = {"on_since": now, "title": None, "title_since": now, "icon": None}
                    last_psn = 0.0

                if npsso and psn is None and now >= psn_retry_at:
                    try:
                        psn = PSN(npsso)
                    except Exception as e:  # noqa: BLE001
                        log.error("PSN login failed (is the NPSSO token valid?): %s", e)
                        psn_retry_at = now + 600

                if psn and now - last_psn >= psn_poll_s:
                    last_psn = now
                    try:
                        title, icon = psn.now_playing()
                        if title != state.get("title"):
                            log.info("Now playing: %s", title or "(nothing)")
                            since = now
                            if state.get("title"):
                                # Remember the game that just ended so a brief PSN blip can resume it.
                                state["prev"] = {"title": state["title"], "since": state["title_since"], "ended": now}
                            prev = state.get("prev") or {}
                            if title and title == prev.get("title") and now - prev["ended"] <= resume_s:
                                since = prev["since"]
                                log.info("Resumed timer for %s (gap %ds)", title, now - prev["ended"])
                            state["title"], state["icon"], state["title_since"] = title, icon, since
                            state["art"] = resolve_art(title, icon, cfg, igdb)
                        save_state(state)
                    except Exception as e:  # noqa: BLE001
                        log.warning("PSN presence failed: %s", e)

                title = state.get("title")
                if title and "art" not in state:
                    state["art"] = resolve_art(title, state.get("icon"), cfg, igdb)
                    save_state(state)
                art = state.get("art") or {}
                since = state["title_since"] if title else state["on_since"]
                img = render(datetime.now(), now - since, title or "", fetch_art(art.get("url")), cfg,
                             (art.get("focus_x", 0.5), art.get("focus_y", 0.5)))
                pixoo.set_screen(True)
                pixoo.show(img)
        except requests.RequestException as e:
            log.warning("Pixoo request failed: %s", e)
            pixoo.screen_on = None
            pixoo.last_frame = None
            pixoo.pic_id = None
        except Exception:  # noqa: BLE001
            log.exception("loop error")

        time.sleep(max(0.5, poll_s - (time.time() - loop_start)))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "preview":
        # python pixoo_ps5.py preview "Game Name" [minutes] -> preview.png (8x zoom), art resolved like the service
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        cfg = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
        name = sys.argv[2] if len(sys.argv) > 2 else "Astro Bot"
        mins = float(sys.argv[3]) if len(sys.argv) > 3 else 83
        igdb = IGDB(cfg["igdb_client_id"], cfg["igdb_client_secret"]) if cfg.get("igdb_client_id") else None
        art = resolve_art(name, None, cfg, igdb)
        im = render(datetime.now(), mins * 60, name, fetch_art(art.get("url")), cfg,
                    (art.get("focus_x", 0.5), art.get("focus_y", 0.5)))
        im.resize((512, 512), Image.NEAREST).save(HERE / "preview.png")
        print("wrote preview.png")
    else:
        main()
