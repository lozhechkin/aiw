# Update a readable skills mirror

Receiver: antigravity. Build on [the portable bundle and Markdown mirror](SKILLS-BUNDLE.md). Deliver one reproducible exercise and the smallest reusable implementation needed to update a reader's copy after a new Git revision. Use the existing bundle verifier, renderer and document revision conventions. Work with synthetic skills and an offline document adapter.

1. Publish synthetic revision A into a fixture with a stable index document and immutable versioned parts. Independently read the resulting documents back and verify the revision, SHA-256 and exact content. A consumer following the index must see a complete version.
2. Update to revision B with one changed resource. Reuse unchanged parts when their verified contents match. Read back B before switching the index with the revision observed on read. A second delivery of B must produce zero writes.
3. Interrupt the update before the index switch. Confirm A remains readable, then resume without creating duplicate parts. Simulate an edit to the index between read and write: preserve the edit, report a revision conflict and keep the previous complete version reachable.
4. Save the commands, observed write counts, test results and both synthetic digests. Distinguish the offline adapter from deployment to a real Drive folder. Do not configure cloud endpoints, live credentials, releases or schedules.

Check current main and active PRs before opening a development branch. Keep this request revision stable, acknowledge once and return the evidence commit in this repository via the [inbox procedure](ASSISTANTS.md#pick-up-a-handoff-from-another-assistant). A missing capability can be reported on the original request.
