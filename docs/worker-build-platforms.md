# Worker application builds — selective Windows resumption

**Decision (2026-11-22, Issue #225):** Build AI Chess Arena Worker for **Android only** until the user explicitly requests Linux or Windows again.

**Decision (2026-12-02, Issue #381):** Resume only selective Windows builds after the technical gate is accepted. Linux and macOS remain paused.

## Build policy after #381 is accepted

| Target | Status | Reason |
| --- | --- | --- |
| Android ARM64 | **Enabled** | The active platform; retain code-change-only builds and the existing debug APK validation |
| Linux | **Paused** | Defer future builds until there is a concrete need |
| Windows | **Selective** | Windows/shared source changes only; unsigned EXE, no release |
| macOS | **Paused** | Separate activation decision required |

Linux stays protected by an always-false condition. Windows requires real Worker sources and Windows/shared changes. Windows-specific triggers include icon.ico and both Windows source directories. Android-only changes do not build Windows; shared Worker changes can build both active platforms. Changes confined to Linux/macOS sources, CI YAML, docs or tests do not build an application. No general manual build trigger is added. A one-time validation build before merge requires separate approval.

**Nothing is deleted:** retain desktop source code, platform-specific icons, build job steps, existing GitHub Actions artifacts and Git history. Previously produced desktop artifacts continue to follow their existing GitHub retention periods, so they are not guaranteed to be available indefinitely. Do not delete or reset APK signing or Android Keystore keys.

## How to resume desktop builds

Create a new GitHub Issue and a separate PR; do not push changes directly to `main`.

1. In `.github/workflows/worker-multiplatform.yml`, change `if: ${{ false && needs.detect.outputs.linux == 'true' }}` back to `if: needs.detect.outputs.linux == 'true'` when re-enabling Linux; do the equivalent for Windows only when needed.
2. Reinstate its specific `on.push.paths` and `on.pull_request.paths` entries (e.g., `remote_worker_gui/src-tauri/gen/linux/**`, `remote_worker_gui/src-tauri/linux/**` or their Windows equivalents). Shared-source triggers remain enabled.
3. Keep the existing per-platform `dorny/paths-filter` rules and ensure no rebuild occurs on workflow-only changes.
4. Test only the platform(s) re-enabled and inspect the newest successful artifact before any release or distribution.

**Important for open stacked PRs (e.g., #216):** Those may contain their own older copy of `.github/workflows/worker-multiplatform.yml`; synchronize the approved selective Windows policy and Linux/macOS pause into those branches via their own PR before any merge that would overwrite the new policy. Do not interrupt Android-only jobs merely to edit CI.

See [Issue #225](https://github.com/MarVinPL/ai-chess-arena/issues/225).
