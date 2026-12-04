# Commands

This file lists the most useful commands for developing, testing, and releasing SC2AM.

For the public commands, settings, precedence, validation rules, and exit codes,
see the [CLI and configuration contract](cli-and-config-contract.md).

## Environment Setup
Create and activate a virtual environment, then install development dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

`pyproject.toml` is the dependency source of truth. The requirements files are thin wrappers for compatibility.

## Run the Test Suite
Run tests from the repository root with the project root on `PYTHONPATH`.

```bash
PYTHONPATH=. pytest -q
```

## Format Code
Format Python files with Black.

```bash
black sc2am main.py tests
```

## Lint Code
Run Flake8 on the application and tests.

```bash
flake8 main.py sc2am tests scripts
```

## Check Application Types

```bash
mypy main.py sc2am
```

## Audit Runtime Dependencies
Resolve and scan the runtime dependencies declared by `pyproject.toml`:

```bash
python -m pip install pip-audit
python -m pip_audit --strict .
```

This project-path audit excludes development extras. It checks the versions a
fresh installation resolves; use the upgrade instructions in the README for an
existing environment, where installed transitive versions may otherwise remain
unchanged.

## Run the CLI Locally
Use the CLI entry point directly during development.

```bash
python main.py --help
python main.py doctor
python main.py config show
python main.py config migrate --dry-run
python main.py config migrate
python main.py download "https://soundcloud.com/artist/track"
python main.py download "https://soundcloud.com/artist/track1" "https://soundcloud.com/artist/track2"
python main.py download "https://soundcloud.com/artist/track1" "https://soundcloud.com/artist/track2" --continue-on-error
python main.py batch playlists.txt --create-playlists --strict-import
```

The installed `sc2am` command is equivalent to `python main.py` and is used in
the examples in the README. Both `download` and `batch` also support
`--playlist NAME`, `--open` / `--no-open`, `--continue-on-error` /
`--stop-on-error`, `--strict-import`, and `--dry-run`.

Use `--dry-run` to validate URLs and preview the workflow without downloading,
writing files, creating log files, or accessing Music.app. To disable all Music
actions during a normal run on a flat list of URLs, combine
`--no-open --playlist ""`.
Both commands accept `https://on.soundcloud.com/<token>` share links and resolve
them to a single track before processing. This also makes bounded HTTP requests
in `--dry-run`; use a direct SoundCloud track URL for offline URL validation.

`batch` accepts `Playlist name:` headings. Each heading applies to the URLs
that follow until the next heading. Use `--create-playlists` to create missing
regular Music playlists. The preview shows each track's destination.

Both commands accept `--wait-for-cloud SECONDS` for use with Sync Library. It
waits up to the specified time per track after local import. SC2AM adds the track
after Music marks it cloud-ready. If SC2AM defers an addition, it also defers
later additions to that playlist in the same run to preserve their order. With
`--continue-on-error`, imports and work for other playlists can proceed. Rerun
the same command to use the retained MP3 and library reference.

## Repeat or Resume an Import

Rerun the same `download` or `batch` command with the same download directory.
An unchanged recorded MP3 is reused without network extraction, downloading or
retagging. Music checks the active library reference and playlist membership
before doing more work. A failed playlist stage can resume using the library
track. Pending mutations are reconciled by reads; unresolved ones stop with a
warning. Keep `.sc2am/history.sqlite3` alongside the downloads, and follow the
[isolated Music validation/recovery procedure](music-import-validation.md) if
manual reconciliation is needed. The summary includes reused downloads and
confirmed local Music results.

Each named playlist is resolved after its first successful download, and
subsequent playlist stages use its library and playlist IDs. Deleted/replaced or
non-writable targets and library changes produce warnings; MP3s are retained.
An unavailable target is not repeatedly resolved for later tracks in that run.
Check Music.app and rerun to resolve a corrected target. `--strict-import` and
stop/continue policies apply to these failures as to other Music failures.

## Measure Isolated Workflow Work

```bash
.venv/bin/python scripts/benchmark_workflow.py
```

This runs real CLI/batch, history and reconciliation paths with mocked external
commands and tagging, using temporary files only. It never accesses SoundCloud
or the personal Music library. The output labels simulated latency and reports
call counts plus median wall times for fresh and resumed runs. See
[workflow performance](workflow-performance.md) for the baseline comparison and
reproduction instructions; these timings do not establish real service speed.

## Exit Codes

SC2AM uses stable exit codes for scripts and automation:

| Code | Meaning |
| --- | --- |
| `0` | Help, configuration, or processing completed without input/download failures |
| `1` | Runtime/setup or download failure, including a continued partial failure |
| `2` | Invalid CLI/configuration input or URL-validation abort |

`sc2am doctor` reports the platform and Python version, the yt-dlp version
from the same Python environment used for downloads,
`ffmpeg`/`ffprobe` availability, download-directory accessibility, and basic
Music.app prerequisites. It returns `0` when all checked prerequisites are
available and `1` when a check fails (including invalid configuration). It
does not create files or logs, download anything, invoke Music.app, or modify
the library. Music.app presence and the `osascript` executable do not prove
that macOS automation permissions are granted or that a later Music operation
will succeed; those checks are intentionally not exercised.

Music.app import and playlist failures are warnings and do not change the exit
code by default. Use `sc2am download URL --strict-import` (also supported by
`batch`) to return `1` for failed/unconfirmed Music stages. Combine with
`--continue-on-error` to process remaining tracks after a Music failure.
Summaries separate downloads, confirmed imports and playlist results, including
partial success. Dry runs report previews only; local Music confirmation does
not verify cloud/iPhone availability. See the
[CLI and configuration contract](cli-and-config-contract.md)
for the complete precedence and validation rules.

## Build a Release Check
If packaging changes or a release is being prepared, verify the package metadata and build artifacts.

```bash
python -m build
python scripts/verify_package_metadata.py dist
```

See [`releasing.md`](releasing.md) for the complete release checklist and
[`../CHANGELOG.md`](../CHANGELOG.md) for the changelog format and current
release history.

## Release Workflow Summary
1. Review the release scope and update `CHANGELOG.md`.
2. Bump the version in `pyproject.toml` and `sc2am/__init__.py`.
3. Run tests, lint, formatting, type checks, dependency audit, builds and fresh installation smoke checks.
4. Commit and push a release branch and open a PR; verify CI for its final commit.
5. Obtain the required review approval and merge without bypassing branch protection.
6. Obtain explicit publication approval, revalidate the merged commit and artifacts, then create a matching tag such as `v2.1.0`.
7. Verify tag CI and publish the GitHub release using the matching changelog section.

The [v2.1.0 release notes](releases/v2.1.0.md) document the skipped v2.0.2
version, accepted device evidence and milestone/roadmap sequencing.
