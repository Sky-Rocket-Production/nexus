# Security Policy

## Supported versions

Only the latest commit on `main` is supported.

## Reporting a vulnerability

Report vulnerabilities privately through **Security → Report a vulnerability** in this repository's GitHub Security Advisories. Do not report security issues in public issues or pull requests. The maintainer will acknowledge a report within five business days and coordinate a fix before disclosure.

## What counts as a vulnerability here

- Exposure of a workflow token, signing key, or other credential.
- A workflow permission or write path that exceeds the dashboard's documented scope.
- Unsafe handling of GitHub API data or the published ledger.

## Do not commit secrets

The repository contains dashboard code, public generated metrics, and configuration without credentials. It must not contain private keys, access tokens, local configuration, or secret values. Workflows obtain API credentials from their runtime environment.
