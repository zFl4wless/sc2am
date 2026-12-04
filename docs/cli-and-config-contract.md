# CLI and configuration contract

This document defines the public interface for the road to v2.0. Existing command
names, configuration keys, and environment variable names remain supported.

## Commands and options

The installed `sc2am` command and `python main.py` use the same entry point.
Global options go **before** the command; command options go after its name.

```text
sc2am [--config PATH] [--log-level LEVEL] download URL... [OPTIONS]
sc2am [--config PATH] [--log-level LEVEL] batch FILE [OPTIONS]
sc2am [--config PATH] config init [--force]
sc2am [--config PATH] config migrate [--dry-run]
sc2am [--config PATH] [--log-level LEVEL] config show
sc2am [--config PATH] doctor
```

`--help` is available at every command level. Help does not load configuration,
create log files, check download dependencies, or access Music.app.

`doctor` reads the selected configuration and reports Python/platform, yt-dlp,
`ffmpeg`/`ffprobe`, download-directory accessibility, and Music.app/AppleScript
availability. It performs no write probes and does not run Music automation.
Its output is human-readable. Exit code `0` means every performed check passed;
`1` means a prerequisite or configuration check failed. It cannot determine
whether macOS has granted automation permission, or guarantee Music.app will
work when a real operation runs.

`download` requires at least one SoundCloud track URL. `batch` requires a readable
UTF-8 text file containing one URL per line. Blank lines and lines beginning with
`#` after trimming whitespace are ignored. Inline comments are not supported.

Both processing commands accept these workflow options:

| Option | Behavior when supplied | Behavior when omitted |
| --- | --- | --- |
| `--playlist NAME` | Uses the trimmed name; `--playlist ""` disables playlist actions | Uses `default_playlist` |
| `--no-open` / `--open` | Disables / enables automatic opening in Music.app | Uses `open_music_app` |
| `--continue-on-error` / `--stop-on-error` | Continues / stops after a track error | Uses `continue_on_error` |
| `--strict-import` | Returns `1` for failed/unconfirmed requested Music import or playlist stages; respects stop/continue-on-error | Music warnings do not change exit status |
| `--wait-for-cloud SECONDS` | Waits for the imported track's cloud status before playlist addition (1–3600 seconds per track) | Adds the locally confirmed track without waiting |
| `--dry-run` | Validates and previews actions without writing files, downloading, or accessing Music.app | Executes the workflow |

`--no-open` controls the automatic open step only. A requested playlist action can
still access Music.app. To disable both actions on a flat list of URLs, use
`--no-open --playlist ""`.
Dry runs also suppress configured log-file writes and do not require yt-dlp or
FFmpeg/ffprobe or Music.app. Configuration and input validation still apply.
Real downloads require the `yt_dlp` module in SC2AM's Python environment, plus
`ffmpeg` and `ffprobe` on PATH. The download preflight and `doctor` check the
same yt-dlp command with `--version`. On macOS, install the FFmpeg tools with
`brew install ffmpeg`.

In batch files, an optional `Playlist name:` heading applies to all subsequent
URLs until another heading. Tracks before the first heading use the configured
default. A batch with named tracks cannot be combined with `--playlist`.
`batch --create-playlists` creates a missing regular playlist on the first
successful download for that name. Existing writable playlists are reused,
and ambiguous or non-writable targets produce Music warnings. Repeated names
in the file reuse the same resolved target. Blank sections create no playlists.
Dry runs preview the destinations and whether creation is enabled.

`--wait-for-cloud` requires a playlist destination. It imports the MP3 in
Music.app first, even with `--no-open`, and checks the confirmed track in that
library. Uploaded, Matched, Purchased, and Subscription tracks qualify for
playlist addition. If the track remains pending, the check times out, or Music
reports another failure, the playlist addition is deferred. Later tracks for
that destination are deferred in the same run so additions can resume in order.
The downloaded MP3 and any confirmed local import are retained. Rerun the same
command after Music synchronizes the tracks. This option checks the track before
adding it; confirmation of a playlist's presence on another device is separate.

Direct URL runs validate and process URLs in order. Without continuation, they
stop at the first invalid URL or download failure; earlier downloads may already
have completed. Batch files are fully validated first. An invalid line aborts the
batch before downloads unless continuation is enabled. With continuation, invalid
lines are reported and skipped, and valid URLs are processed in file order.
Unreadable files and files with no valid URLs always abort.

## Configuration precedence

Values are merged in this order, from lowest to highest priority:

1. Built-in defaults.
2. The selected YAML file: `--config PATH`, or `~/.sc2am/config.yaml` when omitted.
3. Supported `SC2AM_*` environment variables.
4. Explicit CLI options.

A custom file **replaces** the default file; the two files are not merged. An
omitted default file is normal and uses built-in defaults. An explicitly selected
missing file is an error, except when creating it with `config init`.

An omitted CLI option never overrides configuration. For example, file or
environment `log_level: DEBUG` stays effective unless `--log-level` is supplied.
Boolean flags support both directions, so `--stop-on-error` overrides an
environment or YAML value of `true`.

Validation applies to the merged values: a higher-priority value may replace an
invalid lower-priority value for the same setting. The YAML document itself must
still be readable and well-formed. Unknown YAML keys are errors; unknown
environment variables are ignored. SC2AM reads the process environment and does
not automatically load `.env` files.

## Settings

| YAML key | Environment variable | Default | Effect |
| --- | --- | --- | --- |
| `download_dir` | `SC2AM_DOWNLOAD_DIR` | `~/Downloads/sc2am` | Destination for MP3 files |
| `default_playlist` | `SC2AM_PLAYLIST` | `null` | Optional Music playlist |
| `open_music_app` | `SC2AM_OPEN_MUSIC` | `true` | Automatically opens downloaded MP3s in Music |
| `continue_on_error` | `SC2AM_CONTINUE_ON_ERROR` | `false` | Continues after invalid entries or download failures |
| `log_level` | `SC2AM_LOG_LEVEL` | `INFO` | Logging threshold |
| `log_file` | `SC2AM_LOG_FILE` | `null` | Optional detailed log file |

The former `music_library_path`, `keep_downloads`, `normalize_metadata`, and
`skip_existing_tracks` settings were removed because they never changed the
workflow. Use `config migrate` to remove them from an existing YAML file.

### Accepted values

- YAML must contain a mapping with string setting names. An empty file, YAML
  `null`, or `{}` uses defaults. Malformed YAML, other root types, unknown keys,
  invalid field values, and unreadable files produce actionable errors.
- Boolean strings accept `true`/`false`, `yes`/`no`, `on`/`off`, and `1`/`0`,
  ignoring case and surrounding whitespace. Native YAML booleans and `1`/`0`
  are also accepted. Other strings, including empty strings, are errors.
- Log levels accept `DEBUG`, `INFO`, `WARNING`, `ERROR`, and `CRITICAL` without
  case sensitivity. Configuration values also allow surrounding whitespace.
- Path values expand `~` and environment variables for both path settings.
  Relative paths are relative to the process working directory, including paths
  read from a custom config file. `download_dir` must not be empty or null.
- `log_file` and `default_playlist` accept YAML `null`.
  Empty or whitespace-only strings also clear these optional settings, including
  environment overrides. Playlist names have surrounding whitespace removed.

### Inspecting, initializing, and migrating

`config show` displays every effective setting after global overrides. It does not
create the configured log file. Its human-readable display is not a
machine-readable serialization format.

`config init` writes canonical defaults to the selected path and creates missing
parent directories. It reports an existing file without changing it. `--force`
replaces the file with defaults. Initialization does not load existing YAML or
apply environment overrides, so it can repair broken configuration:

```bash
sc2am config init --force
sc2am --config ./settings/sc2am.yaml config init
```

Before using `--force` to replace a configuration with older or unknown keys,
copy the YAML file to a backup: all custom settings in that file are replaced.
This command only writes the selected YAML file. It does not remove downloaded
audio or the `<download_dir>/.sc2am/history.sqlite3` journal. Keep that journal
with its download folder; SC2AM needs it to verify and safely resume prior work.

`config migrate --dry-run` shows which recognized obsolete keys would be removed.
`config migrate` writes an exact backup next to the selected YAML file and
replaces the YAML with its supported setting values. The new YAML may have
different formatting. Original comments remain in the backup.
Unknown keys and invalid values are reported before any write. Migration
validates the file independently of environment and CLI overrides. Repeating
migration on a current file leaves it as is.

## Exit status and output

| Code | Meaning |
| --- | --- |
| `0` | Help, configuration operation, or processing completed without input/download failures |
| `1` | Runtime/setup failure, download failure, or a run that continued past invalid entries |
| `2` | Invalid CLI/configuration input, rejected batch file, or URL-validation abort |

The `doctor` command uses `0` for passing checks and `1` for missing
prerequisites or invalid configuration.

If a continued run encounters both input and download failures, it returns `1`.
A direct run that has already encountered a download failure also returns `1`.
Continuation never converts a partial failure into success.

For compatibility, Music import and playlist failures are warnings and do not
change exit status by default. Opt in with `--strict-import` on `download` or
`batch` to return `1` when a requested Music stage fails or remains unconfirmed.
Strict mode stops after that track unless `--continue-on-error` is effective;
all requested stages for the current track are evaluated first. If a later
playlist action confirms an initially unconfirmed import, the final import
counts as confirmed. Input/configuration exit codes still apply; a previously
failed strict Music stage keeps code `1`, like a download failure.

The summary reports downloads, confirmed local Music imports and confirmed
playlist memberships separately. Download counts include reused verified MP3s;
import and playlist counts include already confirmed library tracks/memberships.
Failed or missing download results and invalid inputs appear in the download
failure count. Music failures do not erase successful downloads or confirmed
imports. A playlist-only run (`--no-open --playlist NAME`) can import a track;
a confirmed import is counted even when subsequent playlist addition fails.
Failed/unconfirmed Music stages are listed separately, and affected tracks show
partial success with the retained MP3 path. Permission errors direct users to
macOS Automation settings. An uncertain mutation tells users to rerun to
reconcile with Music.app before attempting further changes. Disabled stages are “not requested”;
enabled stages with no attempt (for example after download failure) are “not attempted”.
Items and stages not attempted after stopping or download failure are not counted.

Dry-run summaries count valid previews only and explicitly state that no download,
import or playlist change was performed. `--strict-import` does not create Music
failures in a dry run because Music is never accessed. Local confirmation never
proves cloud sync, iPhone availability or playback.

Progress and summaries are human-readable console output. Logger warnings and
errors, Click errors, and batch-line diagnostics go to stderr. By default,
console logging suppresses informational messages to avoid duplicating progress.
Explicit DEBUG logging includes debug and informational messages on stderr.
Set `log_file` or `SC2AM_LOG_FILE` to retain logs; underlying process errors and
exception tracebacks are retained at INFO too. See the
[diagnostic commands](../README.md#diagnose-an-unexpected-failure) for examples.
Exact progress wording, colors, and
layout are not a machine-readable API; scripts should rely on exit status.

## Corrections from earlier behavior

The contract fixes unintended behavior: default CLI logging no longer masks YAML
or environment settings; malformed configuration and misspelled booleans no
longer silently fall back; single-track dry runs no longer download; batch input
errors now honor stop-on-error; `config init` can repair invalid config and
accurately reports preserved files. Correct previously ignored YAML key typos
before adopting this behavior.
