# Google Docs and GitHub checks

These commands are optional. The bootstrap and Drive desktop workflow still work without API credentials.

## Native Google Docs

Enable Google Docs API in your Google Cloud project. Obtain a short-lived user OAuth access token in your own environment, using the Docs scope and an account that can edit the test document. For example, an approved Desktop OAuth client can be used with Google Cloud CLI:

```bash
gcloud auth application-default login \
  --client-id-file="/path/outside/workspace/client.json" \
  --scopes="https://www.googleapis.com/auth/documents"
```

Use a disposable document. The Docs scope can apply to other documents your account can edit, so only use it where your authorization allows. Keep credentials outside the workspace. Assign the token without printing it or adding it to the command history:

```bash
export AIWORKSPACE_GOOGLE_ACCESS_TOKEN="$(gcloud auth application-default print-access-token)"
python3 aiworkspace.py docs-read DOCUMENT_ID
```

The output includes the extracted document text (across paragraphs, tables, and table-of-contents blocks) and an opaque revision. For documents with multiple or nested tabs, list all tabs with `--all-tabs` or target a specific tab with `--tab TAB_ID`:

```bash
python3 aiworkspace.py docs-read DOCUMENT_ID --all-tabs
python3 aiworkspace.py docs-read DOCUMENT_ID --tab TAB_ID
```

Use protected local output or a test document. Copy only the revision into the next command:

```bash
printf '%s\n' 'Next action: review the draft.' |
  python3 aiworkspace.py docs-append DOCUMENT_ID --revision REVISION_FROM_READ
unset AIWORKSPACE_GOOGLE_ACCESS_TOKEN
```

Pass `--tab TAB_ID` to `docs-append` when the document has more than one tab. The append inserts plain text at the end of the target tab with `requiredRevisionId`, preserves existing rich elements (tables, inline objects, links, horizontal rules), and verifies on readback that both the rich element structure and the resulting text match. HTTP 401, 403, and 404 responses surface explicit permission or not-found errors. The CLI does not change sharing or create OAuth permissions.

## Local Google Drive discovery

To list locally mounted Google Drive for desktop roots (and surface permission errors on inaccessible mount points without writing):

```bash
python3 aiworkspace.py discover-drive
python3 aiworkspace.py doctor --discover-drive
```

## GitHub pull request status and cross-repository queue

Authenticate GitHub CLI with an account allowed to read the repository. Then run:

```bash
gh auth status
python3 aiworkspace.py pr-status owner/repository 42
```

The report includes the head SHA, draft and mergeability fields, and the checks returned for that PR by GitHub CLI. Empty checks mean no checks were reported.

To inspect open pull requests across every GitHub repository linked in `10 Projects/*` (or explicit `--repo` targets) in one read-only report:

```bash
python3 aiworkspace.py pr-queue "$workspace"
python3 aiworkspace.py pr-queue --repo owner/repository
```

Each PR entry records its exact 40-character `headRefOid`, `checksReported`, and `checksState` (`failing`, `pending`, `passing`, or `no_checks` along with the per-check outcome lists). When `report --include-github` runs, both Markdown and `--json` outputs distinguish failing checks (surfaced as blockers even when checks are returned), pending checks, passing check sets, and heads with no checks reported, while preserving partial repository results if GitHub CLI cannot read one of the linked repositories. If GitHub CLI lacks read access to one repository, `pr-queue` keeps the remaining repositories in the JSON output, marks `"complete": false`, records the permission error on the affected repository, and exits with status `1`. None of the GitHub commands start, rerun, merge, or close anything.
