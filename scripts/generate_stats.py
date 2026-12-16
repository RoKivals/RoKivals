#!/usr/bin/env python3
"""Generate self-hosted dark/light GitHub Telemetry SVG cards for RoKivals."""

from __future__ import annotations

import json
import os
import urllib.error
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
    "Rust": "#dea584",
    "Python": "#3572A5",
    "C++": "#f34b7d",
    "C": "#555555",
    "Kotlin": "#A97BFF",
    "Shell": "#89e051",
    "Dockerfile": "#384d54",
    "CMake": "#DA3434",
    "Dart": "#00B4AB",
    "Go": "#00ADD8",
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "C#": "#178600",
}

THEMES: dict[str, dict[str, Any]] = {
    "dark": {
        "bg": "#0d1117",
        "panel": "#11161f",
        "tile": "#161b22",
        "border": "#30363d",
        "panel_border": "#262c36",
        "text": "#e6edf3",
        "muted": "#8b949e",
        "subtle": "#6e7681",
        "accent": "#7aa2f7",
        "accent2": "#bb9af7",
        "accent3": "#2ac3de",
        "heat": ["#161b22", "#0e4429", "#006d32", "#26a641", "#39d353"],
        "bar_bg": "#21262d",
    },
    "light": {
        "bg": "#ffffff",
        "panel": "#f8fafc",
        "tile": "#ffffff",
        "border": "#d0d7de",
        "panel_border": "#d0d7de",
        "text": "#1f2328",
        "muted": "#57606a",
        "subtle": "#656d76",
        "accent": "#2563eb",
        "accent2": "#7c3aed",
        "accent3": "#0891b2",
        "heat": ["#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39"],
        "bar_bg": "#e5e7eb",
    },
}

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
        "User-Agent": "RoKivals-Profile-Telemetry/1.0",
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
        color = lang_colors.get(name) or GITHUB_LANG_COLORS.get(name, "#8b949e")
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


def render_heatmap_or_pulse(data: dict[str, Any], t: dict[str, Any]) -> str:
    parts: list[str] = []
    if data["mode"] == "graphql":
        weeks = data["weeks"]
        flat = [d["contributionCount"] for w in weeks for d in w["contributionDays"]]
        max_c = max(flat) if flat else 0

        parts.append(
            f'<text x="52" y="198" class="mono" font-size="11" font-weight="600" '
            f'fill="{t["muted"]}">52-WEEK CONTRIBUTION ACTIVITY</text>'
        )
        parts.append(
            f'<text x="584" y="198" text-anchor="end" class="mono" font-size="10.5" '
            f'fill="{t["subtle"]}">Less</text>'
        )
        # Legend squares will be drawn after text? Better place Less/More cleanly
        start_x = 52
        start_y = 208
        step = 10.2
        size = 7.6
        for wi, week in enumerate(weeks[-52:]):
            x = start_x + wi * step
            for di, day in enumerate(week["contributionDays"][:7]):
                y = start_y + di * 9.5
                lvl = heat_level(int(day["contributionCount"]), max_c)
                fill = t["heat"][lvl]
                parts.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{size}" height="{size}" '
                    f'rx="1.8" fill="{fill}"/>'
                )
    else:
        pulse = data["daily_pulse"]
        max_v = max((c for _, c in pulse), default=1)
        max_v = max(max_v, 1)
        parts.append(
            f'<text x="52" y="198" class="mono" font-size="11" font-weight="600" '
            f'fill="{t["muted"]}">28-DAY PUBLIC EVENT PULSE</text>'
        )
        parts.append(
            f'<text x="584" y="198" text-anchor="end" class="mono" font-size="10.5" '
            f'fill="{t["subtle"]}">GitHub REST</text>'
        )
        base_y = 272
        max_h = 56
        bar_w = 13
        gap = 6
        start_x = 52
        for idx, (_day, cnt) in enumerate(pulse):
            x = start_x + idx * (bar_w + gap)
            h = 6 if cnt == 0 else max(10, int((cnt / max_v) * max_h))
            y = base_y - h
            fill = t["bar_bg"] if cnt == 0 else t["accent"]
            opacity = "0.7" if cnt == 0 else "0.9"
            parts.append(
                f'<rect x="{x}" y="{y}" width="{bar_w}" height="{h}" rx="3" '
                f'fill="{fill}" opacity="{opacity}"/>'
            )
    return "\n    ".join(parts)


def render_svg(data: dict[str, Any], theme_name: str, now_utc: str) -> str:
    t = THEMES[theme_name]
    langs = prepare_languages(data["lang_bytes"], data["lang_colors"], limit=6)

    if data["mode"] == "graphql":
        kpi2_label = "Contributions (12m)"
        kpi2_val = f'{data["contributions_12m"]:,}'
        kpi4_label = "Longest Streak"
        kpi4_val = f'{data["longest_streak"]} days'
        repo_scope = "Owned code repos"
    else:
        kpi2_label = "Recent Public Events"
        kpi2_val = str(data["recent_events"])
        kpi4_label = "Active Languages"
        kpi4_val = str(len(data["lang_bytes"]))
        repo_scope = "Public code repos"

    kpis = [
        ("Owned Repos", str(data["owned_repos"]), t["accent"]),
        (kpi2_label, kpi2_val, t["accent2"]),
        ("Stars &amp; Followers", f'{data["stars"]} ★ · {data["followers"]} fol.', t["accent3"]),
        (kpi4_label, kpi4_val, t["accent"]),
    ]

    kpi_svg: list[str] = []
    positions = [(52, 68), (324, 68), (52, 128), (324, 128)]
    for (label, value, dot_color), (kx, ky) in zip(kpis, positions):
        kpi_svg.append(
            f'<rect x="{kx}" y="{ky}" width="260" height="50" rx="10" '
            f'fill="{t["tile"]}" stroke="{t["border"]}" stroke-width="1"/>'
        )
        kpi_svg.append(
            f'<circle cx="{kx + 16}" cy="{ky + 18}" r="4" fill="{dot_color}"/>'
        )
        kpi_svg.append(
            f'<text x="{kx + 27}" y="{ky + 22}" class="sans" font-size="11.5" '
            f'font-weight="600" fill="{t["muted"]}">{label}</text>'
        )
        kpi_svg.append(
            f'<text x="{kx + 16}" y="{ky + 41}" class="mono" font-size="16" '
            f'font-weight="700" fill="{t["text"]}">{escape(value)}</text>'
        )

    # Language progress bar + 2x3 legend
    bar_x = 644
    bar_y = 78
    bar_w = 504
    bar_h = 14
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
            f'<rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" fill="{t["bar_bg"]}"/>'
        )

    legend_svg: list[str] = []
    for idx, item in enumerate(langs):
        col = idx % 2
        row = idx // 2
        lx = 644 + col * 256
        ly = 122 + row * 44
        legend_svg.append(
            f'<rect x="{lx}" y="{ly}" width="244" height="34" rx="8" '
            f'fill="{t["tile"]}" stroke="{t["border"]}" stroke-width="1"/>'
        )
        legend_svg.append(
            f'<circle cx="{lx + 16}" cy="{ly + 17}" r="5" fill="{item["color"]}"/>'
        )
        legend_svg.append(
            f'<text x="{lx + 29}" y="{ly + 21}" class="sans" font-size="12.5" '
            f'font-weight="600" fill="{t["text"]}">{escape(item["name"])}</text>'
        )
        legend_svg.append(
            f'<text x="{lx + 230}" y="{ly + 21}" text-anchor="end" class="mono" '
            f'font-size="12" font-weight="600" fill="{t["muted"]}">{item["pct"]:.1f}%</text>'
        )

    activity_svg = render_heatmap_or_pulse(data, t)

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 320" width="1200" height="320" role="img" aria-label="GitHub Telemetry for {escape(data["username"])}">
  <defs>
    <clipPath id="langBarClip_{theme_name}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="7"/>
    </clipPath>
    <style>
      .sans {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
      .mono {{ font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
    </style>
  </defs>

  <rect x="0.5" y="0.5" width="1199" height="319" rx="16" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1"/>

  <!-- Left panel: GitHub Telemetry -->
  <rect x="32" y="24" width="572" height="264" rx="12" fill="{t["panel"]}" stroke="{t["panel_border"]}" stroke-width="1"/>
  <text x="52" y="50" class="sans" font-size="15" font-weight="700" fill="{t["text"]}">GitHub Telemetry</text>
  <text x="584" y="50" text-anchor="end" class="mono" font-size="11.5" fill="{t["muted"]}">@{escape(data["username"])}</text>

  {"".join(kpi_svg)}
  {activity_svg}

  <!-- Right panel: Source Languages -->
  <rect x="624" y="24" width="544" height="264" rx="12" fill="{t["panel"]}" stroke="{t["panel_border"]}" stroke-width="1"/>
  <text x="644" y="50" class="sans" font-size="15" font-weight="700" fill="{t["text"]}">Source Languages</text>
  <text x="1148" y="50" text-anchor="end" class="mono" font-size="11.5" fill="{t["muted"]}">{repo_scope}</text>

  <g clip-path="url(#langBarClip_{theme_name})">
    {"".join(bar_segments)}
  </g>

  {"".join(legend_svg)}

  <text x="644" y="271" class="sans" font-size="11" fill="{t["subtle"]}">Excludes archive dumps &amp; notebook JSON · Auto-synced daily</text>

  <!-- Card footer -->
  <text x="36" y="306" class="mono" font-size="10.5" fill="{t["subtle"]}">Updated {now_utc} · Powered by GitHub Actions</text>
  <text x="1164" y="306" text-anchor="end" class="mono" font-size="10.5" fill="{t["subtle"]}">github.com/{escape(data["username"])}</text>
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

    for theme in ("dark", "light"):
        svg_text = render_svg(data, theme, now_utc)
        out_path = ASSETS_DIR / f"stats-{theme}.svg"
        out_path.write_text(svg_text, encoding="utf-8")
        print(f"Wrote {out_path} ({len(svg_text)} bytes, mode={data['mode']})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
