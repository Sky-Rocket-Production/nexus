# Changelog

Notable user-facing changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); releases use [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Establish Nexus as the organisation's central control plane with a space-themed public dashboard.
- Add an automatically refreshed public dashboard for project uptime, finance, and module repository stars.
- Discover module and ledger repositories from organisation topics instead of a maintained repository roster.

### Changed

- Store dashboard start and refresh dates without clock timestamps; calculate uptime from the UTC date boundary.
