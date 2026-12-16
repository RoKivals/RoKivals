#!/usr/bin/env python3
"""Generate self-hosted Cyberpunk HUD GitHub Telemetry SVG for RoKivals."""

from __future__ import annotations

import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"

EXCLUDED_LANG_REPOS = {"MAI_Study", "HistoryQuiz", "RoKivals"}
EXCLUDED_LANGUAGES = {
    "Jupyter Notebook",
    "TeX",
    "ShaderLab",
    "HLSL",
    "Mako",
    "HTML",
    "CSS",
}

GITHUB_LANG_COLORS: dict[str, str] = {
    "Rust": "#ff5e1a",
    "Python": "#00f5d4",
    "C++": "#f34b7d",
    "C": "#7a869a",
    "Kotlin": "#a97bff",
    "Shell": "#89e051",
    "Dockerfile": "#38bdf8",
    "CMake": "#ef4444",
    "Dart": "#00b4ab",
    "Go": "#00add8",
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "C#": "#178600",
}

HEAT_PALETTE = ["#131620", "#4a1f10", "#8f3612", "#d44d14", "#ff5e1a"]

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    followers { totalCount }
    repositories(
      ownerAffiliations: OWNER
      isFork: false
      first: 100
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      totalCount
      nodes {
        name
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node { name color }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            contributionCount
            date
          }
        }
      }
    }
  }
}
"""


def http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    token: str | None = None,
) -> Any:
    headers = {
        "User-Agent": "RoKivals-Profile-Telemetry/2.0",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compute_streaks(days: list[dict[str, Any]]) -> tuple[int, int]:
    longest = 0
    running = 0
    for d in days:
        if d.get("contributionCount", 0) > 0:
            running += 1
            if running > longest:
                longest = running
        else:
            running = 0

    current = 0
    if days:
        idx = len(days) - 1
        if days[idx].get("contributionCount", 0) == 0 and idx > 0:
            idx -= 1
        while idx >= 0 and days[idx].get("contributionCount", 0) > 0:
            current += 1
            idx -= 1
    return longest, current


def fetch_via_graphql(username: str, token: str) -> dict[str, Any]:
    res = http_json(
        "https://api.github.com/graphql",
        method="POST",
        payload={"query": GRAPHQL_QUERY, "variables": {"login": username}},
        token=token,
    )
    if "errors" in res:
        raise RuntimeError(f"GraphQL errors: {res['errors']}")

    user = res["data"]["user"]
    repos_conn = user["repositories"]
    repos = repos_conn["nodes"]

    total_stars = sum(r.get("stargazerCount", 0) for r in repos)
    lang_bytes: dict[str, int] = {}
    lang_colors: dict[str, str] = {}

    for repo in repos:
        if repo["name"] in EXCLUDED_LANG_REPOS:
            continue
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            if name in EXCLUDED_LANGUAGES:
                continue
            size = int(edge["size"])
            if size <= 0:
                continue
            lang_bytes[name] = lang_bytes.get(name, 0) + size
            if edge["node"].get("color"):
                lang_colors[name] = edge["node"]["color"]

    contrib = user["contributionsCollection"]
    cal = contrib["contributionCalendar"]
    weeks = cal["weeks"]
    flat_days = [d for w in weeks for d in w["contributionDays"]]
    longest_streak, current_streak = compute_streaks(flat_days)

    return {
        "mode": "graphql",
        "username": username,
        "owned_repos": int(repos_conn["totalCount"]),
        "stars": total_stars,
        "followers": int(user["followers"]["totalCount"]),
        "contributions_12m": int(cal["totalContributions"]),
        "longest_streak": longest_streak,
        "current_streak": current_streak,
        "weeks": weeks[-52:],
        "lang_bytes": lang_bytes,
        "lang_colors": lang_colors,
    }


def fetch_via_rest(username: str, token: str | None) -> dict[str, Any]:
    user = http_json(f"https://api.github.com/users/{username}", token=token)
    repos = http_json(
        f"https://api.github.com/users/{username}/repos?per_page=100&type=owner&sort=updated",
        token=token,
    )
    events = http_json(
        f"https://api.github.com/users/{username}/events/public?per_page=100",
        token=token,
    )

    owned = [r for r in repos if not r.get("fork")]
    total_stars = sum(int(r.get("stargazers_count", 0)) for r in owned)

    lang_bytes: dict[str, int] = {}
    for r in owned:
        name = r["name"]
        if name in EXCLUDED_LANG_REPOS:
            continue
        langs = http_json(
            f"https://api.github.com/repos/{username}/{name}/languages",
            token=token,
        )
        for lname, lsize in langs.items():
            if lname in EXCLUDED_LANGUAGES:
                continue
            val = int(lsize)
            if val > 0:
                lang_bytes[lname] = lang_bytes.get(lname, 0) + val

    today = datetime.now(timezone.utc).date()
    day_counts: dict[str, int] = {
        (today - timedelta(days=i)).isoformat(): 0 for i in range(27, -1, -1)
    }
    for ev in events:
        created = str(ev.get("created_at", ""))[:10]
        if created in day_counts:
            day_counts[created] += 1

    return {
        "mode": "rest",
        "username": username,
        "owned_repos": len(owned),
        "stars": total_stars,
        "followers": int(user.get("followers", 0)),
        "recent_events": len(events),
        "daily_pulse": list(day_counts.items()),
        "lang_bytes": lang_bytes,
        "lang_colors": {},
    }


def prepare_languages(
    lang_bytes: dict[str, int],
    lang_colors: dict[str, str],
    limit: int = 6,
) -> list[dict[str, Any]]:
    total = sum(lang_bytes.values())
    if total <= 0:
        return []
    ordered = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    items: list[dict[str, Any]] = []
    for name, size in ordered:
        pct = (size / total) * 100.0
        color = GITHUB_LANG_COLORS.get(name) or lang_colors.get(name) or "#8b949e"
        items.append({"name": name, "bytes": size, "pct": pct, "color": color})
    return items


def heat_level(count: int, max_count: int) -> int:
    if count <= 0:
        return 0
    if max_count <= 1:
        return 4
    ratio = count / max_count
    if ratio <= 0.25:
        return 1
    if ratio <= 0.5:
        return 2
    if ratio <= 0.75:
        return 3
    return 4


def render_activity_section(data: dict[str, Any]) -> str:
    parts: list[str] = []
    if data["mode"] == "graphql":
        weeks = data["weeks"]
        flat = [d["contributionCount"] for w in weeks for d in w["contributionDays"]]
        max_c = max(flat) if flat else 0

        parts.append(
            '<text x="36" y="166" class="lbl" fill="#72798f">52-WEEK CONTRIBUTION MATRIX</text>'
        )
        parts.append(
            '<text x="726" y="166" text-anchor="end" class="sub" fill="#63697e">Less</text>'
        )
        for idx, color in enumerate(HEAT_PALETTE):
            lx = 734 + idx * 10
            parts.append(
                f'<rect x="{lx}" y="158" width="7.5" height="7.5" rx="1.5" fill="{color}"/>'
            )
        parts.append(
            '<text x="814" y="166" text-anchor="end" class="sub" fill="#63697e">More</text>'
        )

        start_x = 36.0
        start_y = 176.0
        step_x = 15.0
        step_y = 10.0
        cell = 8.5
        for wi, week in enumerate(weeks[-52:]):
            x = start_x + wi * step_x
            for di, day in enumerate(week["contributionDays"][:7]):
                y = start_y + di * step_y
                lvl = heat_level(int(day["contributionCount"]), max_c)
                parts.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell}" height="{cell}" '
                    f'rx="1.8" fill="{HEAT_PALETTE[lvl]}"/>'
                )
    else:
        pulse = data["daily_pulse"]
        max_v = max((c for _, c in pulse), default=1)
        max_v = max(max_v, 1)
        parts.append(
            '<text x="36" y="166" class="lbl" fill="#72798f">28-DAY PUBLIC EVENT PULSE</text>'
        )
        parts.append(
            '<text x="814" y="166" text-anchor="end" class="sub" fill="#63697e">REST FALLBACK</text>'
        )
        base_y = 244
        max_h = 62
        bar_w = 22
        gap = 6
        start_x = 36
        for idx, (_day, cnt) in enumerate(pulse):
            x = start_x + idx * (bar_w + gap)
            h = 6 if cnt == 0 else max(10, int((cnt / max_v) * max_h))
            y = base_y - h
            fill = "#131620" if cnt == 0 else ("#ff5e1a" if cnt >= 3 else "#00f5d4")
            parts.append(
                f'<rect x="{x}" y="{y}" width="{bar_w}" height="{h}" rx="3" fill="{fill}"/>'
            )
    return "\n  ".join(parts)


def render_svg(data: dict[str, Any], now_utc: str) -> str:
    langs = prepare_languages(data["lang_bytes"], data["lang_colors"], limit=6)

    if data["mode"] == "graphql":
        col1 = ("OWNED REPOS", str(data["owned_repos"]), "#f0f2f8", "PUBLIC + PRIVATE")
        col2 = ("CONTRIBUTIONS", f'{data["contributions_12m"]:,}', "#ff5e1a", "LAST 12 MONTHS")
        col3 = ("STARS &amp; FANS", f'{data["stars"]} ★', "#00f5d4", f'{data["followers"]} FOLLOWERS')
        col4 = ("LONGEST STREAK", f'{data["longest_streak"]}D', "#f0f2f8", f'CURRENT: {data["current_streak"]}D')
    else:
        col1 = ("OWNED REPOS", str(data["owned_repos"]), "#f0f2f8", "PUBLIC REPOS")
        col2 = ("RECENT EVENTS", str(data["recent_events"]), "#ff5e1a", "PUBLIC PULSE")
        col3 = ("STARS &amp; FANS", f'{data["stars"]} ★', "#00f5d4", f'{data["followers"]} FOLLOWERS')
        col4 = ("CODE LANGS", str(len(data["lang_bytes"])), "#f0f2f8", "FILTERED STACK")

    cols = [
        (36, col1),
        (248, col2),
        (444, col3),
        (656, col4),
    ]
    kpi_parts: list[str] = []
    for cx, (lbl, val, val_color, sub) in cols:
        kpi_parts.append(
            f'<g transform="translate({cx}, 68)">'
            f'<text y="0" class="lbl">{lbl}</text>'
            f'<text y="36" class="val" fill="{val_color}">{escape(val)}</text>'
            f'<text y="56" class="sub" fill="#63697e">{escape(sub)}</text>'
            f"</g>"
        )

    bar_x = 36
    bar_y = 282
    bar_w = 778
    bar_h = 10
    bar_segments: list[str] = []
    if langs:
        cursor = float(bar_x)
        total_pct = sum(item["pct"] for item in langs)
        for i, item in enumerate(langs):
            seg_w = (item["pct"] / total_pct) * bar_w if total_pct > 0 else 0
            if i == len(langs) - 1:
                seg_w = (bar_x + bar_w) - cursor
            bar_segments.append(
                f'<rect x="{cursor:.2f}" y="{bar_y}" width="{max(seg_w, 1.0):.2f}" '
                f'height="{bar_h}" fill="{item["color"]}"/>'
            )
            cursor += seg_w
    else:
        bar_segments.append(
            f'<rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" fill="#131620"/>'
        )

    legend_parts: list[str] = []
    for idx, item in enumerate(langs):
        lx = 36 + idx * 130
        legend_parts.append(
            f'<circle cx="{lx + 4}" cy="308" r="3.5" fill="{item["color"]}"/>'
            f'<text x="{lx + 13}" y="311.5" class="lang">{escape(item["name"])} '
            f'<tspan fill="#63697e">{item["pct"]:.1f}%</tspan></text>'
        )

    activity_svg = render_activity_section(data)

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 850 328" width="100%" height="100%" role="img" aria-label="Telemetry HUD for {escape(data["username"])}">
  <defs>
    <pattern id="stat-screentone" width="6" height="6" patternUnits="userSpaceOnUse">
      <circle cx="3" cy="3" r="0.8" fill="#ffffff" fill-opacity="0.035"/>
    </pattern>
    <linearGradient id="hud-accent" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#ff5e1a"/>
      <stop offset="100%" stop-color="#00f5d4"/>
    </linearGradient>
    <clipPath id="lang-bar-clip">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5"/>
    </clipPath>
  </defs>

  <style>
    .val {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; font-size: 27px; font-weight: 900; letter-spacing: 0.4px; }}
    .lbl {{ font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 10px; font-weight: bold; letter-spacing: 1.5px; fill: #72798f; }}
    .sub {{ font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 9px; font-weight: bold; letter-spacing: 0.5px; }}
    .tag {{ font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 10.5px; fill: #ff5e1a; font-weight: bold; letter-spacing: 1px; }}
    .lang {{ font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 10.5px; font-weight: bold; fill: #d0d6e6; }}
  </style>

  <rect width="850" height="328" fill="#07080c" rx="8" stroke="#1d202e" stroke-width="1.2"/>
  <rect width="850" height="328" fill="url(#stat-screentone)" rx="8"/>
  <rect x="36" y="1" width="778" height="2" fill="url(#hud-accent)" opacity="0.85"/>

  <!-- Top Status Bar -->
  <text x="36" y="31" class="tag">[TELEMETRY // {escape(data["username"].upper())}]</text>
  <text x="814" y="31" text-anchor="end" class="sub" fill="#63697e">SYNCED {now_utc}</text>
  <line x1="36" y1="43" x2="814" y2="43" stroke="#181a26" stroke-width="1"/>

  <!-- 4 KPI Columns -->
  {"".join(kpi_parts)}
  <line x1="226" y1="62" x2="226" y2="128" stroke="#181a26" stroke-width="1"/>
  <line x1="422" y1="62" x2="422" y2="128" stroke="#181a26" stroke-width="1"/>
  <line x1="634" y1="62" x2="634" y2="128" stroke="#181a26" stroke-width="1"/>

  <line x1="36" y1="142" x2="814" y2="142" stroke="#181a26" stroke-width="1"/>

  <!-- Activity Matrix / Pulse -->
  {activity_svg}

  <line x1="36" y1="256" x2="814" y2="256" stroke="#181a26" stroke-width="1"/>

  <!-- Source Languages -->
  <text x="36" y="274" class="lbl">SOURCE LANGUAGES</text>
  <text x="814" y="274" text-anchor="end" class="sub" fill="#63697e">EXCLUDES ARCHIVES &amp; NOTEBOOKS</text>
  <g clip-path="url(#lang-bar-clip)">
    {"".join(bar_segments)}
  </g>
  {"".join(legend_parts)}
</svg>
"""
    ET.fromstring(svg)
    return svg


def main() -> int:
    username = os.environ.get("GH_USERNAME", "RoKivals").strip() or "RoKivals"
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip() or None

    if token:
        try:
            data = fetch_via_graphql(username, token)
        except Exception as exc:
            print(f"GraphQL failed ({exc}), falling back to REST API...")
            data = fetch_via_rest(username, token)
    else:
        data = fetch_via_rest(username, None)

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d UTC")
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    svg_text = render_svg(data, now_utc)
    out_path = ASSETS_DIR / "stats.svg"
    out_path.write_text(svg_text, encoding="utf-8")
    print(f"Wrote {out_path} ({len(svg_text)} bytes, mode={data['mode']})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
