# Publishing and maintenance

## Credentials and workflows

The public 0BSD repository `duckfudge/eldewrito-dxvk-updater` holds the updater
and publishing scripts. `duckfudge/eldewrito-dxvk` hosts the patch workflow,
patch files, feeds, and packaged downloads.

The patch repository gives its publishing jobs a short-lived `GITHUB_TOKEN`
with Contents write access. Only the publish step passes it to the script.
The updater repository builds and tests with read-only repository access.

The patch repository's **Publish DXVK updates** checks the patch on relevant pushes
and at minutes 17 and 47 each hour. For an on-demand run, select **Validate patch**
to dry-run or **Publish patch** to apply changes. GitHub can
delay schedules or disable them after 60 days of repository inactivity. Patch
checks share a concurrency group. Conflicting feed writes get three fresh attempts.
Feed writes preserve unrelated files and never force-push.
To validate directly from an updater checkout, run
`python scripts/publish_patch.py --dry-run`. It uses public, read-only requests.
When changing the updater or publisher, push the reviewed updater commit and
wait for **Test and build updater** to pass. Set `UPDATER_SOURCE_SHA` to that
commit's full SHA in the patch repository's `.github/workflows/publish-patch.yml`.
Both jobs build or publish from that reviewed source.

## Publish a patch

Stage compatible `d3d9.dll`, `dxvk.conf`, `eldorado.dxvk-cache`, and
`patch-notes.json` on a branch, test them together, then merge to patch `main`.
Notes have exactly `title` (1–100 characters) and `summary` (up to 2000 characters):

```json
{"title": "ElDewrito 0.7 DXVK patch", "summary": "Describe the player-visible change."}
```

Push, schedule, or manual publication validates the complete current main revision.
Only changed patch contents create patch revisions. Notes/documentation-only
commits do not republish an unchanged schema-2 patch; edit notes alongside the next
payload change. Invalid files preserve the previous published feed. The initial
schema-2 migration preserves an unchanged patch's ID and original publication date.
A change to the minimum updater version updates the existing patch metadata once
the required program release is available. The patch keeps its ID, source, notes,
and publication date.
Do not edit generated `updates/manifest.json` or `updates/updater.json` manually.

Use the curated x86 DLL; the initial DLL came from release `0525`. Cache formats
8–15 and 17–18 are supported. A new format needs client validation support first.
Validation does not establish binary safety, GPU compatibility, or correct gameplay.
Do not force-push/delete published source history; clients use commit-pinned URLs.

## Publish the application

1. Update the version in `src/dxvk_updater/__init__.py` and release summary in
   `scripts/publish_release.py`; keep dependency pins consistent when changing them.
2. Run pytest and build on Windows using README commands. Smoke-test the complete
   extracted package, normal replacement/restart, failed startup, crash recovery,
   mixed folders, and administrator-assisted replacement.
3. After the Linux and Windows CI jobs pass, update the source pin as described
   above. From the patch repository's **Publish DXVK updates** workflow, select
   `main` and **Publish updater**. This tests and builds the pinned source on
   Windows, then publishes its ZIP and checksum under `updater-vX.Y.Z`.
4. Verify the public ZIP/checksum, program feed, and patch feed, then update the
   player download link if needed. Latest DXVK patch release designation stays unchanged.

The release script audits the ZIP paths, ownership inventory, hashes, runtime,
source/settings exclusions, and recognizable GitHub credential patterns. This is
not a general secret scanner. Only ZIP/checksum assets are uploaded, first to a
draft and then published with `make_latest=false`. GitHub's uploaded asset digest
must match before the program feed is published. The release script verifies
the checked-out updater commit matches `UPDATER_SOURCE_SHA` and records it in
the release and program feed.
The program feed cannot downgrade versions or reuse a version for different bytes.

Existing published assets are never replaced. Retrying after a feed-write failure
requires the same source link, complete assets, and re-download/re-audit of the
actual public ZIP. An incomplete draft with assets must be reviewed and removed
before retrying; unreviewed draft assets are never published automatically.

The patch feed waits until the minimum updater is public. Schema 2 requires
1.1.0 and stops 1.0.x clients; no parallel legacy feed is kept. Players manually
install the first self-updating version once. Prefer a fresh folder. Never delete
generic `_internal`, README, or license files from a mixed game directory because
their ownership cannot be established. New runtime/documents use unique names.

For 1.1.3, the Windows 11 host window fit at native 100%, 150%, and 175% scaling.
Clean Windows 10/11 guest tests were skipped. Native 200%, mixed display scaling,
cross-account UAC, and gameplay with the published patch remain unverified.
Keep release notes aligned with the checks actually performed.
The package remains unsigned.

## Revert a patch

Restore the desired three files on a branch, merge a **new commit** to main, and
publish. Restored contents regain their previous content ID; commit hashes do not
imply version order. Players can Restore previous update while waiting. Repairs
preserve that previous-revision checkpoint and retain a separate latest repair
backup. Undo restore reverses restoration. Restoring away suppresses that offered
revision until different contents appear; explicit installation remains available.

## Failures and recovery

- For HTTP 401/403, check the patch repository's Actions settings, the job's
  Contents permission, and the branch or release rules.
- Invalid patch: fix the full set and retry. Git LFS pointer text is rejected.
- Source moved: rerun or wait for the next schedule; a moving source is deferred.
- Feed conflict: retry after three automatic attempts; the feed is never forced.
- Patch file locks: close ElDewrito/lock holders, then reopen. Recovery works offline.
- Damaged backup: preserve metadata/files and use a separate backup. No unverified
  backup is restored. Legacy records recover before migration; do not run an old
  updater against migrated state or restore `installed-1.0-backup.json` alone.
- Personal edits before Repair: Details shows the retained transaction's `before`
  directory. `record.json` records file existence and hashes. With the game closed,
  manually copy desired verified files if recovering those edits.
- Program recovery: retain `DXVKUpdater-update.json` and its UUID cache in
  LocalAppData or protected ProgramData. Reopening dispatches the saved runner
  before importing Tk. Close other updater windows and retry. The broker can stop
  only its own newly started, unacknowledged child after a startup timeout or a
  stopped worker, freeing files for rollback. It never kills the game or unrelated windows.
- Unstartable installed runtime: open the saved 1.1.2+ helper with no arguments at
  `%LOCALAPPDATA%\ElDewritoDXVKUpdater\program-updates\<job-id>\runner\ElDewritoDXVKUpdater.exe`.
  The pre-handoff Details/log entry records the path. A normal cached job identifies
  its target through `job.json`; an administrator restart copy uses `broker.json`
  to identify its protected job. Recovery works offline without loading the target
  runtime. Invalid/foreign markers and unverified backups are never guessed at.
- Cleanup failures after commit/rollback retain the terminal state and retry
  marker removal. Never roll back a committed program just to clear a marker.
- First upgrade from 1.1.0/1.1.1: the old cloned helper performs this replacement, so
  its recovery limitations still apply. Provide manual fresh-folder ZIP recovery.
  Old broker directories without metadata cannot safely be associated with an
  installation; automatic cleanup leaves those directories intact.
- UAC staging: only the installed app requests elevation; it independently fetches
  the fixed program feed/ZIP. Protected staging restricts writes to administrators
  and system, allows user read/execute, and restricts implicit owner rights.
  Unsafe pre-existing cache permissions are refused. Preparation errors are saved
  as `error.txt` inside the protected job when available. Cached user-writable
  helpers are never elevated; an unelevated broker restarts the interface.
  Cache descriptors use file-specific read/execute rights so verification matches
  the access list Windows stores. Write probes make one exclusive attempt; using
  tempfile here can retry an ACL denial hundreds of thousands of times on Windows.
  Preparation does not start a replacement worker. Handoff starts the broker,
  which may request a second UAC approval to start the protected worker. Closing
  during preparation safely abandons that prepared job. An inactive abandoned
  job with no recovery marker is collected on a later update.
  Version 1.1.2 waits for an active worker before launching a startup probe and
  restarts the replacement deadline after Windows consent. Recovery file-lock
  errors are retained as `recovery_required`; keep the verified backup intact.

Rotating logs/settings are local under `%LOCALAPPDATA%/ElDewritoDXVKUpdater`.
Completed program caches for an installation are collected before its next update;
pending recovery and running helpers are preserved. Nothing is uploaded automatically.
