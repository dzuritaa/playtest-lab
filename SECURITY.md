# Security Policy

Playtest Lab is a privacy-focused telemetry and review server. We treat security and privacy defects—especially anything affecting authentication, tenant isolation, log scrubbing, retention enforcement, or accidental PII exposure—as high priority.

## Supported Versions

| Version | Supported |
|---|---|
| `0.10.0-beta.3` / `0.10.0-beta.2` / `main` | Yes (pre-release) |
| `0.9.0-beta` | Yes |
| Older snapshots / `gtc-web` extraction precursors | No |

## Reporting a Vulnerability

**Do not open a public GitHub issue for security or privacy vulnerabilities.**

Report vulnerabilities privately through GitHub Security Advisories for this repository:

- <https://github.com/dzuritaa/playtest-lab/security/advisories/new>

Include:

- A description of the issue and its security or privacy impact.
- Steps to reproduce, affected endpoints/files, and any minimal payload or configuration needed.
- Your assessment of severity and any suggested mitigation.

## What to Expect

- **Acknowledgement:** Within 3 business days.
- **Triage & fix plan:** Within 7 business days once reproduced.
- **Coordinated disclosure:** We will coordinate a fix and release advisory credit (if desired) before public disclosure.

## Threat Model & Scope Notes

For the full threat model—including trust boundaries, why `collection_id` is a public write key in shipped builds, optional `Origin` handling (`require_browser_origin`), and mitigations against fabricated data and quota flooding—see [docs/threat-model.md](docs/threat-model.md).

- Do not test against third-party hosted Playtest Lab deployments without permission—reproduce locally using this repository.
- Because `collection_id`, `build_id`, and `round_id` are embedded in shipped game builds, discovering them in a build is expected behavior, not a secret leak; `collection_id` never grants read access.
- Free-text player comments (`comment.text`) are conservatively redacted for emails, phone numbers, URLs, and UUIDs (`apps/playtests/comments.py`) and can be disabled per round (`comments_enabled=False`), but regex redaction cannot guarantee anonymous arbitrary prose. Reports about bypasses of the documented redaction patterns (emails, phone numbers, URLs, UUIDs) are welcome.
