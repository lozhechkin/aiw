# Roadmap

The versions below describe priorities and acceptance criteria. Dates will depend on testing and feedback.

| Version | Scope | Ready when |
| --- | --- | --- |
| **0.1** | Drive-backed project files, linked GitHub repositories, local bootstrap, native Docs read and guarded append, a PR and CI report, English documentation, and a two-chat PR pilot | A fresh install can link and clone a repo, and live Docs, PR checks, and the two-chat pilot are verified with fresh accounts |
| **0.2** | Setup diagnostics for Drive paths and GitHub access, versioned project configuration, and a guide for assistants with different connector capabilities | Common setup errors have actionable messages, and two fresh environments pass the same checks |
| **0.3** | Drive discovery and native Docs support for more document structures, plus a read-only cross-repository GitHub queue | Permission failures are visible, rich content survives guarded updates, and queue evidence names each PR head |
| **0.4** | Cross-project task summary, review handoffs, and opt-in scheduled reports | A scheduled run reports what it could verify and survives re-runs without duplicate records |
| **0.5** | Voice workflows and an optional shared deployment pipeline for static sites | A voice session hands off to text with reproducible evidence, and a preview deploy is proven before a production switch |
| **0.6** | Cross-client operations and portable skills: exact-head WP58 lookup (`inbox-lookup`), persistent inbox config (`inbox-config`), phone-friendly status cards and index (`status-card`, `status-index`), portable skills distribution (`skills-bundle`, `skills-install`, `skills-mirror`), `close` and `upgrade`, Python package install (`aiwa`), and two-conversation restart acceptance | A clean package install passes workspace, skills, and status-card checks, and the two-conversation receiver restart pilot completes without duplicate receipts |
| **0.7** | Project lifecycle, archive lookup, and guarded receipt helpers: safe project archiving, cross-archive voice handoff lookup, idempotent WP58 ACK/RESULT posting helpers with readback verification, and non-destructive `doctor` repair guidance | Archiving a project keeps `check` green without data loss, archived voice handoffs remain discoverable, and receipt helpers never post duplicate comments |
| **0.8** | Multi-host sync discovery and team rollups: optional non-Drive workspace discovery guidance, read-only preview-URL deploy adapters, and cross-project dependency and milestone rollups in `report` | Two hosts using different sync backends satisfy the same `check` and `summary` contracts without leaking machine-local paths into shared files |
| **1.0** | Stable public release: frozen v1 schemas (`project.json`, `DEPLOY.json`, skills `manifest.json`) with migration guarantees, full external acceptance across fresh accounts and assistants, signed release distribution, and quickstart parity | Every external gate in [EXTERNAL-ACCEPTANCE.md](EXTERNAL-ACCEPTANCE.md) is verified with live accounts, and upgrading any `0.5+` workspace preserves user files |

Each release should have a clean-install check, a reproducible exercise, and an explicit access model. Integrations are added in stages so a failure in one does not prevent local work. See [CLI-REFERENCE.md](CLI-REFERENCE.md) for the complete command inventory on `main`.
