# Second development handoff

Receiver: antigravity. Public repository: lozhechkin/aiw. Baseline: `96ee25c1b6cb24b957e478a568f4eb1dc7c867f4`. The [first six items](RELEASE-EVIDENCE.md) have results. This batch builds on the merged inbox, voice, task and deployment commands. Compare each item with current main and open PRs at pickup. Where the requested behavior already exists, provide its commit and a passing acceptance case instead of opening a duplicate PR.

## First priority: safe site updates

Use disposable local sites for both items. Deliver the two related deploy changes together if that avoids overlapping edits.

| ID | Outcome | Acceptance |
| --- | --- | --- |
| DEV-07 | Preserve an operator's legitimate edits made while a site update is being staged. Follow up on the [deployment review](https://github.com/lozhechkin/aiw/pull/25#issuecomment-7546057382). | An ordinary update completes. When a managed site's former contents change during staging, abort the switch safely, keep those edits accessible and identify the recovery location if necessary. A repeat preserves the recovery copy. |
| DEV-08 | Keep a previously readable site accessible to its serving account across a directory replacement. | On POSIX, show permission bits before and after a managed update and verify that the supported serving permissions persist. Cover a restrictive destination as well as a shared-readable one, without broadening access by default. Document the first-deploy behavior and platform limits. |

## Second priority: continue work across clients

| ID | Outcome | Acceptance |
| --- | --- | --- |
| DEV-09 | Provide a single read-only lookup for a known GitHub handoff by PR and exact request revision, reusing inbox-check and its trust rules. | Offline fixtures distinguish pending, acknowledged, verified result, unavailable result, and superseded request. An answer for an old revision never completes the current one. Report the result link when verified. |
| DEV-10 | Rehearse resuming a three-item worklist in a new local session after an interruption. Reuse the task and handoff files already shipped. | A is finished, B has a recorded external result but no local completion, C is pending. A fresh process reconciles B and completes C. A second run creates no duplicate evidence or tasks. Show the commands and observations. |
| DEV-11 | Make a project status card usable on a phone. Extend existing start/report data with the selected project's key document links, last recorded update, open work, blocker and next action. | From a two-project fixture, render just the selected project's card. Its links match PROJECT.md, missing dates are explicit, and the same inputs produce the same output. Exclude machine-local paths from the shareable card. |
| DEV-12 | Provide a one-page read-only index of project status cards for an explicitly selected set of projects. Depends on DEV-11. | With three synthetic projects and two selected, list only those two, link their cards, identify stale or missing status using a documented rule, and show the observation time separately from project update time. |
| DEV-13 | Show how a user can finish a mobile voice discussion and reopen its result by ID on a different client. Build on the existing voice-handoff exercise. | Give a copyable, device-neutral acceptance script: find the result by ID without pasting the transcript, verify its contents, then replay the same ID. Run the file-based portion in a clean workspace. Mark actual microphone, mobile-client and Drive evidence separately when unavailable. |
| DEV-14 | Simplify read-only project inbox setup on an existing installation. Preserve the selected sender, receiver, repository and branch for later sessions using the project's existing configuration. | In a temporary workspace enable the configured inbox twice, read the settings back, and start a fresh process. Offline discovery uses the same settings. Other projects stay local, and previewing a change of receiver shows the difference before applying it. |

## Third priority: portable skills and installation

Use one invented skill and an ordinary local directory as the mirror fixture. These items exercise the distribution format; live providers and private personal skills are outside this batch.

| ID | Outcome | Acceptance |
| --- | --- | --- |
| DEV-15 | Build one portable skills bundle from selected SKILL.md directories and their referenced resources. | Include a synthetic skill with an auxiliary file. Two builds from the same revision have matching digests. The manifest maps every included file to its relative path and SHA-256. |
| DEV-16 | Install or update that bundle locally with a preview of changes. Depends on DEV-15. | First install succeeds; repeating it writes nothing. Reject a checksum mismatch before changing installed files. A user-modified file is preserved and reported on update. |
| DEV-17 | Generate a readable single-file Markdown mirror of the same bundle for assistants that can read documents. Depends on DEV-15. | The mirror identifies the exact revision and every skill and resource. A fresh reader can retrieve a known synthetic phrase and verify it against the bundle. Same inputs give identical output. No live Drive upload is part of this test. |
| DEV-18 | Write and exercise a single onboarding path from a blank computer profile to a reopened project result. Reuse the existing installer, doctor, checkout discovery, inbox instructions and external acceptance guide. | In a fresh temporary user configuration, start a project, save a handoff, then reopen it in a second process. Repeat setup without losing edits. Publish copyable commands, point out each actual sign-in boundary, and distinguish simulated steps from verified account/device behavior. |

## Delivery and resumption

Follow the [project inbox procedure](ASSISTANTS.md#pick-up-a-handoff-from-another-assistant). ACK this request once on its original PR. Keep that PR's head stable. Work on one non-overlapping change at a time; when blocked, record the reason and move to an independent item. Put code, regression tests and English instructions in ordinary implementation PRs. Test against the current public main in a temporary workspace using synthetic data. Existing permissions apply; this batch requests no live deployments, paid calls, credentials, releases, or enabled schedules.

Keep an evidence index for DEV-07 through DEV-18 with PR, commit, test result and any remaining dependency per item. Before a retry read that index and the original discussion. Return the final same-repository evidence commit on the original PR using the existing WP58 RESULT format. Codex checks the index against merged commits. A blocked or partially verified item stays visible.
