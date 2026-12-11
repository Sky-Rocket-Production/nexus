# Contributing

Follow the shared contribution and commit rules in
[`Sky-Rocket-Production/.github/docs`](https://github.com/Sky-Rocket-Production/.github/tree/main/docs).
This repository-specific guide covers only the dashboard.

## Dashboard changes

- Follow [`docs/dashboard-contract.md`](docs/dashboard-contract.md) for public
  inputs and generated outputs.
- Regenerate tracked dashboard files with `python3 scripts/dashboard.py render`;
  do not edit generated charts or README content by hand.
- Add focused tests for behavior changes and run
  `python3 -m unittest scripts/test_dashboard.py`.
- Workflows must keep their permissions narrow and pin actions to full commit
  SHAs.

The tests use synthetic fixtures and do not call GitHub or read live financial
data.
