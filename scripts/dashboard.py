#!/usr/bin/env python3
"""Fetch public organisation metrics and render the generated README dashboard and charts."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "dashboard.toml"
API_ROOT = "https://api.github.com"
ALLOWED_HOSTS = {"api.github.com", "raw.githubusercontent.com"}
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
REPOSITORY_PART = re.compile(r"^[A-Za-z0-9._-]+$")
BEGIN_MARKER = "<!-- BEGIN GENERATED: dashboard -->"
END_MARKER = "<!-- END GENERATED: dashboard -->"
COLORS = ("#46d9e6", "#ff6b9a", "#7be0ad", "#bd9bff", "#ffc857", "#69a9ff", "#ff9d66")


class DashboardError(Exception):
    """An input or rendering error that must stop an update."""


class ApiError(DashboardError):
    """A GitHub API or network error."""


def load_config(path: Path = CONFIG_PATH) -> dict:
    """Load and validate dashboard configuration."""
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise DashboardError(f"cannot read configuration {path}: {exc}") from exc

    required = {
        "project": ("started_on", "github_org"),
        "discovery": ("module_topic", "ledger_topic"),
        "ledger": ("path", "contract_version"),
        "dashboard": ("currency", "history_path", "cache_path"),
    }
    for section, keys in required.items():
        values = config.get(section)
        if not isinstance(values, dict):
            raise DashboardError(f"{path}: missing [{section}] section")
        for key in keys:
            if key not in values:
                raise DashboardError(f"{path}: missing [{section}].{key}")

    if (
        isinstance(config["ledger"]["contract_version"], bool)
        or config["ledger"]["contract_version"] != 1
    ):
        raise DashboardError(f"{path}: ledger.contract_version must be 1")
    string_fields = (
        ("project", "github_org"),
        ("project", "started_on"),
        ("discovery", "module_topic"),
        ("discovery", "ledger_topic"),
        ("ledger", "path"),
        ("dashboard", "history_path"),
        ("dashboard", "cache_path"),
        ("dashboard", "currency"),
    )
    for section, key in string_fields:
        value = config[section][key]
        if not isinstance(value, str) or not value.strip():
            raise DashboardError(f"{path}: [{section}].{key} must be a non-empty string")
    if not re.fullmatch(r"[A-Za-z0-9-]+", config["project"]["github_org"]):
        raise DashboardError(f"{path}: project.github_org must be a GitHub organisation slug")
    for key in ("module_topic", "ledger_topic"):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", config["discovery"][key]):
            raise DashboardError(f"{path}: discovery.{key} must be a lowercase GitHub topic")
    if config["dashboard"]["currency"] != "USD":
        raise DashboardError(f"{path}: dashboard.currency must be USD")
    parse_date(config["project"]["started_on"], f"{path}: project.started_on")
    for key in ("history_path", "cache_path"):
        safe_repo_path(config["dashboard"][key], path.parent)
    safe_repo_path(config["ledger"]["path"], path.parent)
    return config


def safe_repo_path(relative_path: str, root: Path = ROOT) -> Path:
    """Resolve a configured path and reject paths outside the repository."""
    path = (root / relative_path).resolve()
    root = root.resolve()
    if path == root or root not in path.parents:
        raise DashboardError(f"configured path must stay inside the repository: {relative_path}")
    return path


def parse_date(value: str, label: str) -> date:
    """Parse an ISO-8601 calendar date."""
    if not isinstance(value, str):
        raise DashboardError(f"{label} must be an ISO-8601 calendar date: {value!r}")
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise DashboardError(f"{label} must be an ISO-8601 calendar date: {value!r}") from exc
    if parsed.isoformat() != value:
        raise DashboardError(f"{label} must use YYYY-MM-DD format: {value!r}")
    return parsed


class GitHubClient:
    """Read paginated public repositories and public ledger files from GitHub."""

    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")

    def _request(
        self,
        url: str,
        accept: str = "application/vnd.github+json",
    ) -> tuple[bytes, str | None]:
        parsed_url = urllib.parse.urlsplit(url)
        if (
            parsed_url.scheme != "https"
            or parsed_url.netloc not in ALLOWED_HOSTS
            or parsed_url.username is not None
            or parsed_url.password is not None
            or parsed_url.fragment
        ):
            raise ApiError("refusing a GitHub request outside the approved HTTPS hosts")
        headers = {
            "Accept": accept,
            "User-Agent": "Sky-Rocket-Production-nexus-dashboard",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token and parsed_url.netloc == "api.github.com":
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ApiError(f"GitHub response exceeded {MAX_RESPONSE_BYTES} bytes for {url}")
                return body, response.headers.get("Link")
        except ApiError:
            raise
        except urllib.error.HTTPError as exc:
            raise ApiError(f"GitHub returned HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ApiError(f"GitHub request failed for {url}: {exc}") from exc

    def list_public_repositories(self, org: str) -> list[dict]:
        """Read every public repository page for an organisation."""
        url = f"{API_ROOT}/orgs/{urllib.parse.quote(org, safe='')}/repos?type=public&per_page=100&sort=full_name"
        repositories = []
        seen_urls = set()
        while url:
            if url in seen_urls:
                raise ApiError("GitHub repository pagination repeated a page URL")
            seen_urls.add(url)
            body, link_header = self._request(url)
            try:
                page = json.loads(body)
            except json.JSONDecodeError as exc:
                raise ApiError(f"GitHub returned invalid repository JSON for {url}") from exc
            if not isinstance(page, list):
                raise ApiError(f"GitHub returned an unexpected repository response for {url}")
            if any(not isinstance(repository, dict) for repository in page):
                raise ApiError(f"GitHub returned a malformed repository entry for {url}")
            repositories.extend(page)
            url = next_link(link_header)
        return repositories

    def read_public_file(self, full_name: str, branch: str, path: str) -> str:
        """Read a text file from a public repository's default branch."""
        owner_repo = urllib.parse.quote(full_name, safe="/")
        file_path = urllib.parse.quote(path, safe="/")
        ref = urllib.parse.quote(branch, safe="")
        url = f"https://raw.githubusercontent.com/{owner_repo}/{ref}/{file_path}"
        body, _ = self._request(url, accept="text/plain")
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DashboardError(f"{full_name}/{path} is not valid UTF-8") from exc


def next_link(link_header: str | None) -> str | None:
    """Return the URL marked rel=next in an HTTP Link header."""
    if not link_header:
        return None
    for part in link_header.split(","):
        match = re.match(r'\s*<([^>]+)>;\s*rel="next"\s*$', part)
        if match:
            return match.group(1)
    return None


def select_repositories(
    repositories: list[dict],
    topic: str,
    org: str | None = None,
) -> list[dict]:
    """Select public repositories carrying a topic and validate dashboard fields."""
    selected = []
    for repository in repositories:
        topics = repository.get("topics")
        if not isinstance(topics, list):
            continue
        if topic not in topics:
            continue
        repository_id = repository.get("id")
        full_name = repository.get("full_name")
        if (
            isinstance(repository_id, bool)
            or not isinstance(repository_id, int)
            or not isinstance(full_name, str)
        ):
            raise DashboardError(f"repository tagged {topic} lacks its GitHub ID or full name")
        parts = full_name.split("/")
        if (
            len(parts) != 2
            or (org is not None and parts[0].casefold() != org.casefold())
            or not all(REPOSITORY_PART.fullmatch(part) for part in parts)
        ):
            raise DashboardError(f"repository tagged {topic} has an invalid full name")
        stars = repository.get("stargazers_count")
        if isinstance(stars, bool) or not isinstance(stars, int) or stars < 0:
            raise DashboardError(f"{repository['full_name']} has an invalid stargazer count")
        archived = repository.get("archived", False)
        branch = repository.get("default_branch", "main")
        if not isinstance(archived, bool) or not isinstance(branch, str) or not branch:
            raise DashboardError(f"{full_name} has invalid archive or default-branch metadata")
        name = repository.get("name") or parts[1]
        if not isinstance(name, str) or not REPOSITORY_PART.fullmatch(name):
            raise DashboardError(f"{full_name} has an invalid repository name")
        selected.append(
            {
                "id": str(repository_id),
                "name": name,
                "full_name": full_name,
                "html_url": f"https://github.com/{urllib.parse.quote(full_name, safe='/')}",
                "stars": stars,
                "archived": archived,
                "default_branch": branch,
            }
        )
    return sorted(selected, key=lambda item: (item["name"].casefold(), item["id"]))


def parse_ledger(text: str, currency: str, contract_version: int = 1) -> list[dict]:
    """Validate ledger JSONL and return normalized, non-sensitive entries."""
    entries = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DashboardError(f"ledger.jsonl line {line_number} is not valid JSON") from exc
        if not isinstance(item, dict):
            raise DashboardError(f"ledger.jsonl line {line_number} must be a JSON object")
        if (
            isinstance(item.get("schema_version"), bool)
            or item.get("schema_version") != contract_version
        ):
            raise DashboardError(
                f"ledger.jsonl line {line_number}: schema_version must be {contract_version}"
            )
        try:
            entry_date = date.fromisoformat(item["date"]).isoformat()
        except (KeyError, TypeError, ValueError) as exc:
            raise DashboardError(f"ledger.jsonl line {line_number} has an invalid date") from exc
        kind = item.get("type")
        if not isinstance(kind, str) or kind not in {"cost", "revenue"}:
            raise DashboardError(f"ledger.jsonl line {line_number}: type must be cost or revenue")
        amount = item.get("amount_cents")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise DashboardError(
                f"ledger.jsonl line {line_number}: amount_cents must be a non-negative integer"
            )
        if item.get("currency") != currency:
            raise DashboardError(
                f"ledger.jsonl line {line_number}: currency must be {currency}"
            )
        entries.append({"date": entry_date, "type": kind, "amount_cents": amount})
    return sorted(entries, key=lambda item: (item["date"], item["type"], item["amount_cents"]))


def fetch_snapshot(config: dict, client: GitHubClient) -> dict:
    """Fetch current modules and the optional single ledger repository."""
    org = config["project"]["github_org"]
    repositories = client.list_public_repositories(org)
    modules = select_repositories(
        repositories, config["discovery"]["module_topic"], org
    )
    if not modules:
        raise ApiError(
            f"GitHub returned no public repositories tagged {config['discovery']['module_topic']}"
        )

    ledgers = select_repositories(
        repositories, config["discovery"]["ledger_topic"], org
    )
    if len(ledgers) > 1:
        names = ", ".join(item["full_name"] for item in ledgers)
        raise DashboardError(f"expected at most one public ledger repository, found: {names}")
    ledger = None
    if ledgers:
        text = client.read_public_file(
            ledgers[0]["full_name"],
            ledgers[0]["default_branch"],
            config["ledger"]["path"],
        )
        ledger = {
            "repository": ledgers[0]["full_name"],
            "entries": parse_ledger(
                text,
                config["dashboard"]["currency"],
                config["ledger"]["contract_version"],
            ),
        }
    return {"modules": modules, "ledger": ledger}


def read_json(path: Path, label: str) -> dict | list:
    """Read a JSON file and report malformed local state explicitly."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DashboardError(f"cannot read {label} at {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DashboardError(f"invalid JSON in {label} at {path}") from exc


def load_history(path: Path) -> list[dict]:
    """Load and validate the star-history JSONL file."""
    if not path.exists():
        return []
    rows = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DashboardError(f"{path}: invalid JSON on line {line_number}") from exc
        if line_number == 1 and isinstance(row, dict) and "_meta" in row:
            metadata = row["_meta"]
            if (
                not isinstance(metadata, dict)
                or metadata.get("generated_by") != "python3 scripts/dashboard.py render"
            ):
                raise DashboardError(f"{path}: invalid star-history generator metadata")
            continue
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("repository_id"), str)
            or not isinstance(row.get("repository"), str)
            or not isinstance(row.get("date"), str)
            or isinstance(row.get("stars"), bool)
            or not isinstance(row.get("stars"), int)
            or row["stars"] < 0
        ):
            raise DashboardError(f"{path}: invalid star-history row on line {line_number}")
        try:
            date.fromisoformat(row["date"])
        except ValueError as exc:
            raise DashboardError(f"{path}: invalid date on line {line_number}") from exc
        rows.append(row)
    return rows


def update_history(history: list[dict], modules: list[dict], snapshot_date: date) -> list[dict]:
    """Upsert one daily observation per repository ID."""
    by_key = {(row["date"], row["repository_id"]): row for row in history}
    day = snapshot_date.isoformat()
    for module in modules:
        key = (day, module["id"])
        by_key[key] = {
            "date": day,
            "repository_id": module["id"],
            "repository": module["name"],
            "stars": module["stars"],
        }
    return sorted(by_key.values(), key=lambda row: (row["date"], row["repository_id"]))


def finance_series(ledger: dict | None) -> tuple[list[str], list[dict]]:
    """Build cumulative costs, revenue, and net profit from ledger entries."""
    if not ledger or not ledger["entries"]:
        return [], []
    dates = sorted({entry["date"] for entry in ledger["entries"]})
    totals = {"cost": 0, "revenue": 0}
    entries_by_date: dict[str, list[dict]] = {}
    for entry in ledger["entries"]:
        entries_by_date.setdefault(entry["date"], []).append(entry)
    series = [
        {"name": "Cost", "color": COLORS[1], "values": []},
        {"name": "Revenue", "color": COLORS[2], "values": []},
        {"name": "Net profit", "color": COLORS[0], "values": []},
    ]
    for day in dates:
        for entry in entries_by_date[day]:
            totals[entry["type"]] += entry["amount_cents"]
        series[0]["values"].append((day, totals["cost"]))
        series[1]["values"].append((day, totals["revenue"]))
        series[2]["values"].append((day, totals["revenue"] - totals["cost"]))
    return dates, series


def render_svg(
    title: str,
    description: str,
    series: list[dict],
    *,
    empty_message: str | None = None,
    currency: str | None = None,
) -> str:
    """Render a dependency-free accessible SVG line chart."""
    width = 1000
    active_series = [line for line in series if line["values"]]
    legend_columns = 4
    legend_rows = (len(active_series) + legend_columns - 1) // legend_columns
    legend_height = max(28, legend_rows * 24)
    height = 390 + legend_height
    left, right, top, bottom = 95, 35, 78, legend_height + 55
    plot_width, plot_height = width - left - right, height - top - bottom
    points = [(day, value) for line in series for day, value in line["values"]]
    try:
        day_numbers = [date.fromisoformat(day).toordinal() for day, _ in points]
    except ValueError as exc:
        raise DashboardError("chart series contains a non-ISO date") from exc
    minimum_day = min(day_numbers, default=0)
    maximum_day = max(day_numbers, default=0)
    values = [value for _, value in points]
    minimum = min([0, *values]) if values else 0
    maximum = max([0, *values]) if values else 1
    if minimum == maximum:
        maximum = minimum + 1

    def point(day: str, value: int) -> tuple[float, float]:
        day_number = date.fromisoformat(day).toordinal()
        x = (
            left + plot_width / 2
            if minimum_day == maximum_day
            else left + (day_number - minimum_day) * plot_width / (maximum_day - minimum_day)
        )
        y = top + (maximum - value) * plot_height / (maximum - minimum)
        return x, y

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
        f"<title>{escape(title)}</title>",
        f"<desc>{escape(description)} Generated by python3 scripts/dashboard.py render and .github/workflows/refresh-metrics.yml.</desc>",
        f'<rect width="{width}" height="{height}" fill="#0b1020"/>',
        f'<text x="{left}" y="35" font-family="sans-serif" font-size="22" font-weight="bold" fill="#e6f1ff">{escape(title)}</text>',
    ]
    for tick in range(5):
        value = maximum - (maximum - minimum) * tick / 4
        y = top + plot_height * tick / 4
        label = f"{currency} {value / 100:,.0f}" if currency else f"{value:,.0f}"
        lines.extend(
            [
                f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_width}" y2="{y:.1f}" stroke="#26334d" stroke-dasharray="3 4"/>',
                f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" font-family="sans-serif" font-size="12" fill="#a8b8d0">{escape(label)}</text>',
            ]
        )
    if empty_message:
        lines.append(
            f'<text x="{width / 2:.1f}" y="215" text-anchor="middle" font-family="sans-serif" font-size="17" fill="#a8b8d0">{escape(empty_message)}</text>'
        )
    else:
        if minimum_day != maximum_day:
            lines.extend(
                [
                    f'<text x="{left}" y="{height - legend_height - 18}" font-family="sans-serif" font-size="12" fill="#a8b8d0">{date.fromordinal(minimum_day).isoformat()}</text>',
                    f'<text x="{left + plot_width}" y="{height - legend_height - 18}" text-anchor="end" font-family="sans-serif" font-size="12" fill="#a8b8d0">{date.fromordinal(maximum_day).isoformat()}</text>',
                ]
            )
        for line in series:
            values_for_line = line["values"]
            if not values_for_line:
                continue
            coords = [point(day, value) for day, value in values_for_line]
            path = " ".join(
                f"{'M' if index == 0 else 'L'} {x:.1f} {y:.1f}"
                for index, (x, y) in enumerate(coords)
            )
            lines.append(
                f'<path d="{path}" fill="none" stroke="{line["color"]}" stroke-width="3"/>'
            )
            for x, y in coords:
                lines.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{line["color"]}"/>'
                )
        legend_y = height - legend_height + 12
        legend_width = plot_width / legend_columns
        for index, line in enumerate(active_series):
            column = index % legend_columns
            row = index // legend_columns
            legend_x = left + column * legend_width
            row_y = legend_y + row * 22
            lines.extend(
                [
                    f'<line x1="{legend_x}" y1="{row_y}" x2="{legend_x + 16}" y2="{row_y}" stroke="{line["color"]}" stroke-width="3"/>',
                    f'<text x="{legend_x + 22}" y="{row_y + 4}" font-family="sans-serif" font-size="12" fill="#dce8f7">{escape(line["name"])}</text>',
                ]
            )
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def chart_series_for_stars(history: list[dict], modules: list[dict]) -> list[dict]:
    """Build one chart series for each currently discovered module."""
    series = []
    for index, module in enumerate(modules):
        observations = [
            (row["date"], row["stars"])
            for row in history
            if row["repository_id"] == module["id"]
        ]
        label = module["name"] + (" (archived)" if module["archived"] else "")
        series.append(
            {
                "name": label,
                "color": f"hsl({(index * 137.508) % 360:.0f} 78% 68%)",
                "values": observations,
            }
        )
    return series


def replace_generated_section(readme: str, content: str) -> str:
    """Replace exactly one bounded generated section in README."""
    if readme.count(BEGIN_MARKER) != 1 or readme.count(END_MARKER) != 1:
        raise DashboardError("README.md must contain exactly one dashboard marker pair")
    begin = readme.index(BEGIN_MARKER) + len(BEGIN_MARKER)
    end = readme.index(END_MARKER)
    if end < begin:
        raise DashboardError("README.md dashboard markers are out of order")
    return readme[:begin] + "\n" + content.rstrip() + "\n" + readme[end:]


def build_outputs(
    root: Path,
    config: dict,
    snapshot: dict,
    history: list[dict],
    now: date,
    *,
    stale: bool = False,
    cache_date: str | None = None,
) -> dict[Path, str]:
    """Build generated chart, history, and README contents without writing files."""
    project = config["project"]
    dashboard = config["dashboard"]
    modules = snapshot["modules"]
    ledger = snapshot["ledger"]
    updated_history = update_history(history, modules, now) if not stale else history

    started_on = parse_date(project["started_on"], "project.started_on")
    uptime_hours = max(0, (now - started_on).days * 24)
    uptime_svg = render_svg(
        "Project uptime",
        f"{uptime_hours} full hours since {started_on.isoformat()}",
        [{"name": "Uptime (hours)", "color": COLORS[0], "values": [(now.isoformat(), uptime_hours)]}],
        currency=None,
    )

    finance_dates, finance_series_data = finance_series(ledger)
    if ledger is None:
        finance_empty = "No public repository is tagged srp-ledger."
    elif not finance_dates:
        finance_empty = "The published ledger has no entries."
    else:
        finance_empty = None
    finance_svg = render_svg(
        "Cumulative finance",
        "Cumulative costs, revenue, and net profit from the public srp-ledger repository.",
        finance_series_data,
        empty_message=finance_empty,
        currency=dashboard["currency"],
    )

    stars_series = chart_series_for_stars(updated_history, modules)
    stars_svg = render_svg(
        "Module repository stars",
        f"Daily star observations for {len(modules)} public repositories tagged srp-module.",
        stars_series,
        empty_message="No module star observations are available yet." if not updated_history else None,
    )

    status_text = (
        f"**Data status:** stale; showing the last successful snapshot from `{cache_date}`."
        if stale
        else f"**Data status:** current as of `{now.isoformat()}`."
    )
    ledger_status = (
        f"**Financial source:** [{ledger['repository']}](https://github.com/{urllib.parse.quote(ledger['repository'], safe='/')})."
        if ledger
        else "**Financial source:** no repository currently publishes the `srp-ledger` topic."
    )
    dashboard_markdown = "\n".join(
        [
            status_text,
            "",
            f"**Project uptime:** {uptime_hours:,} hours since {started_on.isoformat()} (UTC date boundary).",
            f"**Discovered modules:** {len(modules)}.",
            ledger_status,
            "",
            "![Project uptime in hours](data/dashboard/uptime.svg)",
            "",
            "![Cumulative costs, revenue, and net profit](data/dashboard/finance.svg)",
            "",
            "![Historical stars for discovered module repositories](data/dashboard/stars.svg)",
            "",
            "<details>",
            "<summary>Tracked public modules</summary>",
            "",
            "| Repository | Stars | Status |",
            "| --- | ---: | --- |",
            *[
                f"| [{escape_markdown(module['name'])}](<{module['html_url']}>) | {module['stars']:,} | {'Archived' if module['archived'] else 'Active'} |"
                for module in modules
            ],
            "",
            "</details>",
        ]
    )
    readme = (root / "README.md").read_text(encoding="utf-8")
    updated_readme = replace_generated_section(readme, dashboard_markdown)
    history_text = "".join(
        json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
        for row in updated_history
    )
    history_text = (
        json.dumps(
            {
                "_meta": {
                    "generated_by": "python3 scripts/dashboard.py render",
                    "workflow": ".github/workflows/refresh-metrics.yml",
                    "schema_version": 1,
                }
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
        + history_text
    )
    return {
        safe_path(root, "README.md"): updated_readme,
        safe_path(root, "data/dashboard/uptime.svg"): uptime_svg,
        safe_path(root, "data/dashboard/finance.svg"): finance_svg,
        safe_path(root, "data/dashboard/stars.svg"): stars_svg,
        safe_path(root, dashboard["history_path"]): history_text,
    }


def safe_path(root: Path, relative: str) -> Path:
    """Resolve a generated path beneath the selected repository root."""
    path = (root / relative).resolve()
    if path == root or root not in path.parents:
        raise DashboardError(f"generated path must stay inside the repository: {relative}")
    return path


def escape_markdown(value: str) -> str:
    """Escape repository names before inserting them into a Markdown table."""
    return re.sub(r"([\\|`\[\]])", r"\\\1", value)


def atomic_write(path: Path, content: str) -> None:
    """Replace one generated file atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def cache_contents(snapshot: dict, refreshed_on: date) -> str:
    """Serialize a successful public input snapshot for explicit stale fallback."""
    return json.dumps(
        {
            "generated_by": "python3 scripts/dashboard.py render",
            "schema_version": 2,
            "refreshed_on": refreshed_on.isoformat(),
            "snapshot": snapshot,
        },
        indent=2,
        sort_keys=True,
    ) + "\n"


def validate_cache(cache: dict, path: Path, org: str) -> tuple[dict, str]:
    """Validate the last-known-good cache before using it."""
    if (
        not isinstance(cache, dict)
        or cache.get("generated_by") != "python3 scripts/dashboard.py render"
        or isinstance(cache.get("schema_version"), bool)
        or cache.get("schema_version") != 2
        or not isinstance(cache.get("snapshot"), dict)
    ):
        raise DashboardError(f"{path}: unsupported or invalid dashboard cache")
    refresh_date = cache.get("refreshed_on")
    if not isinstance(refresh_date, str):
        raise DashboardError(f"{path}: cache is missing refreshed_on")
    parse_date(refresh_date, f"{path}: refreshed_on")
    snapshot = cache["snapshot"]
    if not isinstance(snapshot.get("modules"), list) or not snapshot["modules"]:
        raise DashboardError(f"{path}: cache has no module snapshot")
    for module in snapshot["modules"]:
        if (
            not isinstance(module, dict)
            or not isinstance(module.get("id"), str)
            or not isinstance(module.get("name"), str)
            or not REPOSITORY_PART.fullmatch(module["name"])
            or not isinstance(module.get("full_name"), str)
            or module["full_name"].count("/") != 1
            or module["full_name"].split("/", maxsplit=1)[0].casefold() != org.casefold()
            or not all(
                REPOSITORY_PART.fullmatch(part)
                for part in module["full_name"].split("/")
            )
            or not isinstance(module.get("html_url"), str)
            or module["html_url"]
            != f"https://github.com/{urllib.parse.quote(module['full_name'], safe='/')}"
            or isinstance(module.get("stars"), bool)
            or not isinstance(module.get("stars"), int)
            or module["stars"] < 0
            or not isinstance(module.get("archived"), bool)
            or not isinstance(module.get("default_branch"), str)
        ):
            raise DashboardError(f"{path}: invalid cached module record")
    ledger = snapshot.get("ledger")
    if ledger is not None and (
        not isinstance(ledger, dict)
        or not isinstance(ledger.get("repository"), str)
        or ledger["repository"].count("/") != 1
        or ledger["repository"].split("/", maxsplit=1)[0].casefold() != org.casefold()
        or not isinstance(ledger.get("entries"), list)
    ):
        raise DashboardError(f"{path}: invalid cached ledger")
    if ledger is not None:
        normalized = []
        for index, entry in enumerate(ledger["entries"], start=1):
            if not isinstance(entry, dict):
                raise DashboardError(f"{path}: invalid cached ledger entry {index}")
            try:
                entry_date = date.fromisoformat(entry["date"]).isoformat()
            except (KeyError, TypeError, ValueError) as exc:
                raise DashboardError(f"{path}: invalid cached ledger date in entry {index}") from exc
            kind = entry.get("type")
            amount = entry.get("amount_cents")
            if (
                not isinstance(kind, str)
                or kind not in {"cost", "revenue"}
                or isinstance(amount, bool)
                or not isinstance(amount, int)
                or amount < 0
            ):
                raise DashboardError(f"{path}: invalid cached ledger entry {index}")
            normalized.append(
                {"date": entry_date, "type": kind, "amount_cents": amount}
            )
        snapshot["ledger"]["entries"] = normalized
    return snapshot, refresh_date


def changed_paths() -> list[str]:
    """Return all changed and untracked paths known to Git."""
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=ROOT,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise DashboardError(f"cannot inspect generated changes with Git: {exc}") from exc
    paths = []
    for line in result.stdout.splitlines():
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", maxsplit=1)[1]
        paths.append(path)
    return sorted(set(paths))


def guard_generated_paths(committed: bool = False) -> None:
    """Reject any generated change outside the workflow's explicit allowlist."""
    allowed = {
        "README.md",
        "data/dashboard/cache.json",
        "data/dashboard/stars.jsonl",
        "data/dashboard/uptime.svg",
        "data/dashboard/finance.svg",
        "data/dashboard/stars.svg",
    }
    paths = changed_paths()
    if committed:
        try:
            result = subprocess.run(
                ["git", "diff", "--name-only", "origin/main...HEAD"],
                cwd=ROOT,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise DashboardError(f"cannot inspect committed generated changes with Git: {exc}") from exc
        paths = result.stdout.splitlines()
    unexpected = sorted(set(paths) - allowed)
    if unexpected:
        raise DashboardError("workflow changed undeclared paths: " + ", ".join(unexpected))


def write_commit_message() -> None:
    """Print a repository-compliant message for the declared generated files."""
    guard_generated_paths()
    files = changed_paths()
    if not files:
        raise DashboardError("there are no generated changes to commit")
    print("chore(dashboard): refresh generated README dashboard")
    print()
    print("Work done")
    print("- Refresh the generated README dashboard and chart data.")
    print()
    print("Effect")
    print("- Updates Sky-Rocket-Production/nexus using ledger contract v1 when a public ledger is available.")
    print()
    print("Benefits")
    print("- Keeps organisation metrics current without a hand-maintained module roster.")
    print()
    print("Files changed")
    for path in files:
        print(f"- {path}")
    print()
    print(
        "Co-authored-by: sky-rocket-automation-agent[bot] "
        "<365833153+sky-rocket-automation-agent[bot]@users.noreply.github.com>"
    )


def update_control_config(
    root: Path,
    *,
    started_on: str,
    github_org: str,
    module_topic: str,
    ledger_topic: str,
    ledger_path: str,
    currency: str,
) -> Path:
    """Update the central dashboard configuration and validate it before writing."""
    path = root / "dashboard.toml"
    config = {
        "project": {
            "started_on": started_on,
            "github_org": github_org,
        },
        "discovery": {
            "module_topic": module_topic,
            "ledger_topic": ledger_topic,
        },
        "ledger": {
            "path": ledger_path,
            "contract_version": 1,
        },
        "dashboard": {
            "currency": currency,
            "history_path": "data/dashboard/stars.jsonl",
            "cache_path": "data/dashboard/cache.json",
        },
    }
    toml = (
        "[project]\n"
        "# The uptime clock starts at midnight UTC on this calendar date.\n"
        f'started_on = "{started_on}"\n'
        f'github_org = "{github_org}"\n'
        "\n"
        "[discovery]\n"
        f'module_topic = "{module_topic}"\n'
        f'ledger_topic = "{ledger_topic}"\n'
        "\n"
        "[ledger]\n"
        f'path = "{ledger_path}"\n'
        "contract_version = 1\n"
        "\n"
        "[dashboard]\n"
        f'currency = "{currency}"\n'
        'history_path = "data/dashboard/stars.jsonl"\n'
        'cache_path = "data/dashboard/cache.json"\n'
    )
    temporary = path.with_suffix(".toml.tmp")
    temporary.write_text(toml, encoding="utf-8")
    try:
        loaded = tomllib.loads(toml)
        if loaded != config:
            raise DashboardError("dashboard control configuration did not serialize as expected")
        load_config(path=temporary)
    except (DashboardError, OSError, tomllib.TOMLDecodeError):
        temporary.unlink(missing_ok=True)
        raise
    temporary.replace(path)
    return path


def refresh(root: Path = ROOT, now: date | None = None, client: GitHubClient | None = None) -> None:
    """Fetch live inputs, fall back explicitly to cache, then atomically render outputs."""
    now = now or datetime.now(UTC).date()
    config = load_config(root / "dashboard.toml")
    cache_path = safe_path(root, config["dashboard"]["cache_path"])
    history_path = safe_path(root, config["dashboard"]["history_path"])
    history = load_history(history_path)
    stale = False
    cached_on = None
    try:
        snapshot = fetch_snapshot(config, client or GitHubClient())
        cache_text = cache_contents(snapshot, now)
    except ApiError as exc:
        if not cache_path.is_file():
            raise DashboardError(f"{exc}; no last-known-good cache exists at {cache_path}") from exc
        snapshot, cached_on = validate_cache(
            read_json(cache_path, "dashboard cache"),
            cache_path,
            config["project"]["github_org"],
        )
        stale = True
        cache_text = None
        print(f"warning: {exc}; using cached snapshot from {cached_on}", file=sys.stderr)

    outputs = build_outputs(
        root,
        config,
        snapshot,
        history,
        now,
        stale=stale,
        cache_date=cached_on,
    )
    if cache_text is not None:
        outputs[cache_path] = cache_text
    for path, content in outputs.items():
        atomic_write(path, content)
    print(
        f"dashboard {'stale' if stale else 'current'}: "
        f"{len(snapshot['modules'])} modules; updated {len(outputs)} generated files"
    )


def main(argv: list[str] | None = None) -> int:
    """Run dashboard generation."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("render", help="fetch public GitHub data and refresh generated files")
    guard_parser = subparsers.add_parser(
        "guard", help="reject changes outside the generated-path allowlist"
    )
    guard_parser.add_argument("--committed", action="store_true")
    subparsers.add_parser("commit-message", help="print the exact commit message for generated changes")
    control_parser = subparsers.add_parser(
        "configure", help="update the central dashboard configuration"
    )
    control_parser.add_argument("--started-on", required=True)
    control_parser.add_argument("--github-org", required=True)
    control_parser.add_argument("--module-topic", required=True)
    control_parser.add_argument("--ledger-topic", required=True)
    control_parser.add_argument("--ledger-path", required=True)
    control_parser.add_argument("--currency", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "render":
            refresh()
        elif args.command == "guard":
            guard_generated_paths(args.committed)
            print("generated-path guard ok")
        elif args.command == "commit-message":
            write_commit_message()
        elif args.command == "configure":
            update_control_config(
                ROOT,
                started_on=args.started_on,
                github_org=args.github_org,
                module_topic=args.module_topic,
                ledger_topic=args.ledger_topic,
                ledger_path=args.ledger_path,
                currency=args.currency,
            )
    except DashboardError as exc:
        print(f"dashboard error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
