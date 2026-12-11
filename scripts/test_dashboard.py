"""Observable dashboard rendering and input-contract tests."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from scripts.dashboard import (
    ApiError,
    DashboardError,
    GitHubClient,
    build_outputs,
    cache_contents,
    parse_ledger,
    refresh,
    render_svg,
    replace_generated_section,
    select_repositories,
    update_control_config,
    write_commit_message,
)


class DashboardRenderingTests(unittest.TestCase):
    """Exercise generated files using synthetic public inputs."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "README.md").write_text(
            "# Nexus\n\n<!-- BEGIN GENERATED: dashboard -->\nplaceholder\n"
            "<!-- END GENERATED: dashboard -->\n",
            encoding="utf-8",
        )
        self.config = {
            "project": {
                "name": "Sky-Rocket-Production",
                "started_on": "2026-12-03",
                "github_org": "Sky-Rocket-Production",
            },
            "discovery": {
                "module_topic": "srp-module",
                "ledger_topic": "srp-ledger",
            },
            "ledger": {
                "path": "ledger.jsonl",
                "contract_version": 1,
            },
            "dashboard": {
                "currency": "USD",
                "history_path": "data/dashboard/stars.jsonl",
                "cache_path": "data/dashboard/cache.json",
            },
        }
        self.snapshot = {
            "modules": [
                {
                    "id": "101",
                    "name": "vibe-coding",
                    "full_name": "Sky-Rocket-Production/vibe-coding",
                    "html_url": "https://github.com/Sky-Rocket-Production/vibe-coding",
                    "stars": 12,
                    "archived": False,
                    "default_branch": "main",
                }
            ],
            "ledger": {
                "repository": "Sky-Rocket-Production/treasury",
                "entries": [
                    {"date": "2026-12-09", "type": "cost", "amount_cents": 1250},
                    {"date": "2026-12-10", "type": "revenue", "amount_cents": 5000},
                ],
            },
        }

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_render_writes_readme_charts_and_daily_star_history(self) -> None:
        outputs = build_outputs(
            self.root,
            self.config,
            self.snapshot,
            [],
            date(2026, 12, 11),
        )

        self.assertIn(self.root / "README.md", outputs)
        self.assertIn(self.root / "data/dashboard/finance.svg", outputs)
        self.assertIn(self.root / "data/dashboard/stars.svg", outputs)
        readme = outputs[self.root / "README.md"]
        self.assertIn("Project uptime:** 192 hours", readme)
        self.assertIn(
            "[vibe-coding](<https://github.com/Sky-Rocket-Production/vibe-coding>)",
            readme,
        )
        self.assertIn("finance.svg", readme)
        self.assertIn("2026-12-11", outputs[self.root / "data/dashboard/stars.jsonl"])
        self.assertNotRegex("\n".join(outputs.values()), r"\b\d{1,2}:\d{2}")
        cache = cache_contents(self.snapshot, date(2026, 12, 11))
        self.assertIn('"refreshed_on": "2026-12-11"', cache)
        self.assertNotRegex(cache, r"\b\d{1,2}:\d{2}")
        finance = outputs[self.root / "data/dashboard/finance.svg"]
        self.assertIn("Net profit", finance)
        self.assertIn("Cumulative finance", finance)

    def test_stale_render_does_not_add_a_new_star_observation(self) -> None:
        history = [
            {
                "date": "2026-12-10",
                "repository_id": "101",
                "repository": "vibe-coding",
                "stars": 11,
            }
        ]
        outputs = build_outputs(
            self.root,
            self.config,
            self.snapshot,
            history,
            date(2026, 12, 11),
            stale=True,
            cache_date="2026-12-10",
        )

        history_lines = outputs[self.root / "data/dashboard/stars.jsonl"].splitlines()
        self.assertEqual(len(history_lines), 2)
        self.assertIn("generated_by", history_lines[0])
        self.assertIn('"repository_id":"101"', history_lines[1])
        self.assertIn("Data status:** stale", outputs[self.root / "README.md"])

    def test_missing_ledger_renders_explicit_unavailable_state(self) -> None:
        snapshot = {**self.snapshot, "ledger": None}
        outputs = build_outputs(
            self.root,
            self.config,
            snapshot,
            [],
            date(2026, 12, 11),
        )

        self.assertIn("no repository currently publishes", outputs[self.root / "README.md"])
        self.assertIn("No public repository is tagged srp-ledger", outputs[self.root / "data/dashboard/finance.svg"])

    def test_duplicate_readme_markers_are_rejected(self) -> None:
        with self.assertRaisesRegex(DashboardError, "exactly one"):
            replace_generated_section(
                "<!-- BEGIN GENERATED: dashboard --><!-- END GENERATED: dashboard -->"
                "<!-- BEGIN GENERATED: dashboard -->",
                "replacement",
            )

    def test_repository_selection_uses_topic_and_stable_id(self) -> None:
        repositories = [
            {
                "id": 101,
                "name": "vibe-coding",
                "full_name": "Sky-Rocket-Production/vibe-coding",
                "topics": ["srp-module"],
                "stargazers_count": 12,
            },
            {
                "id": 102,
                "name": "nexus",
                "full_name": "Sky-Rocket-Production/nexus",
                "topics": ["control-plane"],
                "stargazers_count": 0,
            },
        ]
        modules = select_repositories(repositories, "srp-module")
        self.assertEqual([module["id"] for module in modules], ["101"])

    def test_chart_grows_its_legend_for_many_repositories(self) -> None:
        modules = [
            {
                "id": str(index),
                "name": f"module-{index}",
                "full_name": f"Sky-Rocket-Production/module-{index}",
                "html_url": f"https://github.com/Sky-Rocket-Production/module-{index}",
                "stars": index,
                "archived": False,
                "default_branch": "main",
            }
            for index in range(12)
        ]
        outputs = build_outputs(
            self.root,
            self.config,
            {"modules": modules, "ledger": None},
            [],
            date(2026, 12, 11),
        )

        chart = outputs[self.root / "data/dashboard/stars.svg"]
        self.assertIn('viewBox="0 0 1000 462"', chart)
        self.assertIn("module-11", chart)

    def test_chart_series_share_a_calendar_date_axis(self) -> None:
        chart = render_svg(
            "Stars",
            "Sample history",
            [
                {
                    "name": "first",
                    "color": "#46d9e6",
                    "values": [("2026-01-01", 0), ("2026-01-03", 2)],
                },
                {
                    "name": "later",
                    "color": "#ff6b9a",
                    "values": [("2026-01-02", 1), ("2026-01-03", 2)],
                },
            ],
        )

        self.assertIn('d="M 95.0 335.0 L 965.0 78.0"', chart)
        self.assertIn('d="M 530.0 206.5 L 965.0 78.0"', chart)

    def test_dashboard_commit_message_credits_only_the_automation_app(self) -> None:
        output = StringIO()
        with (
            patch("scripts.dashboard.guard_generated_paths"),
            patch("scripts.dashboard.changed_paths", return_value=["README.md"]),
            redirect_stdout(output),
        ):
            write_commit_message()

        self.assertIn(
            "Co-authored-by: sky-rocket-automation-agent[bot] "
            "<365833153+sky-rocket-automation-agent[bot]@users.noreply.github.com>",
            output.getvalue(),
        )
        self.assertNotIn("Copilot", output.getvalue())

    def test_render_uses_last_good_cache_after_api_failure(self) -> None:
        (self.root / "dashboard.toml").write_text(
            (Path(__file__).resolve().parents[1] / "dashboard.toml").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )
        (self.root / "data/dashboard").mkdir(parents=True)
        cache = {
            "modules": self.snapshot["modules"],
            "ledger": self.snapshot["ledger"],
        }
        (self.root / "data/dashboard/cache.json").write_text(
            cache_contents(cache, date(2026, 12, 10)),
            encoding="utf-8",
        )

        class OfflineClient:
            def list_public_repositories(self, org: str) -> list[dict]:
                raise ApiError("temporary API failure")

        refresh(
            self.root,
            date(2026, 12, 11),
            client=OfflineClient(),
        )

        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn("Data status:** stale", readme)
        self.assertTrue((self.root / "data/dashboard/stars.svg").is_file())


class ControlConfigurationTests(unittest.TestCase):
    """Keep central workflow configuration valid and reversible."""

    def test_update_control_config_writes_a_valid_control_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = update_control_config(
                root,
                started_on="2026-12-03",
                github_org="Sky-Rocket-Production",
                module_topic="srp-module",
                ledger_topic="srp-ledger",
                ledger_path="ledger.jsonl",
                currency="USD",
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn('github_org = "Sky-Rocket-Production"', text)
            self.assertIn('module_topic = "srp-module"', text)
            self.assertIn('contract_version = 1', text)

    def test_update_control_config_rejects_invalid_organisation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(DashboardError, "github_org"):
                update_control_config(
                    Path(temporary),
                    started_on="2026-12-03",
                    github_org="../unsafe",
                    module_topic="srp-module",
                    ledger_topic="srp-ledger",
                    ledger_path="ledger.jsonl",
                    currency="USD",
                )

    def test_update_control_config_rejects_invalid_start_date(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(DashboardError, "project.started_on"):
                update_control_config(
                    Path(temporary),
                    started_on="not-a-date",
                    github_org="Sky-Rocket-Production",
                    module_topic="srp-module",
                    ledger_topic="srp-ledger",
                    ledger_path="ledger.jsonl",
                    currency="USD",
                )


class RepositoryConventionsTests(unittest.TestCase):
    """Keep clock-formatted values out of tracked repository content."""

    def test_tracked_files_contain_no_clock_formatted_values(self) -> None:
        result = subprocess.run(
            [
                "git",
                "grep",
                "-n",
                "-I",
                "-E",
                r"(^|[^0-9])[0-9]{1,2}:[0-9]{2}(:[0-9]{2})?([^0-9]|$)|T[0-9]{2}:[0-9]{2}",
            ],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1, result.stdout)


class LedgerContractTests(unittest.TestCase):
    """Reject ambiguous or unsupported finance records."""

    def test_ledger_parses_integer_minor_units_and_omits_descriptions(self) -> None:
        entries = parse_ledger(
            '{"schema_version":1,"date":"2026-12-10","type":"cost","amount_cents":1250,'
            '"currency":"USD","description":"private note"}\n',
            "USD",
        )
        self.assertEqual(
            entries,
            [{"date": "2026-12-10", "type": "cost", "amount_cents": 1250}],
        )

    def test_ledger_rejects_negative_amounts(self) -> None:
        with self.assertRaisesRegex(DashboardError, "non-negative integer"):
            parse_ledger(
                '{"schema_version":1,"date":"2026-12-10","type":"cost","amount_cents":-1,"currency":"USD"}',
                "USD",
            )

    def test_ledger_rejects_other_currencies(self) -> None:
        with self.assertRaisesRegex(DashboardError, "currency must be USD"):
            parse_ledger(
                '{"schema_version":1,"date":"2026-12-10","type":"cost","amount_cents":100,"currency":"EUR"}',
                "USD",
            )

    def test_ledger_rejects_an_unsupported_contract_version(self) -> None:
        with self.assertRaisesRegex(DashboardError, "schema_version must be 1"):
            parse_ledger(
                '{"schema_version":2,"date":"2026-12-10","type":"cost",'
                '"amount_cents":100,"currency":"USD"}',
                "USD",
            )


class GitHubPaginationTests(unittest.TestCase):
    """Keep organization discovery complete across API pages."""

    def test_repository_listing_follows_the_next_link(self) -> None:
        class Response:
            def __init__(self, content: bytes, link: str | None = None):
                self.content = content
                self.headers = {"Link": link} if link else {}

            def __enter__(self) -> Response:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self, _size: int = -1) -> bytes:
                return self.content

        first = Response(
            b'[{"id":1}]',
            '<https://api.github.com/orgs/Sky-Rocket-Production/repos?page=2>; rel="next"',
        )
        second = Response(b'[{"id":2}]')
        with patch("scripts.dashboard.urllib.request.urlopen", side_effect=[first, second]):
            repositories = GitHubClient(token="test").list_public_repositories(
                "Sky-Rocket-Production"
            )
        self.assertEqual([repo["id"] for repo in repositories], [1, 2])

    def test_api_token_is_not_sent_to_lookalike_hosts(self) -> None:
        client = GitHubClient(token="not-a-real-token")
        with patch("scripts.dashboard.urllib.request.urlopen") as open_url:
            with self.assertRaisesRegex(ApiError, "approved HTTPS hosts"):
                client._request("https://api.github.com.attacker.example/repos")
        open_url.assert_not_called()


if __name__ == "__main__":
    unittest.main()
