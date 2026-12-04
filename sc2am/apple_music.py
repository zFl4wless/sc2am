"""
Apple Music integration for sc2am.
Handles opening MP3s with Apple Music and playlist management.
"""

import json
from dataclasses import dataclass
import hashlib
import re
import logging
import subprocess
import platform
import time
from pathlib import Path
from typing import List, Optional, Tuple

from mutagen.id3 import ID3, ID3NoHeaderError, COMM

from .history import History
from .music_script import MUSIC_SCRIPT
from .logger import DIAGNOSTIC_HINT

logger = logging.getLogger(__name__)
_AUTOMATION_DENIED = "(-1743)"
_NOT_STARTED = "SC2AM_NOT_STARTED:"
_NOT_STARTED_REPLY = re.compile(r"(?:^|: execution error: )" + _NOT_STARTED)


def _music_error_detail(error: str) -> str:
    if error.rstrip().endswith(_AUTOMATION_DENIED):
        return (
            "macOS denied control of Music.app (-1743). Allow the calling app to control "
            "Music in System Settings > Privacy & Security > Automation."
        )
    not_started = _NOT_STARTED_REPLY.search(error)
    if not_started:
        error = error[not_started.end() :].removesuffix(" (-2700)")
    return error.strip().rstrip(".") + "." if error.strip() else ""


@dataclass(frozen=True)
class MusicResult:
    """Local library and playlist evidence, including a partially completed import."""

    success: bool
    imported: bool
    message: str


@dataclass(frozen=True)
class PlaylistTarget:
    """A run-scoped destination pinned to a Music library and playlist."""

    name: str
    library_id: str
    playlist_id: str


@dataclass(frozen=True)
class CloudTrack:
    """The library and track checked for cloud readiness."""

    library_id: str
    track_id: str


class MusicCommandTimeout(RuntimeError):
    """A read-only Music command exceeded its deadline."""


class AppleMusicManager:
    """Manages interaction with Apple Music on macOS."""

    _MAX_RETRIES = 3
    _RETRY_DELAY_SECONDS = 1.0
    _COMMAND_TIMEOUT_SECONDS = 30
    _CLOUD_POLL_SECONDS = 2.0
    _CLOUD_READY = frozenset(("uploaded", "matched", "purchased", "subscription"))
    _CLOUD_PENDING = frozenset(("unknown", "not uploaded"))
    _RETRYABLE_PATTERNS = (
        "appleevent timed out",
        "application isn't responding",
        "application is not responding",
        "busy",
        "connection refused",
        "connection reset",
        "gateway timeout",
        "service unavailable",
        "temporarily unavailable",
        "temporary failure",
        "timed out",
        "timeout",
        "try again",
    )

    def __init__(self):
        """Initialize Apple Music manager."""
        self._check_platform()

    @staticmethod
    def _check_platform() -> None:
        """Verify running on macOS."""
        if platform.system() != "Darwin":
            logger.warning(
                "Apple Music manager requires macOS. Current system: " + platform.system()
            )

    @classmethod
    def _is_retryable_error(cls, stderr: str) -> bool:
        lowered = (stderr or "").lower()
        return any(pattern in lowered for pattern in cls._RETRYABLE_PATTERNS)

    @classmethod
    def _sleep_before_retry(cls, attempt: int) -> None:
        time.sleep(cls._RETRY_DELAY_SECONDS * attempt)

    @classmethod
    def _run_command_with_retry(
        cls,
        cmd: list[str],
        operation: str,
        *,
        read_only: bool = False,
        timeout: Optional[float] = None,
    ) -> Tuple[bool, Optional[subprocess.CompletedProcess], str]:
        """Bound each attempt; retry only operations that cannot import tracks."""
        attempts = cls._MAX_RETRIES if timeout is None else 1
        limit = cls._COMMAND_TIMEOUT_SECONDS if timeout is None else timeout
        for attempt in range(1, attempts + 1):
            try:
                completed = subprocess.run(cmd, capture_output=True, text=True, timeout=limit)
            except subprocess.TimeoutExpired as exc:
                result = None
                error = (
                    f"{operation} timed out after {limit:g} seconds. "
                    "Open Music.app and check for permission prompts or an unresponsive app"
                )
                if timeout is not None and read_only:
                    raise MusicCommandTimeout(error) from exc
            else:
                if completed.returncode == 0:
                    return True, completed, ""

                result = completed
                error = (completed.stderr or completed.stdout or "Unknown error").strip()

            if _NOT_STARTED_REPLY.search(error) or error.endswith(_AUTOMATION_DENIED):
                return False, result, error
            # Even a nonzero exit can follow a partial mutation, so do not replay it.
            if not read_only:
                return (
                    False,
                    result,
                    f"{error}. This command was not retried because Music may already have "
                    "applied the change",
                )

            if attempt < attempts and (result is None or cls._is_retryable_error(error)):
                logger.warning(
                    f"{operation} failed temporarily on attempt {attempt}/{cls._MAX_RETRIES}: {error}"
                )
                cls._sleep_before_retry(attempt)
                continue

            return False, result, error

        return False, None, "Unknown error"

    @classmethod
    def _run_osascript(
        cls,
        applescript: str,
        operation: str,
        arguments: Optional[List[str]] = None,
        *,
        read_only: bool = False,
        timeout: Optional[float] = None,
    ) -> Tuple[bool, Optional[subprocess.CompletedProcess], str]:
        command = ["osascript", "-e", applescript, *(arguments or [])]
        try:
            if timeout is not None:
                return cls._run_command_with_retry(
                    command, operation, read_only=read_only, timeout=timeout
                )
            return cls._run_command_with_retry(command, operation, read_only=read_only)
        except FileNotFoundError:
            return False, None, f"{_NOT_STARTED} osascript is unavailable. Use SC2AM on macOS."

    @classmethod
    def open_file_with_music(cls, file_path: Path) -> Tuple[bool, str]:
        """Import and confirm a library track (a successful dispatch is insufficient)."""
        result = cls._import(file_path)
        return result.success, result.message

    @classmethod
    def add_to_playlist(cls, file_path: Path, playlist_name: str) -> Tuple[bool, str]:
        """Reuse a confirmed library track and verify playlist membership."""
        result = cls.add_to_playlist_result(file_path, playlist_name)
        return result.success, result.message

    @classmethod
    def add_to_playlist_result(cls, file_path: Path, playlist_name: str) -> MusicResult:
        """Return confirmed import evidence even if playlist membership fails."""
        if not file_path.is_file():
            return MusicResult(False, False, "The downloaded file was not found.")
        resolved, error = cls._resolve_playlist_name(playlist_name)
        if resolved is None:
            return MusicResult(False, False, error)
        return cls._import(file_path, resolved)

    @classmethod
    def resolve_playlist(
        cls, playlist_name: str, *, library_id: str = ""
    ) -> Tuple[Optional[PlaylistTarget], str]:
        """Resolve a writable destination once, before this run's playlist imports."""
        resolved, error = cls._resolve_playlist_name(playlist_name)
        if resolved is None:
            return None, error
        return cls._resolve_playlist_target(resolved, library_id)

    @classmethod
    def _resolve_playlist_target(
        cls, name: str, library_id: str = ""
    ) -> Tuple[Optional[PlaylistTarget], str]:
        try:
            state = cls._music_state(Path("."), name, "", library_id=library_id, action="resolve")
        except Exception as exc:
            logger.exception("Could not resolve Music playlist", extra={"diagnostic_only": True})
            return None, (
                f"Could not resolve playlist '{name}' in Music.app. {_music_error_detail(str(exc))} "
                f"{DIAGNOSTIC_HINT}"
            )
        return PlaylistTarget(name, state["library"], state["playlist"]), ""

    @classmethod
    def ensure_playlist(
        cls, playlist_name: str, download_dir: Path, *, library_id: str = ""
    ) -> Tuple[Optional[PlaylistTarget], str]:
        """Create a missing regular playlist once, then confirm it in the same library."""
        try:
            with History(download_dir) as history, history.music_lock():
                return cls._ensure_playlist(playlist_name, library_id)
        except Exception as exc:
            logger.exception("Could not prepare Music playlist", extra={"diagnostic_only": True})
            return None, (
                f"Could not prepare playlist '{playlist_name}' in Music.app. "
                f"{_music_error_detail(str(exc))} {DIAGNOSTIC_HINT}"
            )

    @classmethod
    def _ensure_playlist(
        cls, playlist_name: str, library_id: str
    ) -> Tuple[Optional[PlaylistTarget], str]:
        name, error = cls._resolve_playlist_name(playlist_name, allow_missing=True)
        if name is not None:
            return cls._resolve_playlist_target(name, library_id)
        if error:
            return None, error
        name = playlist_name.strip()
        library_id = cls._music_state(Path("."), "", "", library_id=library_id, action="resolve")[
            "library"
        ]
        created_id = ""
        creation_error = ""
        try:
            created_id = cls._music_state(
                Path("."), name, "", library_id=library_id, action="ensure"
            )["playlist"]
        except (OSError, RuntimeError) as exc:
            logger.exception("Could not create Music playlist", extra={"diagnostic_only": True})
            creation_error = _music_error_detail(str(exc))
        # A lost reply can follow creation. Confirm by lookup, without replaying it.
        resolved, error = cls._resolve_playlist_name(name)
        if resolved is not None:
            target, error = cls._resolve_playlist_target(resolved, library_id)
            if target is not None and created_id and target.playlist_id != created_id:
                return (
                    None,
                    f"Playlist '{name}' changed during creation. Check Music.app and rerun.",
                )
            return target, error
        details = " ".join(filter(None, (creation_error, error)))
        return None, (
            f"Could not confirm creation of playlist '{name}' in Music.app. {details} "
            "Check Music.app and rerun to recheck the playlist."
        )

    @classmethod
    def add_to_resolved_playlist_result(
        cls, file_path: Path, target: PlaylistTarget, *, cloud_track: Optional[CloudTrack] = None
    ) -> MusicResult:
        """Use the pinned destination; live validation must never select a replacement."""
        return cls._import(file_path, target.name, target, cloud_track=cloud_track)

    @classmethod
    def wait_for_cloud_track(
        cls, file_path: Path, seconds: int
    ) -> Tuple[Optional[CloudTrack], str]:
        """Check the confirmed library track, without writing to Music or to the MP3."""
        deadline = time.monotonic() + seconds
        path = file_path.resolve()
        try:
            with History(path.parent) as history:
                record = history.get("file:" + str(path))
                if record is None:
                    return None, "No confirmed Music track was recorded for this MP3."
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return (
                        None,
                        "The wait expired before the active Music library could be checked.",
                    )
                library_id = cls._music_state(
                    path,
                    "",
                    "",
                    action="resolve",
                    timeout=min(remaining, cls._COMMAND_TIMEOUT_SECONDS),
                )["library"]
                track_id = history.get(f'music:{library_id}:{record["source"]}')
            if not track_id:
                return None, "The confirmed track is unavailable in the active Music library."

            last_status = "unknown"
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    state = cls._music_state(
                        path,
                        "",
                        "",
                        track_id,
                        library_id,
                        action="cloud",
                        timeout=min(remaining, cls._COMMAND_TIMEOUT_SECONDS),
                    )
                except MusicCommandTimeout:
                    if time.monotonic() >= deadline:
                        break
                    raise
                last_status = state["cloud_status"]
                if last_status in cls._CLOUD_READY:
                    return CloudTrack(library_id, track_id), ""
                if last_status not in cls._CLOUD_PENDING:
                    return None, f"Music reports cloud status '{last_status}'."
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(cls._CLOUD_POLL_SECONDS, remaining))
            return (
                None,
                f"Music did not finish synchronizing within {seconds}s (status: {last_status}).",
            )
        except Exception as exc:
            logger.exception("Could not check Music cloud status", extra={"diagnostic_only": True})
            return (
                None,
                f"Could not check the track's cloud status. {_music_error_detail(str(exc))}",
            )

    @staticmethod
    def _mark_file(file_path: Path, marker: str) -> None:
        """Replace source markers in any ASCII letter case before a new import."""
        try:
            tags = ID3(str(file_path))
        except ID3NoHeaderError:
            tags = ID3()
        comments = tags.getall("COMM")
        changed = False
        for frame in comments:
            cleaned = [
                re.sub(r"sc2am:[0-9a-f]{64}", "", text, flags=re.IGNORECASE | re.ASCII)
                for text in frame.text
            ]
            if cleaned != frame.text:
                frame.text = cleaned
                changed = True
        existing = next(
            (frame for frame in comments if frame.desc == "" and frame.lang == "eng"), None
        )
        text = "\n".join(existing.text) if existing else ""
        separator = "\n" if text and not text.endswith("\n") else ""
        marked = text + separator + marker
        if existing is None or existing.text != [marked]:
            tags.add(COMM(encoding=3, lang="eng", desc="", text=[marked]))
            changed = True
        if changed:
            tags.save(str(file_path), v2_version=3)

    @classmethod
    def _music_state(
        cls,
        path: Path,
        playlist: str,
        marker: str,
        track_id: str = "",
        library_id: str = "",
        action: str = "lookup",
        playlist_id: str = "",
        timeout: Optional[float] = None,
    ) -> dict:
        timeout_option = {"timeout": timeout} if timeout is not None else {}
        success, result, error = cls._run_osascript(
            MUSIC_SCRIPT,
            {
                "lookup": "Checking Music import",
                "resolve": "Checking Music destination",
                "cloud": "Checking Music cloud status",
                "ensure": "Creating Music playlist",
                "import": "Importing into Music",
                "playlist": "Adding track to Music playlist",
                "playlist-cloud": "Adding cloud-ready track to Music playlist",
            }[action],
            [str(path), playlist, marker, track_id, library_id, action, playlist_id],
            read_only=action in ("lookup", "resolve", "cloud"),
            **timeout_option,
        )
        if not success or result is None:
            raise RuntimeError(error or "Music did not return a confirmed track reference.")
        fields = result.stdout.strip().split("|")
        if (
            len(fields) != (5 if action == "cloud" else 4)
            or not re.fullmatch(r"[0-9A-Fa-f]{16}", fields[0])
            or any(value and not re.fullmatch(r"[0-9A-Fa-f]{16}", value) for value in fields[1:3])
            or fields[3] not in ("0", "1")
            or (bool(playlist) != bool(fields[2]))
            or (fields[3] == "1" and (not fields[1] or not fields[2]))
            or (library_id and library_id != fields[0])
            or (playlist_id and playlist_id != fields[2])
            or (action in ("resolve", "ensure") and (fields[1] or fields[3] != "0"))
            or (action == "cloud" and (not track_id or fields[1] != track_id or not fields[4]))
        ):
            raise RuntimeError("Music did not return a valid library/track confirmation.")
        state = dict(
            library=fields[0], track=fields[1], playlist=fields[2], member=fields[3] == "1"
        )
        if action == "cloud":
            state["cloud_status"] = fields[4].lower()
        return state

    @classmethod
    def _import(
        cls,
        file_path: Path,
        playlist: str = "",
        target: Optional[PlaylistTarget] = None,
        *,
        cloud_track: Optional[CloudTrack] = None,
    ) -> MusicResult:
        if not file_path.is_file():
            return MusicResult(False, False, "The downloaded file was not found.")
        if file_path.suffix.lower() != ".mp3":
            return MusicResult(False, False, "The selected file is not an MP3.")
        if file_path.is_symlink():
            return MusicResult(False, False, "Use the verified MP3 file, not a symbolic link.")
        path = file_path.resolve()
        imported = False
        stage = "destination" if playlist else "import"
        pending_mutation = False
        try:
            if cloud_track and (target is None or cloud_track.library_id != target.library_id):
                raise RuntimeError(
                    "The active Music library changed. Rerun to check cloud status again."
                )
            with History(path.parent) as history, history.music_lock():
                source = history.file_source(path)
                marker = "sc2am:" + hashlib.sha256(source.encode()).hexdigest()
                # Discover the active library before using a stored persistent ID.
                state = cls._music_state(
                    path,
                    playlist,
                    "",
                    library_id=target.library_id if target else "",
                    action="resolve",
                    playlist_id=target.playlist_id if target else "",
                )
                stage = "import"
                key = "music:" + state["library"] + ":" + source
                known = history.get(key) or ""
                state = cls._music_state(
                    path,
                    playlist,
                    marker,
                    known,
                    state["library"],
                    playlist_id=state["playlist"],
                )
                imported = bool(state["track"])
                if cloud_track and state["track"] != cloud_track.track_id:
                    stage = "playlist"
                    raise RuntimeError("The cloud-ready track changed. Rerun to check it again.")
                for stage in (["import", "playlist"] if playlist else ["import"]):
                    pending = (
                        key
                        + ":pending:"
                        + (state["playlist"] if stage == "playlist" else "library")
                    )
                    confirmed = bool(state["track"]) if stage == "import" else state["member"]
                    if confirmed:
                        history.put(key, state["track"])
                        history.delete(pending)
                        continue
                    if history.get(pending):
                        pending_mutation = True
                        raise RuntimeError(
                            "A previous Music mutation is still unconfirmed and was not repeated."
                        )
                    if stage == "import":
                        cls._mark_file(path, marker)
                        history.refresh_file(path, source)
                    # Commit intent BEFORE sending the event. A crash, timeout or
                    # lost response must leave a durable barrier against replay.
                    history.put(pending, {"path": str(path), "stage": stage, "playlist": playlist})
                    pending_mutation = True
                    mutation_error = ""
                    try:
                        changed = cls._music_state(
                            path,
                            playlist,
                            marker,
                            state["track"],
                            state["library"],
                            "playlist-cloud" if cloud_track and stage == "playlist" else stage,
                            state["playlist"],
                        )
                        if changed["track"]:
                            history.put(key, changed["track"])
                    except RuntimeError as exc:
                        mutation_error = str(exc)
                        if _NOT_STARTED_REPLY.search(mutation_error) or mutation_error.endswith(
                            _AUTOMATION_DENIED
                        ):
                            history.delete(pending)
                            pending_mutation = False
                            raise
                    # Read-only reconciliation also handles a timed-out event that
                    # Music completed. No mutating subprocess is blindly retried.
                    state = cls._music_state(
                        path,
                        playlist,
                        marker,
                        history.get(key) or state["track"],
                        state["library"],
                        playlist_id=state["playlist"],
                    )
                    confirmed = bool(state["track"]) if stage == "import" else state["member"]
                    if not confirmed:
                        raise RuntimeError(
                            (mutation_error + " " if mutation_error else "")
                            + "Music has not confirmed the requested change."
                        )
                    imported = bool(state["track"])
                    history.put(key, state["track"])
                    history.delete(pending)
                    pending_mutation = False
                return MusicResult(
                    True,
                    imported,
                    (
                        f"Added to playlist '{playlist}'"
                        if playlist
                        else "Import confirmed in Apple Music"
                    ),
                )
        except Exception as exc:
            problem = {
                "destination": f"Could not prepare playlist '{playlist}' in Music.app.",
                "playlist": f"Could not confirm playlist addition to '{playlist}' in Music.app.",
                "import": "Could not confirm the Music import in Music.app.",
            }[stage]
            logger.exception(problem, extra={"diagnostic_only": True})
            retry = (
                "Check Music.app and rerun the same command to reconcile. SC2AM will recheck "
                "the result before attempting further changes. If still unresolved, see "
                "docs/music-import-validation.md."
                if pending_mutation
                else "Rerun the same command to recheck Music and reuse the MP3."
            )
            return MusicResult(
                False,
                imported,
                (
                    f"{problem} {_music_error_detail(str(exc))} "
                    f"MP3 retained at {path}. {retry} {DIAGNOSTIC_HINT}"
                ),
            )

    @staticmethod
    def get_playlists() -> Tuple[bool, List[str], str]:
        """
        Get list of available playlists in Apple Music.

        Returns:
            Tuple of (success, playlist_names, message)
        """
        applescript = """
        use framework "Foundation"
        use scripting additions
        tell application "Music"
            set playlistNames to name of playlists
        end tell
        set namesArray to current application's NSArray's arrayWithArray:playlistNames
        set jsonData to current application's NSJSONSerialization's dataWithJSONObject:namesArray options:0 |error|:(missing value)
        return (current application's NSString's alloc()'s initWithData:jsonData encoding:(current application's NSUTF8StringEncoding)) as text
        """

        try:
            success, result, error = AppleMusicManager._run_osascript(
                applescript,
                "Fetching playlists",
                read_only=True,
            )

            if not success or result is None:
                logger.error("Failed to get playlists: %s", error, extra={"diagnostic_only": True})
                return (
                    False,
                    [],
                    f"Could not retrieve playlists from Music.app. {_music_error_detail(error)}".strip(),
                )

            # JSON preserves punctuation, Unicode, whitespace and duplicate names.
            playlists = json.loads(result.stdout)
            if not isinstance(playlists, list) or not all(
                isinstance(name, str) for name in playlists
            ):
                raise ValueError("Expected a JSON array of playlist names")
            if not playlists:
                return True, [], "No playlists found"

            logger.debug(f"Found {len(playlists)} playlists")
            return True, playlists, "Playlists retrieved"

        except Exception:
            logger.exception("Error fetching playlists", extra={"diagnostic_only": True})
            return (
                False,
                [],
                "Could not retrieve playlists from Apple Music due to an unexpected error. "
                f"Confirm Music.app is installed and accessible. {DIAGNOSTIC_HINT}",
            )

    @staticmethod
    def _resolve_playlist_name(
        playlist_name: str, *, allow_missing: bool = False
    ) -> Tuple[Optional[str], str]:
        normalized_name = playlist_name.strip()
        if not normalized_name:
            return None, "Please provide a playlist name."

        success, playlists, message = AppleMusicManager.get_playlists()
        if not success:
            return None, message

        matches = [
            playlist
            for playlist in playlists
            if playlist.strip().lower() == normalized_name.lower()
        ]
        if not matches:
            if allow_missing:
                return None, ""
            return (
                None,
                f'Playlist "{normalized_name}" was not found in Apple Music. Please check the name and try again.',
            )

        if len(matches) > 1:
            return (
                None,
                f'Multiple playlists named "{normalized_name}" were found in Apple Music. Please rename one of them or choose a unique playlist name.',
            )

        return matches[0], f'Playlist "{matches[0]}" selected.'
