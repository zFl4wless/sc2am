"""
SC2AM - SoundCloud to Apple Music automation tool
Command-line interface and main entry point
"""

import logging
import os
import platform
import shutil
import subprocess
import sys
from enum import IntEnum
from pathlib import Path
from typing import Any, Dict, Optional, NoReturn, Tuple, cast

import click

from sc2am.config_manager import ConfigManager, ConfigurationError, LOG_LEVELS
from sc2am.logger import DIAGNOSTIC_HINT, setup_logging
from sc2am.validator import BatchTrack, URLValidator
from sc2am.downloader import Downloader, yt_dlp_version
from sc2am.apple_music import AppleMusicManager, CloudTrack, MusicResult, PlaylistTarget


class ExitCode(IntEnum):
    SUCCESS = 0
    ERROR = 1
    USAGE = 2


class _ClickExceptionWithExitCode(click.ClickException):
    """A Click error with a caller-selected process exit code."""

    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self._exit_code = exit_code

    @property
    def exit_code(self) -> int:
        return self._exit_code

    @exit_code.setter
    def exit_code(self, value: int) -> None:
        self._exit_code = value


def _exit_with_error(
    logger,
    message: str,
    detail: Optional[str] = None,
    exit_code: int = int(ExitCode.ERROR),
) -> NoReturn:
    logger.error(detail or message)
    raise _ClickExceptionWithExitCode(message, exit_code)


def _create_downloader(cfg, logger) -> Downloader:
    try:
        return Downloader(cfg.download_dir)
    except RuntimeError as exc:
        _exit_with_error(logger, f"Unable to prepare downloads. {exc}", str(exc))


def _context_state(
    ctx: Any, log_to_file: bool = True, overrides: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    state = cast(Dict[str, Any], ctx.obj)
    if "config" not in state:
        try:
            state["config"] = ConfigManager.get_config(
                state.get("config_path"),
                overrides={**state.get("overrides", {}), **(overrides or {})},
            )
        except ConfigurationError as exc:
            raise _ClickExceptionWithExitCode(str(exc), int(ExitCode.USAGE)) from exc
        cfg = state["config"]
        try:
            state["logger"] = setup_logging(cfg.log_level, cfg.log_file if log_to_file else None)
        except OSError as exc:
            raise click.ClickException(
                f"Could not open log file: {cfg.log_file}. Check the path and permissions."
            ) from exc
    return state


def _track_label(index: Optional[int] = None, total: Optional[int] = None) -> str:
    if index is not None and total is not None:
        return f"Track {index}/{total}"
    return "Track"


def _track_status(
    logger,
    label: str,
    message: str,
    fg: str = "blue",
    bold: bool = False,
    level: str = "info",
) -> None:
    click.secho(f"{label}: {message}", fg=fg, bold=bold)
    logger.log(getattr(logging, level.upper(), logging.INFO), f"{label}: {message}")


def _resolve_playlist_name(cfg, playlist: Optional[str]) -> Optional[str]:
    if playlist is not None:
        return playlist.strip() or None

    default_playlist = getattr(cfg, "default_playlist", None)
    if default_playlist:
        return str(default_playlist).strip() or None

    return None


def _doctor_check(label: str, ok: bool, detail: str) -> bool:
    click.echo(f"{'OK' if ok else 'WARN'}: {label}: {detail}")
    return ok


def _print_run_summary(
    logger,
    succeeded: int,
    failed: int,
    failed_items: Optional[list] = None,
    *,
    dry_run: bool = False,
    music_counts: Optional[Dict[str, int]] = None,
    music_errors: Optional[list] = None,
) -> None:
    total = succeeded + failed
    success_rate = int((succeeded / total * 100)) if total > 0 else 0
    scope = "Dry-run previews" if dry_run else "Downloads"
    summary = f"{scope}: {succeeded} succeeded, {failed} failed ({success_rate}% success rate)"
    fg = "green" if failed == 0 else "yellow"
    click.secho(summary, fg=fg, bold=True)
    logger.info(summary)

    if dry_run:
        click.echo("DRY-RUN: No downloads, imports or playlist changes performed.")
    elif music_counts is not None:
        for stage, confirmed in (("Imports", "imported"), ("Playlists", "playlist_added")):
            requested = music_counts[
                "import_requested" if stage == "Imports" else "playlist_requested"
            ]
            count = music_counts[confirmed]
            enabled = music_counts["import_enabled" if stage == "Imports" else "playlist_enabled"]
            unattempted = "not attempted" if enabled else "not requested"
            message = (
                f"{stage}: {count} confirmed, {requested - count} failed/unconfirmed"
                if requested
                else f"{stage}: {unattempted}"
            )
            click.secho(message, fg="yellow" if requested > count else "green", bold=True)
            logger.info(message)
        if music_counts["import_requested"]:
            click.echo(
                "Music confirmation covers the local library only; cloud/iPhone availability is not verified."
            )
    if music_errors:
        click.secho("\nFailed/unconfirmed Music stages:", fg="yellow", bold=True)
        for url, stage, error in music_errors:
            click.echo(f"  {url} [{stage}]: {error}")

    # Print detailed error list if there were failures
    if failed_items and len(failed_items) > 0:
        click.secho("\nFailed tracks:", fg="red", bold=True)
        for idx, (url, error) in enumerate(failed_items, 1):
            click.secho(f"  {idx}. {url}", fg="red")
            click.secho(f"     Error: {error}", fg="red")
            logger.error(f"Failed: {url} - {error}")
        click.echo()


@click.group()
@click.option(
    "--config",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Path to custom YAML config file (overrides default ~/.sc2am/config.yaml)",
)
@click.option(
    "--log-level",
    type=click.Choice(LOG_LEVELS, case_sensitive=False),
    default=None,
    help="Logging level (overrides environment and config file)",
)
@click.pass_context
def cli(ctx: click.Context, config: Optional[Path], log_level: Optional[str]):
    """SC2AM - Automate downloading SoundCloud tracks and importing them to Apple Music.

    Use `sc2am --help` and `sc2am <command> --help` for command-specific options.

    \b
    Examples:
      sc2am download "https://soundcloud.com/artist/track"
      sc2am download URL --playlist "My Playlist"
      sc2am batch urls.txt --continue-on-error
      sc2am config init
    """
    # Load only when a command needs configuration, so help and init can recover
    # from an invalid file or environment without triggering logging side effects.
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config
    ctx.obj["overrides"] = {"log_level": log_level} if log_level is not None else {}


def _add_to_playlist(
    music_manager: AppleMusicManager,
    file_path: Path,
    name: str,
    targets: dict[str, Tuple[Optional[PlaylistTarget], str]],
    create_playlists: bool,
    cloud_track: Optional[CloudTrack],
) -> MusicResult:
    key = name.lower()
    if key not in targets:
        library = {"library_id": cloud_track.library_id} if cloud_track else {}
        targets[key] = (
            music_manager.ensure_playlist(name, file_path.parent, **library)
            if create_playlists
            else music_manager.resolve_playlist(name, **library)
        )
    target, error = targets[key]
    if target is None:
        return MusicResult(False, False, f"{error} MP3 retained at {file_path}.")
    if cloud_track:
        return music_manager.add_to_resolved_playlist_result(
            file_path, target, cloud_track=cloud_track
        )
    return music_manager.add_to_resolved_playlist_result(file_path, target)


def _run_tracks(
    cfg,
    logger,
    tracks: Tuple[BatchTrack, ...],
    playlist: Optional[str],
    no_open: Optional[bool],
    continue_on_error: Optional[bool],
    dry_run: bool,
    input_errors: Optional[list] = None,
    numbered: bool = False,
    strict_import: bool = False,
    create_playlists: bool = False,
    wait_for_cloud: Optional[int] = None,
) -> None:
    """Apply one workflow to single URLs, multiple URLs, and batch files."""
    effective_continue = (
        getattr(cfg, "continue_on_error", False) if continue_on_error is None else continue_on_error
    )
    open_music = cfg.open_music_app if no_open is None else not no_open
    default_playlist = _resolve_playlist_name(cfg, playlist)
    any_playlist = any(track.playlist or default_playlist for track in tracks)
    if wait_for_cloud and not any_playlist:
        raise _ClickExceptionWithExitCode(
            "--wait-for-cloud needs a target playlist. Set --playlist or add batch headings.",
            int(ExitCode.USAGE),
        )
    failed_items = list(input_errors or [])
    succeeded = 0
    music_counts = dict(
        import_requested=0,
        imported=0,
        playlist_requested=0,
        playlist_added=0,
        import_enabled=int(bool(open_music or any_playlist)),
        playlist_enabled=int(any_playlist),
    )
    music_errors = []
    downloader = None
    music_manager = None
    playlist_targets: dict[str, Tuple[Optional[PlaylistTarget], str]] = {}
    deferred_playlists = set()
    exit_code = ExitCode.ERROR if failed_items else ExitCode.SUCCESS

    try:
        for index, (url, heading) in enumerate(tracks, 1):
            playlist_name = heading or default_playlist
            import_first = open_music or bool(playlist_name and wait_for_cloud)
            label = (
                _track_label(index, len(tracks)) if numbered or len(tracks) > 1 else _track_label()
            )
            if numbered or len(tracks) > 1:
                click.echo(f"\n{'─' * 50}")
                click.echo(f"{label}: Processing {url}")
            logger.info(f"Processing URL: {url}")
            _track_status(logger, label, "Validating SoundCloud URL...")
            valid, target_url, message = URLValidator.resolve_track_url(url)
            if not valid:
                failed_items.append((url, message))
                _track_status(logger, label, f"ERROR: {message}", fg="red", level="error")
                if not effective_continue:
                    # A validation abort is a usage error, unless processing already failed.
                    if exit_code == ExitCode.SUCCESS:
                        exit_code = ExitCode.USAGE
                    break
                exit_code = ExitCode.ERROR
                continue

            url = target_url
            _track_status(logger, label, f"OK: Valid {message} URL", fg="green")
            if dry_run:
                _track_status(logger, label, "DRY-RUN: Would download track", fg="yellow")
                if import_first:
                    _track_status(
                        logger, label, "DRY-RUN: Would import into Apple Music", fg="yellow"
                    )
                if playlist_name:
                    creation = " (create if missing)" if create_playlists else ""
                    if wait_for_cloud:
                        _track_status(
                            logger,
                            label,
                            f"DRY-RUN: Would wait up to {wait_for_cloud}s for Music cloud status before playlist addition.",
                            fg="yellow",
                        )
                    _track_status(
                        logger,
                        label,
                        f"DRY-RUN: Would add to playlist '{playlist_name}'{creation}",
                        fg="yellow",
                    )
                succeeded += 1
                click.secho(f"{label}: DRY-RUN complete (no changes made)", fg="yellow", bold=True)
                continue

            if downloader is None:
                try:
                    downloader = _create_downloader(cfg, logger)
                except click.ClickException as exc:
                    failed_items.append((url, exc.message))
                    raise
            _track_status(logger, label, "Downloading track...")
            success, file_path, message = downloader.download(url)
            if not success or file_path is None:
                if success:
                    message = "Download finished, but the MP3 file could not be located."
                failed_items.append((url, message))
                exit_code = ExitCode.ERROR
                _track_status(logger, label, f"ERROR: {message}", fg="red", level="error")
                if not effective_continue:
                    break
                continue

            _track_status(logger, label, f"OK: {message}", fg="green")
            succeeded += 1
            imported = False
            import_error = (
                "No local Music import confirmed. Check Music.app and rerun to reconcile."
            )
            playlist_ok = True
            if open_music or playlist_name:
                music_counts["import_requested"] += 1
                if music_manager is None:
                    music_manager = AppleMusicManager()
                if import_first:
                    _track_status(logger, label, "Importing into Apple Music...")
                    success, message = music_manager.open_file_with_music(file_path)
                    imported = success
                    import_error = message
                    _track_status(
                        logger,
                        label,
                        f"{'OK' if success else 'WARNING'}: {message}",
                        fg="green" if success else "yellow",
                        level="info" if success else "warning",
                    )
                if playlist_name:
                    music_counts["playlist_requested"] += 1
                    cloud_track = None
                    name_key = playlist_name.lower()
                    deferred = name_key in deferred_playlists
                    cloud_error = (
                        "An earlier track for this playlist is still pending."
                        if deferred
                        else "The local import could not be confirmed."
                    )
                    if wait_for_cloud and imported and not deferred:
                        _track_status(
                            logger,
                            label,
                            f"Waiting up to {wait_for_cloud}s for Music cloud status...",
                        )
                        cloud_track, cloud_error = music_manager.wait_for_cloud_track(
                            file_path, wait_for_cloud
                        )
                    if wait_for_cloud and cloud_track is None:
                        result = MusicResult(
                            False,
                            imported,
                            f"Playlist '{playlist_name}' deferred. {cloud_error} MP3 retained at "
                            f"{file_path}. Rerun the same command after checking Music.app.",
                        )
                    else:
                        _track_status(logger, label, f"Adding to playlist '{playlist_name}'...")
                        result = _add_to_playlist(
                            music_manager,
                            file_path,
                            playlist_name,
                            playlist_targets,
                            create_playlists,
                            cloud_track,
                        )
                    success, message = result.success, result.message
                    imported = imported or result.imported
                    if not import_first:
                        import_error = message
                    playlist_ok = success
                    music_counts["playlist_added"] += int(success)
                    if not success:
                        if wait_for_cloud:
                            deferred_playlists.add(name_key)
                        music_errors.append((url, "playlist", message))
                    _track_status(
                        logger,
                        label,
                        f"{'OK' if success else 'WARNING'}: {message}",
                        fg="green" if success else "yellow",
                        level="info" if success else "warning",
                    )
                music_counts["imported"] += int(imported)
                if not imported:
                    music_errors.append((url, "import", import_error))
            partial = (open_music or playlist_name) and (not imported or not playlist_ok)
            click.secho(
                f"{label}: {'Partial success (MP3 retained; Music stages incomplete)' if partial else 'Done!'}",
                fg="yellow" if partial else "green",
                bold=True,
            )
            if partial and strict_import:
                exit_code = ExitCode.ERROR
                if not effective_continue:
                    break
    finally:
        _print_run_summary(
            logger,
            succeeded,
            len(failed_items),
            failed_items,
            dry_run=dry_run,
            music_counts=music_counts,
            music_errors=music_errors,
        )

    if exit_code != ExitCode.SUCCESS:
        sys.exit(int(exit_code))


def _track_options(command):
    """Keep download and batch option names and defaults identical."""
    for option in reversed(
        [
            click.option(
                "--playlist",
                help="Playlist name; defaults to config. Pass an empty string to disable.",
            ),
            click.option(
                "--no-open/--open",
                default=None,
                help="Disable/enable automatic opening in Music. Defaults to config; playlist actions are independent.",
            ),
            click.option(
                "--continue-on-error/--stop-on-error",
                default=None,
                help="Continue/stop after an error. Defaults to config (stop).",
            ),
            click.option(
                "--strict-import",
                is_flag=True,
                help="Return exit code 1 for failed/unconfirmed Music imports or playlist actions; honors stop/continue-on-error.",
            ),
            click.option(
                "--wait-for-cloud",
                type=click.IntRange(1, 3600),
                metavar="SECONDS",
                help="Wait for each track's cloud status before adding it to a playlist.",
            ),
            click.option(
                "--dry-run",
                is_flag=True,
                help="Validate and preview without downloads, file writes, or Music actions.",
            ),
        ]
    ):
        command = option(command)
    return command


def _track_context(ctx, dry_run, playlist, no_open, continue_on_error):
    overrides = {}
    if playlist is not None:
        overrides["default_playlist"] = playlist
    if no_open is not None:
        overrides["open_music_app"] = not no_open
    if continue_on_error is not None:
        overrides["continue_on_error"] = continue_on_error
    return _context_state(ctx, log_to_file=not dry_run, overrides=overrides)


@cli.command()
@click.argument("urls", nargs=-1, required=True)
@_track_options
@click.pass_context
def download(
    ctx: click.Context,
    urls: Tuple[str, ...],
    playlist: Optional[str],
    no_open: Optional[bool],
    continue_on_error: Optional[bool],
    dry_run: bool = False,
    strict_import: bool = False,
    wait_for_cloud: Optional[int] = None,
):
    """Download one or more SoundCloud track URLs and import them into Apple Music."""
    state = _track_context(ctx, dry_run, playlist, no_open, continue_on_error)
    _run_tracks(
        state["config"],
        state["logger"],
        tuple(BatchTrack(url) for url in urls),
        playlist,
        no_open,
        continue_on_error,
        dry_run,
        strict_import=strict_import,
        wait_for_cloud=wait_for_cloud,
    )


@cli.command()
@click.argument("batch_file", type=click.Path(exists=True, dir_okay=False, readable=True))
@_track_options
@click.option("--create-playlists", is_flag=True, help="Create missing batch playlists in Music.")
@click.pass_context
def batch(
    ctx: click.Context,
    batch_file: str,
    playlist: Optional[str],
    continue_on_error: Optional[bool],
    dry_run: bool = False,
    no_open: Optional[bool] = None,
    strict_import: bool = False,
    create_playlists: bool = False,
    wait_for_cloud: Optional[int] = None,
):
    """Process a UTF-8 file of URLs with optional 'Playlist name:' headings.

    Blank lines and # comments are ignored. Invalid lines abort unless
    --continue-on-error is enabled.
    """
    state = _track_context(ctx, dry_run, playlist, no_open, continue_on_error)
    cfg, logger = state["config"], state["logger"]
    effective_continue = cfg.continue_on_error if continue_on_error is None else continue_on_error
    tracks, errors = URLValidator.parse_batch_file(batch_file)
    for line_num, error in errors:
        click.secho(f"ERROR: Line {line_num}: {error}", fg="red", err=True)
        logger.error(f"Line {line_num}: {error}")
    if any(line == 0 for line, _ in errors):
        _exit_with_error(
            logger,
            "Batch file could not be read. Check the path, permissions, and UTF-8 encoding.",
            exit_code=int(ExitCode.USAGE),
        )
    if not tracks:
        _exit_with_error(
            logger, "No valid URLs found in batch file.", exit_code=int(ExitCode.USAGE)
        )
    if errors and not effective_continue:
        _exit_with_error(
            logger,
            "Batch file validation failed. Fix the reported lines or use --continue-on-error to skip invalid URLs.",
            exit_code=int(ExitCode.USAGE),
        )
    if playlist is not None and any(track.playlist for track in tracks):
        raise _ClickExceptionWithExitCode(
            "Batch playlist headings cannot be combined with --playlist.", int(ExitCode.USAGE)
        )
    click.secho(f"OK: Found {len(tracks)} valid URL(s)", fg="green")
    _run_tracks(
        cfg,
        logger,
        tuple(tracks),
        playlist,
        no_open,
        continue_on_error,
        dry_run,
        input_errors=[(f"line {line}", error) for line, error in errors],
        numbered=True,
        strict_import=strict_import,
        create_playlists=create_playlists,
        wait_for_cloud=wait_for_cloud,
    )


@cli.group()
def config():
    """Manage SC2AM configuration."""


@cli.command()
@click.pass_context
def doctor(ctx: click.Context) -> None:
    """Check runtime and integration prerequisites without changing files or Music."""
    click.echo(f"Platform: {platform.system()} {platform.release()}")
    click.echo(f"Python: {platform.python_version()}")
    checks_ok = True

    try:
        version = yt_dlp_version()
    except RuntimeError as exc:
        checks_ok &= _doctor_check("yt-dlp", False, str(exc))
    else:
        checks_ok &= _doctor_check("yt-dlp", True, version)
    for tool in ("ffmpeg", "ffprobe"):
        location = shutil.which(tool)
        if location is None:
            checks_ok &= _doctor_check(tool, False, "not found on PATH")
            continue
        try:
            version_result = subprocess.run(
                [location, "-version"], capture_output=True, text=True, timeout=5, check=False
            )
            version_line = (version_result.stdout or version_result.stderr).splitlines()[0]
            version_ok = version_result.returncode == 0 and bool(version_line)
            detail = version_line if version_ok else f"could not read version ({location})"
        except (OSError, subprocess.TimeoutExpired, IndexError):
            version_ok = False
            detail = f"could not read version ({location})"
        checks_ok &= _doctor_check(tool, version_ok, detail)

    try:
        cfg = ConfigManager.get_config(
            ctx.obj.get("config_path"), overrides=ctx.obj.get("overrides", {})
        )
    except ConfigurationError as exc:
        click.echo(f"WARN: Configuration: {exc}")
        checks_ok = False
        download_dir = None
    else:
        download_dir = cfg.download_dir

    if download_dir is not None:
        if download_dir.exists():
            writable = download_dir.is_dir() and os.access(download_dir, os.W_OK)
            detail = "exists and is writable" if writable else "not a writable directory"
        else:
            ancestor = download_dir.parent
            while not ancestor.exists() and ancestor != ancestor.parent:
                ancestor = ancestor.parent
            writable = ancestor.is_dir() and os.access(ancestor, os.W_OK)
            detail = (
                f"does not exist; nearest existing parent {ancestor} is writable"
                if writable
                else f"does not exist; nearest existing parent {ancestor} is not writable"
            )
        checks_ok &= _doctor_check(f"Download directory ({download_dir})", writable, detail)

    if platform.system() == "Darwin":
        music_app = next(
            (
                path
                for path in (
                    Path("/System/Applications/Music.app"),
                    Path("/Applications/Music.app"),
                )
                if path.exists()
            ),
            None,
        )
        checks_ok &= _doctor_check(
            "Music.app", music_app is not None, str(music_app) if music_app else "not found"
        )
        osascript = shutil.which("osascript")
        checks_ok &= _doctor_check(
            "AppleScript tool", osascript is not None, osascript or "osascript not found on PATH"
        )
        click.echo(
            "INFO: Music automation permission and runtime behavior are not tested; "
            "checking them would require running automation."
        )
    else:
        checks_ok &= _doctor_check(
            "Music.app", False, "available only on macOS; Music integration cannot be used here"
        )
        click.echo("INFO: Music automation permission cannot be checked on this platform.")

    click.echo(
        "Doctor: all checked prerequisites are available." if checks_ok else "Doctor: issues found."
    )
    if not checks_ok:
        raise _ClickExceptionWithExitCode("Prerequisite checks failed.", int(ExitCode.ERROR))


@config.command("init")
@click.option("--force", is_flag=True, help="Overwrite existing config")
@click.pass_context
def config_init(ctx: click.Context, force: bool):
    """Create defaults at --config PATH or ~/.sc2am/config.yaml.

    Existing files are preserved unless --force is specified. Does not load config
    or environment overrides, so it can repair an invalid configuration.
    """
    target = (ctx.obj.get("config_path") or ConfigManager.CONFIG_FILE).expanduser()
    existed = target.exists()
    try:
        config_path = ConfigManager.create_default_config(force=force, config_path=target)
    except OSError as exc:
        raise click.ClickException(
            f"Could not create configuration file: {target}. Check the path and permissions."
        ) from exc
    if existed and not force:
        click.echo(
            f"Configuration file already exists at: {config_path}. Use --force to overwrite."
        )
    else:
        click.secho(f"OK: Configuration file created at: {config_path}", fg="green")


@config.command("show")
@click.pass_context
def config_show(ctx: click.Context):
    """Display effective settings after file, environment, and global CLI overrides."""
    cfg = _context_state(ctx, log_to_file=False)["config"]
    click.echo("\nCurrent Configuration:")
    click.echo("=" * 50)
    click.echo(f"Download Directory:  {cfg.download_dir}")
    click.echo(f"Default Playlist:    {cfg.default_playlist or '(none)'}")
    click.echo(f"Open Music App:      {cfg.open_music_app}")
    click.echo(f"Continue on Error:   {cfg.continue_on_error}")
    click.echo(f"Log Level:           {cfg.log_level}")
    click.echo(f"Log File:            {cfg.log_file or '(console only)'}")
    click.echo("=" * 50)


@config.command("migrate")
@click.option("--dry-run", is_flag=True, help="Show obsolete settings without writing files.")
@click.pass_context
def config_migrate(ctx: click.Context, dry_run: bool) -> None:
    """Remove obsolete settings from the selected YAML file and save a backup."""
    target = (ctx.obj.get("config_path") or ConfigManager.CONFIG_FILE).expanduser()
    try:
        removed, backup = ConfigManager.migrate(target, dry_run=dry_run)
    except ConfigurationError as exc:
        raise _ClickExceptionWithExitCode(str(exc), int(ExitCode.USAGE)) from exc
    except OSError as exc:
        raise click.ClickException(
            f"Could not migrate configuration file: {target}. Check the path and permissions."
        ) from exc
    if not removed:
        click.echo(f"No obsolete settings found in {target}.")
    elif dry_run:
        click.echo(f"DRY-RUN: Would remove obsolete settings: {', '.join(removed)}")
    else:
        click.echo(f"Migrated {target}. Removed obsolete settings: {', '.join(removed)}")
        click.echo(f"Original configuration saved to {backup}")


def main():
    """Main entry point."""
    try:
        cli(obj={})
    except Exception:
        logging.getLogger("sc2am").exception("Unhandled CLI error")
        click.secho(
            f"ERROR: An unexpected error occurred. {DIAGNOSTIC_HINT}",
            fg="red",
            err=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
