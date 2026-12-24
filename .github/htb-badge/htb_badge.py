#!/usr/bin/env python3
"""Render a Hack The Box profile card as a self-contained SVG.

Reads the same unauthenticated JSON the public profile page
(https://app.hackthebox.com/public/users/<id>) loads, and writes one SVG
per colour theme. Standard library only; no third-party packages.

    python3 .github/htb-badge/htb_badge.py --user-id 859671 --out-dir assets
"""

import argparse
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional
from xml.sax.saxutils import escape


class BadgeError(Exception):
    """The badge cannot be produced; the message says why."""


@dataclass(frozen=True)
class Stats:
    name: str
    level: int
    title: str
    grade: str
    level_xp: int
    level_xp_needed: Optional[int]
    total_xp: int
    hacker_rank: str
    user_owns: int
    system_owns: int
    pro_labs_completed: int


_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _section(payload, key, label):
    """Return payload[key] as a dict, or payload itself when key is None."""
    node = payload if key is None else (payload.get(key) if isinstance(payload, dict) else None)
    if not isinstance(node, dict):
        raise BadgeError("%s: expected a JSON object, got %s" % (label, type(node).__name__))
    return node


def _count(node, key, label):
    value = node.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BadgeError("%s.%s: expected a non-negative whole number, got %r" % (label, key, value))
    return value


def _text(node, key, label):
    value = node.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        raise BadgeError("%s.%s: expected non-empty text, got %r" % (label, key, value))
    return value.strip()


def account_id_from_profile(profile_payload):
    """The account UUID that keys the experience endpoint."""
    profile = _section(profile_payload, "profile", "profile")
    value = profile.get("account_id")
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise BadgeError("profile.account_id: expected a UUID, got %r" % (value,))
    return value


def build_stats(profile_payload, experience_payload, prolab_payload):
    """Validate the three API payloads and reduce them to what the card shows."""
    profile = _section(profile_payload, "profile", "profile")
    experience = _section(experience_payload, None, "experience")
    labs = _section(prolab_payload, "profile", "prolab").get("prolabs")
    if not isinstance(labs, list):
        raise BadgeError("prolab.prolabs: expected a list, got %s" % type(labs).__name__)

    level_xp = _count(experience, "levelExperiencePoints", "experience")
    if experience.get("experienceUntilNextLevel") is None:
        level_xp_needed = None
    else:
        level_xp_needed = level_xp + _count(experience, "experienceUntilNextLevel", "experience")

    completed = 0
    for index, lab in enumerate(labs):
        label = "prolab.prolabs[%d]" % index
        percent = _section(lab, None, label).get("completion_percentage")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            raise BadgeError("%s.completion_percentage: expected a number, got %r" % (label, percent))
        if percent >= 100:
            completed += 1

    return Stats(
        name=_text(profile, "name", "profile"),
        level=_count(experience, "level", "experience"),
        title=_text(experience, "levelTitle", "experience"),
        grade=_text(experience, "levelGrade", "experience"),
        level_xp=level_xp,
        level_xp_needed=level_xp_needed,
        total_xp=_count(experience, "totalExperiencePoints", "experience"),
        hacker_rank=_text(profile, "rank", "profile"),
        user_owns=_count(profile, "user_owns", "profile"),
        system_owns=_count(profile, "system_owns", "profile"),
        pro_labs_completed=completed,
    )


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

DEFAULT_API_BASE = "https://labs.hackthebox.com"
ATTEMPTS = 3
RETRY_DELAY = 5  # seconds before the 2nd attempt; doubled before the 3rd
TIMEOUT = 20  # seconds per request
MAX_RESPONSE_BYTES = 1000000


def user_agent():
    """An honest client name, pointing at the repository that runs this."""
    repository = os.environ.get("GITHUB_REPOSITORY")
    if repository:
        return "htb-readme-badge/1.0 (+https://github.com/%s)" % repository
    return "htb-readme-badge/1.0"


def fetch_json(url):
    """GET url and return its JSON object.

    Server errors, rate limiting and network failures are retried; a refusal
    (any other 4xx) or a reply that is not a JSON object fails immediately.
    """
    if not url.startswith(("https://", "http://")):
        raise BadgeError("%s: only http(s) addresses are fetched" % url)
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": user_agent()})
    problem = "no attempt made"
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(RETRY_DELAY * attempt)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            error.close()  # it holds the connection open otherwise
            problem = "HTTP %d" % error.code
            if error.code == 429 or error.code >= 500:
                continue
            raise BadgeError("%s: %s" % (url, problem)) from None
        except (OSError, http.client.HTTPException) as error:  # DNS, TLS, timeout, reset
            problem = str(getattr(error, "reason", None) or error) or type(error).__name__
            continue
        if len(body) > MAX_RESPONSE_BYTES:
            raise BadgeError("%s: reply is larger than %d bytes" % (url, MAX_RESPONSE_BYTES))
        try:
            data = json.loads(body.decode("utf-8"))
        except ValueError:  # includes UnicodeDecodeError and JSONDecodeError
            raise BadgeError("%s: reply is not JSON (starts with %r)" % (url, body[:80])) from None
        if not isinstance(data, dict):
            raise BadgeError("%s: expected a JSON object, got %s" % (url, type(data).__name__))
        return data
    raise BadgeError("%s: %s after %d attempts" % (url, problem, ATTEMPTS))


def collect(user_id, get_json=fetch_json, api_base=DEFAULT_API_BASE):
    """Fetch the three payloads for one user and reduce them to Stats."""
    base = api_base.rstrip("/")
    profile = get_json("%s/api/v4/profile/%d" % (base, user_id))
    account_id = account_id_from_profile(profile)
    experience = get_json("%s/api/experience/v1/account/%s" % (base, account_id))
    prolab = get_json("%s/api/v4/profile/progress/prolab/%d" % (base, user_id))
    return build_stats(profile, experience, prolab)


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

WIDTH, HEIGHT = 480, 170
RING_X, RING_Y, RING_R = 62, 60, 36
NAME_LIMIT = 18

# Presentation attributes only (no <style>, no external references), so the
# file renders the same wherever GitHub serves it from.
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"

THEMES = {
    "dark": {"bg": "#1a1b27", "fg": "#e6edf3", "muted": "#8b949e", "accent": "#9fef00", "track": "#2a2e42"},
    "light": {"bg": "#ffffff", "fg": "#1f2328", "muted": "#59636e", "accent": "#3f7300", "track": "#e3e7ec"},
}

# Characters an XML 1.0 document cannot contain, plus lone surrogates.
_UNSAFE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")


def progress_fraction(level_xp, level_xp_needed):
    """Share of the current level earned, from 0.0 to 1.0."""
    if not level_xp_needed:
        return 1.0
    return max(0.0, min(1.0, level_xp / level_xp_needed))


def _clean(value):
    return _UNSAFE.sub("", str(value))


def _xml(value):
    return escape(_clean(value))


def _num(value):
    return "{:,}".format(value)


def _shorten(name):
    name = _clean(name)
    return name if len(name) <= NAME_LIMIT else name[: NAME_LIMIT - 1] + "…"


def render_svg(stats, theme="dark"):
    """Return the card as SVG text. Same stats and theme give the same bytes."""
    if theme not in THEMES:
        raise BadgeError("unknown theme %r (choose from: %s)" % (theme, ", ".join(sorted(THEMES))))
    c = THEMES[theme]

    if stats.level_xp_needed is None:
        xp_line = "%s XP" % _num(stats.total_xp)
        xp_spoken = "%s XP in total" % _num(stats.total_xp)
    else:
        xp_line = "%s / %s XP" % (_num(stats.level_xp), _num(stats.level_xp_needed))
        xp_spoken = "%s of %s XP" % (_num(stats.level_xp), _num(stats.level_xp_needed))
    rank_line = "%s · Grade %s" % (stats.title, stats.grade)
    summary = (
        "%s on Hack The Box: %s, Grade %s, level %d, %s. "
        "%s user owns, %s system owns, %s Pro Labs completed, hacker rank %s."
        % (
            stats.name, stats.title, stats.grade, stats.level, xp_spoken,
            _num(stats.user_owns), _num(stats.system_owns), _num(stats.pro_labs_completed), stats.hacker_rank,
        )
    )

    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
        'role="img" aria-labelledby="htb-title">' % (WIDTH, HEIGHT, WIDTH, HEIGHT),
        '<title id="htb-title">%s</title>' % _xml(summary),
        '<rect width="%d" height="%d" rx="10" fill="%s"/>' % (WIDTH, HEIGHT, c["bg"]),
        '<g font-family="%s">' % FONT,
        # Level ring
        '<circle cx="%d" cy="%d" r="%d" fill="none" stroke="%s" stroke-width="7"/>'
        % (RING_X, RING_Y, RING_R, c["track"]),
    ]
    fraction = progress_fraction(stats.level_xp, stats.level_xp_needed)
    if fraction > 0:
        circumference = 2 * math.pi * RING_R
        out.append(
            '<circle id="xp-arc" cx="%d" cy="%d" r="%d" fill="none" stroke="%s" stroke-width="7" '
            'stroke-linecap="round" stroke-dasharray="%.2f %.2f" transform="rotate(-90 %d %d)"/>'
            % (RING_X, RING_Y, RING_R, c["accent"], fraction * circumference, circumference, RING_X, RING_Y)
        )
    out += [
        '<text x="%d" y="%d" text-anchor="middle" font-size="24" font-weight="700" fill="%s">%d</text>'
        % (RING_X, RING_Y + 6, c["fg"], stats.level),
        '<text x="%d" y="%d" text-anchor="middle" font-size="8" font-weight="600" letter-spacing="1.2" fill="%s">LEVEL</text>'
        % (RING_X, RING_Y + 20, c["muted"]),
        # Identity: one item per row, so no two texts can ever collide
        '<text x="118" y="29" font-size="10" font-weight="600" letter-spacing="1.5" fill="%s">HACK THE BOX</text>'
        % c["muted"],
        '<text x="118" y="52" font-size="20" font-weight="700" fill="%s">%s</text>' % (c["fg"], escape(_shorten(stats.name))),
        '<text x="118" y="73" font-size="14" font-weight="600" fill="%s">%s</text>' % (c["accent"], _xml(rank_line)),
        '<text x="118" y="93" font-size="12" fill="%s">%s</text>' % (c["muted"], _xml(xp_line)),
        '<line x1="20" y1="112" x2="460" y2="112" stroke="%s" stroke-width="1"/>' % c["track"],
    ]
    cells = (
        (_num(stats.user_owns), "USER OWNS", 18),
        (_num(stats.system_owns), "SYSTEM OWNS", 18),
        (_num(stats.pro_labs_completed), "PRO LABS", 18),
        (stats.hacker_rank, "HACKER RANK", 15),
    )
    for index, (value, label, size) in enumerate(cells):
        x = 75 + 110 * index
        out.append(
            '<text x="%d" y="139" text-anchor="middle" font-size="%d" font-weight="700" fill="%s">%s</text>'
            % (x, size, c["fg"], _xml(value))
        )
        out.append(
            '<text x="%d" y="155" text-anchor="middle" font-size="9" font-weight="600" letter-spacing="1" fill="%s">%s</text>'
            % (x, c["muted"], label)
        )
    out += ["</g>", "</svg>", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def _user_id(text):
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value <= 0:
        raise argparse.ArgumentTypeError("expected the number from your public profile URL, got %r" % text)
    return value


def _write_atomically(path, text):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temporary, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Render a Hack The Box profile card as SVG, one file per theme.")
    parser.add_argument("--user-id", type=_user_id, required=True,
                        help="the number in https://app.hackthebox.com/public/users/<number>")
    parser.add_argument("--out-dir", default="assets",
                        help="folder for htb-badge-dark.svg and htb-badge-light.svg (default: assets)")
    parser.add_argument("--api-base", default=DEFAULT_API_BASE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    # Fetch and render everything first: nothing on disk changes unless all of it worked.
    try:
        stats = collect(args.user_id, api_base=args.api_base)
        cards = {theme: render_svg(stats, theme) for theme in sorted(THEMES)}
    except BadgeError as error:
        print("htb-badge: %s" % error, file=sys.stderr)
        print("htb-badge: nothing was written; existing cards are unchanged", file=sys.stderr)
        return 1

    os.makedirs(args.out_dir, exist_ok=True)
    for theme, svg in cards.items():
        path = os.path.join(args.out_dir, "htb-badge-%s.svg" % theme)
        _write_atomically(path, svg)
        print("wrote %s" % path)
    print("%s: level %d, %s (Grade %s), hacker rank %s"
          % (_clean(stats.name), stats.level, stats.title, stats.grade, stats.hacker_rank))
    return 0


if __name__ == "__main__":
    sys.exit(main())
