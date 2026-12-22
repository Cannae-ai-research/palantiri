"""The user's own default apps (sent by the Mac app at launch).

Palantiri uses what the user uses: links open in their default browser, and
"the browser" means that browser, never another one they did not name.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

BROWSERS = ("Safari", "Google Chrome", "Chrome", "Firefox", "Arc", "Brave Browser", "Brave", "Microsoft Edge",
            "Edge", "Opera", "Vivaldi", "Orion", "Chromium", "Zen", "Zen Browser", "DuckDuckGo", "Dia")
_OPEN = re.compile(r'^\s*open\s+"([^"]+)"\s*$', re.IGNORECASE)


def default_browser() -> str:
    return (os.environ.get("PALANTIRI_DEFAULT_BROWSER") or "").strip()


def default_mail() -> str:
    return (os.environ.get("PALANTIRI_DEFAULT_MAIL") or "").strip()


def prompt_note() -> str:
    """A line for model prompts naming the user's default apps ('' if unknown)."""
    parts = []
    if b := default_browser():
        parts.append(f'The user\'s browser is {b}: for anything on the web use open "https://..." (it opens in {b}), '
                     f'and when you need a browser window, open "{b}". Never open another browser unless the user '
                     f"names it.")
    if m := default_mail():
        parts.append(f'The user\'s mail app is {m}; open "{m}" for email.')
    return " ".join(parts)


def _is_browser(name: str) -> bool:
    n = name.strip().lower().removesuffix(".app")
    return any(n == b.lower() for b in BROWSERS)


def use_default_apps(lines: list[str], said: str = "") -> list[str]:
    """`open "<some browser>"` becomes the user's own browser, unless they named that one."""
    browser = default_browser()
    if not browser:
        return lines
    heard = said.lower()
    out = []
    for line in lines:
        m = _OPEN.match(line)
        if m and _is_browser(m.group(1)) and m.group(1).strip().lower() != browser.lower():
            asked = m.group(1).strip().lower()
            if not asked or asked.split()[-1] not in heard:
                line = f'open "{browser}"'
        out.append(line)
    return out


#: Well-known sites people name as if they were apps: opened on the web when no app has the name.
SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com", "youtube music": "https://music.youtube.com",
    "google": "https://www.google.com", "gmail": "https://mail.google.com", "google mail": "https://mail.google.com",
    "google maps": "https://maps.google.com", "google drive": "https://drive.google.com",
    "google docs": "https://docs.google.com", "google sheets": "https://sheets.google.com",
    "google calendar": "https://calendar.google.com", "google translate": "https://translate.google.com",
    "netflix": "https://www.netflix.com", "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com", "twitter": "https://x.com", "x": "https://x.com",
    "reddit": "https://www.reddit.com", "wikipedia": "https://www.wikipedia.org", "amazon": "https://www.amazon.com",
    "github": "https://github.com", "linkedin": "https://www.linkedin.com", "chatgpt": "https://chatgpt.com",
    "twitch": "https://www.twitch.tv", "tiktok": "https://www.tiktok.com", "outlook": "https://outlook.live.com",
    "spotify": "https://open.spotify.com", "whatsapp": "https://web.whatsapp.com", "discord": "https://discord.com/app",
    "slack": "https://app.slack.com", "notion": "https://www.notion.so", "figma": "https://www.figma.com",
    "pinterest": "https://www.pinterest.com", "ebay": "https://www.ebay.com", "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com", "claude": "https://claude.ai",
}


def site_for(name: str) -> str | None:
    """The web address for `name` when it is a known site and no installed app has that
    name (open "YouTube" -> https://www.youtube.com); None otherwise (apps, links, the rest)."""
    n = re.sub(r"\s+", " ", name.strip().lower()).removeprefix("the ").removesuffix(".app")
    n = re.sub(r" (website|site|web ?site|app)$", "", n)
    url = SITES.get(n)
    if url is None or n in installed_apps():
        return None
    return url


_APPS_CACHE: tuple[float, frozenset[str]] | None = None
_APP_DIRS = ("/Applications", "/System/Applications", "/System/Applications/Utilities",
             "/Applications/Utilities", "~/Applications")


def installed_apps(max_age_s: float = 60.0) -> frozenset[str]:
    """Lower-case names of the apps installed on this Mac (cached for a minute)."""
    global _APPS_CACHE
    now = time.monotonic()
    if _APPS_CACHE is not None and now - _APPS_CACHE[0] < max_age_s:
        return _APPS_CACHE[1]
    names: set[str] = set()
    for d in _APP_DIRS:
        try:
            for p in Path(d).expanduser().iterdir():
                if p.suffix == ".app":
                    names.add(p.stem.lower())
        except OSError:
            continue
    _APPS_CACHE = (now, frozenset(names))
    return _APPS_CACHE[1]
