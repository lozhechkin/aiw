# External acceptance checklist

Use a computer and accounts controlled by the tester. Use a new workspace folder and a disposable GitHub repository initialized with a README. Use synthetic content for the pilot.

## 1. New computer

1. Check `python3 --version` (3.9 or later) and `git --version`.
2. Sign in to Google Drive for desktop and locate a synced folder. Sign in to GitHub and create the test repository. Approve Git authentication on this computer if required.
3. Open Git Bash or a Bash terminal and clone the public release into a new temporary directory:

   ```bash
   aiw_release_dir="$(mktemp -d)" &&
     git clone --depth 1 --branch v0.2.0 https://github.com/lozhechkin/aiw.git "$aiw_release_dir" &&
     cd "$aiw_release_dir" &&
     git rev-parse HEAD
   ```

   For v0.2.0, verify that the printed SHA is `99561a66a7221980fbc6d2384dfa26516e96c3df`. In the same terminal, run the [README setup commands](../README.md#quick-start-with-drive-and-github) with your own synced folder and disposable repository. Save the tag, SHA, Python and Git versions, OS, and the outputs of `doctor` and `check`.
4. Rerun the same `setup` command. Verify that the existing project and checkout are reused and that a marker you added to `HANDOFF.md` is still there.

## 2. New account

1. From another signed-in client, open the tester's Drive workspace and verify the marker in `HANDOFF.md`. Record which account role and sync method were used without including an email address.
2. Follow [the PR walkthrough](QUICKSTART.md#open-a-change-in-github). Record the PR URL and exact head SHA. Leave the PR open.
3. In the first assistant, save the PR URL, head SHA, a one-line result and one review question in `HANDOFF.md`. Read the saved file back from Drive or a second synced client. If manual saving was needed, record that step.

## 3. New model or client

Open a fresh chat in a different model or client. Provide the workspace instructions and the saved project documents via an authorized connection or attachments. Ask it to name the PR, exact SHA and review question and to suggest one relevant check. Do not recap the first chat. Compare its answer to the handoff and record the access mode and any manual transfer.

The external pilot passes when all three checks have evidence. Report each as pass, fail, or unverified, with the failing step and the exact error if available. A local repeat-install test gives evidence for the bootstrap; account authorization, Drive readback and continuation in a different client each need their own evidence.

Owner actions are sign-in and consent, choosing the local Drive folder and test repository, and opening the second client. Use the same test artifacts through the run. The native Docs API is optional for this checklist. For a side-by-side comparison of commands in `v0.2.0` versus `main` and a temporary-directory `setup` rerun rehearsal, see [clean-install rehearsal](CLEAN-INSTALL-REHEARSAL.md).

## 4. Signed release and `aiwa` package verification (1.0 gate)

Before marking a 1.0 distribution ready on a clean machine:

1. Verify the downloaded release directory (`SHA256SUMS`, detached OpenSSH `SHA256SUMS.ssig`, exact artifact inventory, and wheel `RECORD` integrity) against the pinned `allowed_signers` file outside the release directory:

   ```bash
   python3 aiworkspace.py release-verify "$dist_dir" \
     --allowed-signers "$allowed_signers" \
     --signer-identity "$signer_identity" \
     --json
   ```

2. Install the verified wheel offline into a fresh virtual environment and confirm the `aiwa` console script runs `doctor --json --hints`, `check`, and `skills-verify` cleanly:

   ```bash
   python3 -m pip install --no-index --find-links "$dist_dir" aiwa
   aiwa --version
   aiwa doctor --root "$workspace" --json --hints
   aiwa check "$workspace"
   ```

See [signed release distribution](RELEASE-DISTRIBUTION.md) and [frozen v1 schemas](SCHEMAS-V1.md) for the exact offline verification and migration guarantees.
