# nexus

Sky-Rocket-Production's public control plane: project uptime, cumulative costs and
revenue, and star history for every repository tagged `srp-module`.

Profiles: **Automation or CI**; **Command-line or developer tool**. Every shared
repository rule is in
[`Sky-Rocket-Production/.github/docs`](https://github.com/Sky-Rocket-Production/.github/tree/main/docs);
this repository adds only the dashboard data contract below.

<p align="center">
  <a href="https://github.com/Sky-Rocket-Production/nexus/actions/workflows/ci.yml"><img src="https://github.com/Sky-Rocket-Production/nexus/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

## Mission dashboard

<!-- BEGIN GENERATED: dashboard -->
**Data status:** current as of `2026-12-11`.

**Project uptime:** 192 hours since 2026-12-03 (UTC date boundary).
**Discovered modules:** 2.
**Financial source:** [Sky-Rocket-Production/vault](https://github.com/Sky-Rocket-Production/vault).

![Project uptime in hours](data/dashboard/uptime.svg)

![Cumulative costs, revenue, and net profit](data/dashboard/finance.svg)

![Historical stars for discovered module repositories](data/dashboard/stars.svg)

<details>
<summary>Tracked public modules</summary>

| Repository | Stars | Status |
| --- | ---: | --- |
| [fuel](<https://github.com/Sky-Rocket-Production/fuel>) | 0 | Active |
| [vault](<https://github.com/Sky-Rocket-Production/vault>) | 0 | Active |

</details>
<!-- END GENERATED: dashboard -->

## Keeping the dashboard current

The [`refresh-metrics` workflow](.github/workflows/refresh-metrics.yml) discovers
public repositories tagged `srp-module`, reads the public ledger tagged
`srp-ledger`, and refreshes the generated charts and this README. The
[`nexus-control` workflow](.github/workflows/nexus-control.yml) is the GitHub-native
control plane for configuration and manual refreshes.

Configure the dashboard in [`dashboard.toml`](dashboard.toml); the data contract
is in [`docs/dashboard-contract.md`](docs/dashboard-contract.md), and operating
instructions are in [`docs/control-plane.md`](docs/control-plane.md).

## Contributing

Read [`CONTRIBUTING.md`](CONTRIBUTING.md) and the shared rules before opening a
pull request. CI runs:

```bash
python3 -m unittest scripts/test_dashboard.py
```

## License

MIT; see [`LICENSE`](LICENSE).
