# Skills mirror update and recovery evidence (PR #63)

- **Source handoff PR:** https://github.com/lozhechkin/aiw/pull/63
- **Pinned request head SHA:** `77601cf35069e8e05ea80f8e00d93e60ca3e01ec`
- **Designated receiver:** `antigravity`
- **Acknowledgment of the pinned request:** https://github.com/lozhechkin/aiw/pull/63#issuecomment-7556484290 (`WP58 ACK 77601cf35069e8e05ea80f8e00d93e60ca3e01ec`)
- **Reusable implementation:** `skills_mirror.py` (registered in `pyproject.toml` `py-modules`)
- **Automated regression suite:** `tests/test_skills_mirror_update.py`

The original implementation was committed on 2026-12-09 at 16:41:46 UTC as `ccb335be9c494307d3676592215808a03d6e1ae4`. At 16:44:57 UTC the receiver posted the result on PR #63, linking request `77601cf35069e8e05ea80f8e00d93e60ca3e01ec` to that implementation. The fixture recovery and concurrent-writer checks were added afterward. [Published WP58 RESULT](https://github.com/lozhechkin/aiw/pull/63#issuecomment-7558700041)

## Design summary

`skills_mirror.py` builds directly on `skills_bundle.verify_skills_bundle`, `skills_bundle.render_skills_mirror`, `markdown_docs` table parsing/escaping, and `integrations.py` document ID and `required_revision` conventions:

1. **Stable index + immutable content-addressed parts:** Each resource file in a verified portable bundle is rendered into an immutable document `part-<sha256(rel_path + "\0" + file_sha256)>` carrying lossless byte length, SHA-256, encoding (`utf-8` or `base64`), and trailing-newline count. The stable index document (`skills-mirror-index`) records the bundle `revision`, `bundleDigest`, `mirrorDigest`, and the 6-column `Versioned parts` table.
2. **Verified reuse and readback before index switch:** On update, `publish_skills_mirror` reads the current index and records `observedIndexRevision`, verifies any already-present `part-*` documents before reusing them (`0` writes for unchanged or previously staged parts), writes only missing `part-*` documents (`required_revision=None`), and independently reads back and verifies all target parts, `bundleDigest`, and `mirrorDigest` **before** switching `skills-mirror-index` with `required_revision=observedIndexRevision`.
3. **Zero-write idempotency, interruption safety, and conflict preservation:** Repeating an already-published revision verifies readback and performs `0` writes. Stopping before the index switch leaves the previous version complete and readable; resuming reuses the staged part without creating duplicate parts. If the index is edited concurrently between read and write (or already contains unacknowledged manual edits), the revision guard raises `RevisionConflictError`, preserves the edit untouched, and keeps the previous complete version reachable through `read`.

## Synthetic digests (Revisions A and B)

Both synthetic bundles contain one synthetic skill (`synthetic-mirror-skill`) with two files:
- `synthetic-mirror-skill/SKILL.md` (`170` bytes, SHA-256 `64fa7bd6897cae41b650f9103ea19032872861a3f0cce7b10e0db4c2cbe93ee4`, part `part-49e3c83e37ad7ad28cd4099e6f3500ac473546798a531eec6795d5fffd6ecc0b`) — **unchanged** across A and B.
- `synthetic-mirror-skill/references/checklist.md` — **changed** from A (`131` bytes, marker `SYNTHETIC-MIRROR-REV-A-7F01`, SHA-256 `11c726175ed2b787088f5677d48fb44372a2d06aef6b8726ec14686dd15c11c8`, part `part-d68cc47244e2e1da97fa1f59fcfd41e374542c7eab69edc43f26f01e1d64acfc`) to B (`148` bytes, marker `SYNTHETIC-MIRROR-REV-B-9D42`, SHA-256 `d050c40c8e6d5ae462d599a7b0b9a40fb7b35b4804b45fd3ecbbc42e90f7c93f`, part `part-bb681ef833638653789dddbef81959b7d6516d0c954c4dc9e1cdcb81df490c42`).

| Synthetic version | `--revision` label | `bundleDigest` (SHA-256) | Single-file `mirrorDigest` (SHA-256) |
| --- | --- | --- | --- |
| **Revision A** | `synthetic-rev-a-1111111111111111111111111111111111111111` | `1b19e21c8da79d062685418d0574a837d77a08f5b1480208508440c4c990b84f` | `6f98da15d801a43e374a33f8cc6a6c23d4fbdbeb52358bf43b128d753a4293fa` |
| **Revision B** | `synthetic-rev-b-2222222222222222222222222222222222222222` | `73c9b283c3a5bd0c6c6ae26868b5456af3f480c984107f9b0504870208035cd2` | `3c2e99a37a1eff612014f35860230dc4b8b5c0899851d1804504139fa4043aff` |

## Reproducible CLI exercise

Run from the repository root using a clean temporary directory (`$WORKDIR`):

```bash
WORKDIR="$(mktemp -d)"

# Generate deterministic synthetic skill trees A and B and build verified portable bundles
python3 - "$WORKDIR" <<'PY'
from pathlib import Path
from tests.test_skills_mirror_update import write_synthetic_skill
import sys

w = Path(sys.argv[1])
write_synthetic_skill(w / "src-a", "A")
write_synthetic_skill(w / "src-b", "B")
PY

python3 aiworkspace.py skills-bundle \
  --skill-dir "$WORKDIR/src-a/synthetic-mirror-skill" \
  --output "$WORKDIR/bundle-a" \
  --revision synthetic-rev-a-1111111111111111111111111111111111111111 \
  --json

python3 aiworkspace.py skills-bundle \
  --skill-dir "$WORKDIR/src-b/synthetic-mirror-skill" \
  --output "$WORKDIR/bundle-b" \
  --revision synthetic-rev-b-2222222222222222222222222222222222222222 \
  --json

# 1. Publish A, read back independently, update to B (reusing unchanged SKILL.md), and repeat B (0 writes)
python3 skills_mirror.py publish "$WORKDIR/bundle-a" "$WORKDIR/mirror-ab" --json
python3 skills_mirror.py read "$WORKDIR/mirror-ab" --json
python3 skills_mirror.py publish "$WORKDIR/bundle-b" "$WORKDIR/mirror-ab" --json
python3 skills_mirror.py read "$WORKDIR/mirror-ab" --json
python3 skills_mirror.py publish "$WORKDIR/bundle-b" "$WORKDIR/mirror-ab" --json

# 2. Interrupt update A -> B before index switch, verify A remains readable, then resume with 0 duplicate parts
python3 skills_mirror.py publish "$WORKDIR/bundle-a" "$WORKDIR/mirror-interrupt" --json
python3 skills_mirror.py publish "$WORKDIR/bundle-b" "$WORKDIR/mirror-interrupt" --interrupt-before-index-switch --json || true
python3 skills_mirror.py read "$WORKDIR/mirror-interrupt" --json
python3 skills_mirror.py publish "$WORKDIR/bundle-b" "$WORKDIR/mirror-interrupt" --json
python3 skills_mirror.py status "$WORKDIR/mirror-interrupt" --json

# 3. Simulate concurrent edit to index between read and write: preserve edit, report conflict, keep A reachable
python3 skills_mirror.py publish "$WORKDIR/bundle-a" "$WORKDIR/mirror-conflict" --json
python3 skills_mirror.py publish "$WORKDIR/bundle-b" "$WORKDIR/mirror-conflict" \
  --simulate-concurrent-index-edit "Editorial hold: keep synthetic revision A pinned during audit." --json || true
python3 skills_mirror.py read "$WORKDIR/mirror-conflict" --json
python3 skills_mirror.py publish "$WORKDIR/bundle-b" "$WORKDIR/mirror-conflict" --json || true

rm -rf "$WORKDIR"
```

## Observed write counts and reader outcomes

| Exercise step | Fixture | Exit code | `partWrites` | `indexWrites` | `publisherWrites` | Adapter writes delta | Cumulative writes | Stored `part-*` docs | Reader-visible revision & outcome |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1a. Publish synthetic revision A | `mirror-ab` | `0` | `2` | `1` | `3` | `3` | `3` | `2` | Complete revision A (`rev-0003-abb8ff688d34`) |
| 1b. Independent `read` of A | `mirror-ab` | `0` | `0` | `0` | `0` | `0` | `3` | `2` | Revision A verified (`SYNTHETIC-MIRROR-REV-A-7F01`, exact SHA-256 & bytes) |
| 2a. Update to revision B (1 changed file) | `mirror-ab` | `0` | `1` | `1` | `2` | `2` | `5` | `3` | Reused `SKILL.md`, read back B, switched index with `rev-0003-abb8ff688d34` -> `rev-0005-e5344dbbee0e` |
| 2b. Independent `read` of B | `mirror-ab` | `0` | `0` | `0` | `0` | `0` | `5` | `3` | Complete revision B verified (`SYNTHETIC-MIRROR-REV-B-9D42`) |
| 2c. Second delivery of B (idempotent) | `mirror-ab` | `0` | `0` | `0` | `0` | `0` | `5` | `3` | Zero writes (`updated: false`) |
| 3a. Seed A, then interrupt update to B before index switch | `mirror-interrupt` | `1` | `1` | `0` | `1` | `1` | `4` | `3` | Stopped after staging & verifying B's changed part; index untouched at A |
| 3b. `read` after interruption | `mirror-interrupt` | `0` | `0` | `0` | `0` | `0` | `4` | `3` | Complete revision A remains readable and verified |
| 3c. Resume update to B | `mirror-interrupt` | `0` | `0` | `1` | `1` | `1` | `5` | `3` | Reused both parts (`0` new part writes, `0` duplicate parts), switched index to B |
| 3d. Seed A, then simulate concurrent index edit during B update | `mirror-conflict` | `1` | `1` | `0` | `1` | `2` (`+1` simulated edit) | `5` | `3` | Reported `revision_conflict` (`expected rev-0003-abb8ff688d34, found rev-0005-bc8a81433d61`) |
| 3e. `read` after revision conflict | `mirror-conflict` | `0` | `0` | `0` | `0` | `0` | `5` | `3` | Edit preserved (`canonicalIndex: false`), complete revision A remains reachable and verified |
| 3f. Retry unguarded `publish` B on edited index | `mirror-conflict` | `1` | `0` | `0` | `0` | `0` | `5` | `3` | Preserved manual edit with `0` writes until `--expected-index-revision` is supplied |

## Test verification results

- `python3 -m unittest tests/test_skills_mirror_update.py -v` -> `6` tests passed (`OK`).
- `python3 -m unittest discover -s tests` -> `82` tests passed (`OK`).

## Offline document adapter vs. deployment to a real Drive folder

- **What `OfflineDocumentAdapter` proves locally:** Models document-level revision tokens (`rev-NNNN-<sha12>`), optimistic write preconditions (`required_revision`, corresponding to Google Docs `writeControl.requiredRevisionId`), deterministic content-addressed part reuse, complete pre-switch readback verification, and write-count accounting entirely in local temporary directories with zero network calls, zero OAuth tokens, and zero cloud accounts.
- **How deployment to a real Google Drive folder or live Google Docs differs:**
  - **Desktop-synced Google Drive folder:** Local filesystem writes sync asynchronously to Google Drive. Multi-file propagation order across clients is eventually consistent rather than atomic, and concurrent edits on another machine produce Drive conflict copies rather than synchronous `requiredRevisionId` rejections unless writes go through an API revision guard.
  - **Live Google Docs / Drive API:** Publishing to live cloud documents requires scoped OAuth credentials, Drive file creation/permission management, mapping logical `part-<sha256>` identifiers to provider-assigned Google Docs `documentId`s, rate-limit handling, and ambiguous-network-timeout recovery (re-reading the remote document before retrying after an uncertain write, as implemented in `integrations.py`).
  - No cloud endpoints, live Drive folders, credentials, releases, or schedules are configured or invoked by this module or pilot.
