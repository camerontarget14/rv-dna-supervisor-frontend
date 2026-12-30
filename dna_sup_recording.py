#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""Recording a review for DNA: encoding RV's window and DNA's recording API.

RV grabs its own window as frames; this module turns them into an MP4 with
ffmpeg and talks to DNA about the recording:

1. ``POST /sessions/{id}/recordings`` when recording starts.
2. In-review changes go to DNA as usual, stamped with when they happened.
3. ``POST /recordings/{id}/stop`` when recording stops.
4. ``PUT /recordings/{id}/media/0`` uploads the file. DNA cuts it into one
   clip per version reviewed.

The microphone, when it is recorded, is kept beside the video as raw samples
and merged into the MP4 before the upload. The same samples go live to DNA's
audio socket for transcription; ``AudioFramer`` and ``audio_socket_url`` are
the parts of that which need no Qt.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable, List, Mapping, Optional, Tuple

from dna_sup_http import HttpResult, _base, _bad_response, _json_body, _send_json

SOURCE = "rv"
VIDEO_TRACK = {"id": "screen", "kind": "video", "role": "screen"}
AUDIO_TRACK = {"id": "mic", "kind": "audio", "role": "mic"}

# The microphone format DNA's audio socket takes: 16 kHz mono float32,
# little-endian, in frames of about 100 ms.
AUDIO_RATE = 16000
AUDIO_SAMPLE_BYTES = 4
AUDIO_FRAME_BYTES = AUDIO_RATE // 10 * AUDIO_SAMPLE_BYTES
MUX_TIMEOUT_S = 1800

FPS = 24
# Widest frame encoded. A Retina window is twice its size on screen; this
# keeps a recording readable without making hour-long files enormous.
MAX_WIDTH = 1920
# Frames waiting for ffmpeg before new ones are skipped rather than queued.
MAX_QUEUED_FRAMES = 8

FFMPEG_ENV = "DNA_FFMPEG"
FFMPEG_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")

UPLOAD_TIMEOUT_S = 3600
UPLOAD_BLOCK_BYTES = 1024 * 1024


# --- ffmpeg ------------------------------------------------------------------


def find_ffmpeg(
    environ: Optional[Mapping[str, str]] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
    is_executable: Callable[[str], bool] = lambda path: os.access(path, os.X_OK),
) -> Optional[str]:
    """Path of ffmpeg: ``DNA_FFMPEG``, then the PATH, then the usual places.

    RV does not ship ffmpeg, and an app started from the Dock does not get
    the shell's PATH, hence the fixed list.
    """
    environ = os.environ if environ is None else environ
    override = environ.get(FFMPEG_ENV)
    if override:
        return override if is_executable(override) else None
    found = which("ffmpeg")
    if found:
        return found
    for folder in FFMPEG_DIRS:
        candidate = os.path.join(folder, "ffmpeg")
        if is_executable(candidate):
            return candidate
    return None


def encoded_size(width: int, height: int, max_width: int = MAX_WIDTH) -> Tuple[int, int]:
    """Frame size to encode: no wider than ``max_width``, both sides even."""
    scale = min(1.0, max_width / width) if width > 0 else 1.0
    return (
        max(2, int(width * scale) // 2 * 2),
        max(2, int(height * scale) // 2 * 2),
    )


def fit_rect(
    source_width: int, source_height: int, width: int, height: int
) -> Tuple[int, int, int, int]:
    """Where a grabbed frame goes in a ``width`` x ``height`` recording.

    Returns ``(x, y, w, h)``. A frame of the recording's shape fills it; the
    even-size rounding of ``encoded_size`` can leave it a pixel or two off,
    which is stretched away rather than letterboxed. A frame of another shape
    (RV was resized) is centred with its proportions kept.
    """
    if source_width <= 0 or source_height <= 0:
        return 0, 0, width, height
    scale = min(width / source_width, height / source_height)
    w = min(width, round(source_width * scale))
    h = min(height, round(source_height * scale))
    if width - w <= 2 and height - h <= 2:
        return 0, 0, width, height
    return (width - w) // 2, (height - h) // 2, w, h


def ffmpeg_command(ffmpeg: str, width: int, height: int, path: str, fps: int = FPS) -> List[str]:
    """ffmpeg reading raw RGBA frames on stdin and writing an H.264 MP4.

    Frames are stamped with the time they arrive and the file is written at
    a constant rate, so a late or skipped frame repeats the one before it:
    the file is as long as the recording took, which is what lets DNA line
    it up with what was in review.
    """
    return [
        ffmpeg,
        "-nostdin", "-y", "-v", "error",
        "-use_wallclock_as_timestamps", "1",
        "-f", "rawvideo", "-pix_fmt", "rgba",
        "-s", f"{width}x{height}",
        "-i", "pipe:0",
        "-fps_mode", "cfr", "-r", str(fps),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        path,
    ]  # fmt: skip


class FrameWriter:
    """Feeds frames to ffmpeg from a thread of its own.

    RV's event loop is busy during playback, and a pipe drained from it
    carries too little; a thread doing blocking writes keeps up. ``offer``
    never blocks: when ffmpeg falls behind, the frame is skipped.
    """

    def __init__(self, command: List[str], popen=subprocess.Popen):
        self._command = command
        self._popen = popen
        self._frames: "queue.Queue[Optional[bytes]]" = queue.Queue(MAX_QUEUED_FRAMES)
        self._thread = threading.Thread(target=self._run, name="dna-recording", daemon=True)
        self._process = None
        self._stopping = False
        self.frames_written = 0
        self.frames_skipped = 0
        self.error: Optional[str] = None

    def start(self) -> None:
        self._process = self._popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self._thread.start()

    def offer(self, frame: bytes) -> bool:
        """Queue a frame; False if it was skipped or the writer has ended."""
        if self._stopping or self.error:
            return False
        try:
            self._frames.put_nowait(frame)
        except queue.Full:
            self.frames_skipped += 1
            return False
        return True

    @property
    def can_take_frame(self) -> bool:
        """Whether a frame offered now would be queued; check before grabbing."""
        return not (self._stopping or self.error or self._frames.full())

    def skip(self) -> None:
        self.frames_skipped += 1

    def stop(self) -> None:
        """Ask the writer to finish. Returns at once; see ``finished``."""
        if self._stopping:
            return
        self._stopping = True
        # A blocking put from a thread: the queue may be full, and the caller
        # is RV's main thread, which must not wait for ffmpeg.
        threading.Thread(target=self._frames.put, args=(None,), daemon=True).start()

    @property
    def finished(self) -> bool:
        return self._stopping and not self._thread.is_alive()

    def wait(self, timeout: float) -> bool:
        """Block until finished, for when RV is closing. True if it finished."""
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        process = self._process
        try:
            while True:
                frame = self._frames.get()
                if frame is None:
                    break
                process.stdin.write(frame)
                self.frames_written += 1
        except (OSError, ValueError) as error:  # ffmpeg went away
            self.error = f"ffmpeg stopped taking frames: {error}"
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            stderr = b""
            if process.stderr:
                stderr = process.stderr.read()
                process.stderr.close()
            code = process.wait(timeout=60)
        except Exception as error:  # still encoding after a minute, or worse
            process.kill()
            self.error = self.error or f"ffmpeg did not finish: {error}"
            return
        if code != 0:
            tail = stderr.decode("utf-8", "replace").strip()[-300:]
            self.error = f"ffmpeg failed ({code}): {tail}"


# --- Microphone ------------------------------------------------------------------


def audio_seconds(byte_count: int) -> float:
    """How long ``byte_count`` bytes of microphone audio last."""
    return byte_count / (AUDIO_RATE * AUDIO_SAMPLE_BYTES)


def audio_peak(samples: bytes) -> float:
    """The loudest sample in ``samples``, 0.0 to 1.0. 0.0 is pure silence."""
    count = len(samples) // AUDIO_SAMPLE_BYTES
    if not count:
        return 0.0
    values = struct.unpack(f"<{count}f", samples[: count * AUDIO_SAMPLE_BYTES])
    return max(max(values), -min(values))


class AudioFramer:
    """Cuts microphone audio into the frames DNA's audio socket takes.

    The microphone delivers whatever it has; ``feed`` returns the whole
    frames that makes, keeping the rest for the next call.
    """

    def __init__(self, frame_bytes: int = AUDIO_FRAME_BYTES):
        self._frame_bytes = frame_bytes
        self._rest = b""

    def feed(self, samples: bytes) -> List[bytes]:
        data = self._rest + samples
        whole = len(data) - len(data) % self._frame_bytes
        self._rest = data[whole:]
        return [data[i : i + self._frame_bytes] for i in range(0, whole, self._frame_bytes)]


def audio_socket_url(api_base_url: str, session_id: str, token: str) -> str:
    """DNA's socket for live microphone audio, for transcription."""
    base = _base(api_base_url)
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    query = urllib.parse.urlencode({"token": token})
    return f"{base}/ws/sessions/{session_id}/audio?{query}"


def audio_path_for(video_path: str) -> str:
    """Where a recording's microphone samples are kept until they are merged."""
    return os.path.splitext(video_path)[0] + ".f32"


def mux_command(
    ffmpeg: str, video: str, audio: str, audio_offset: float, path: str
) -> List[str]:
    """ffmpeg merging raw microphone samples into the recorded video.

    ``audio_offset`` is how many seconds after the video's first frame the
    first sample was heard; negative when the microphone started first. The
    video is copied as it is, and nothing runs past its end.
    """
    audio_input = ["-f", "f32le", "-ar", str(AUDIO_RATE), "-ac", "1"]
    # Silence after the last sample, cut where the video ends: the merged
    # file is exactly as long as the video was.
    filters = "apad"
    if audio_offset > 0:
        filters = f"adelay={round(audio_offset * 1000)}:all=1,apad"
    elif audio_offset < 0:
        audio_input += ["-ss", f"{-audio_offset:.3f}"]
    return [
        ffmpeg,
        "-nostdin", "-y", "-v", "error",
        "-i", video,
        *audio_input, "-i", audio,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "96k",
        "-af", filters, "-shortest",
        "-movflags", "+faststart",
        path,
    ]  # fmt: skip


def mux_audio(
    ffmpeg: str,
    video: str,
    audio: str,
    audio_offset: float,
    run=subprocess.run,
) -> Optional[str]:
    """Merge ``audio`` into ``video`` in place. Returns an error, or None.

    The video is only replaced once the merged file is complete, and the
    samples are only deleted once it has been: a failure leaves both as they
    were, so the video can still be sent without sound.
    """
    merged = video + ".merging.mp4"
    try:
        done = run(
            mux_command(ffmpeg, video, audio, audio_offset, merged),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=MUX_TIMEOUT_S,
        )
        if done.returncode != 0:
            tail = (done.stderr or b"").decode("utf-8", "replace").strip()[-300:]
            raise OSError(f"ffmpeg failed ({done.returncode}): {tail}")
        os.replace(merged, video)
    except (OSError, subprocess.SubprocessError) as error:
        try:
            os.remove(merged)
        except OSError:
            pass
        return str(error)
    try:
        os.remove(audio)
    except OSError:
        pass
    return None


# --- Time ----------------------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    """UTC ISO 8601 with milliseconds, as DNA's API reads it."""
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


# --- DNA API ---------------------------------------------------------------------


def session_recordings_url(api_base_url: str, session_id: str) -> str:
    return f"{_base(api_base_url)}/sessions/{session_id}/recordings"


def stop_url(api_base_url: str, recording_id: str) -> str:
    return f"{_base(api_base_url)}/recordings/{recording_id}/stop"


def media_url(
    api_base_url: str,
    recording_id: str,
    start: float,
    filename: str,
    with_audio: bool = False,
) -> str:
    fields = [
        ("start", f"{max(start, 0.0):.3f}"),
        ("filename", filename),
        ("track_id", VIDEO_TRACK["id"]),
    ]
    if with_audio:
        fields.append(("track_id", AUDIO_TRACK["id"]))
    query = urllib.parse.urlencode(fields)
    return f"{_base(api_base_url)}/recordings/{recording_id}/media/0?{query}"


def start_recording(
    api_base_url: str,
    session_id: str,
    started_at: datetime,
    headers: Mapping[str, str],
    opener=urllib.request.urlopen,
    with_audio: bool = False,
    live_audio: bool = False,
) -> Tuple[Optional[str], HttpResult]:
    """Tell DNA a recording began at ``started_at`` on RV's clock.

    ``with_audio`` says the microphone is being recorded too. ``live_audio``
    says the sound is not RV's: DNA is to keep the audio it is already being
    sent for this session (a microphone picked in the web app) and put it
    under the picture.

    Returns the recording's ID. DNA answers 404 when recording is switched
    off on the server and 409 when the session is already being recorded.
    """
    body = {
        "source": SOURCE,
        "client_started_at": iso(started_at),
        "tracks": [VIDEO_TRACK, AUDIO_TRACK] if with_audio else [VIDEO_TRACK],
    }
    if live_audio:
        body["live_audio"] = True
    result = _send_json(
        "POST",
        session_recordings_url(api_base_url, session_id),
        body,
        headers,
        opener,
    )
    if not result.ok:
        return None, result
    body = _json_body(result)
    recording_id = body.get("_id") or body.get("id") if isinstance(body, Mapping) else None
    if not recording_id:
        return None, _bad_response(result, "no recording id")
    return str(recording_id), result


def stop_recording(
    api_base_url: str,
    recording_id: str,
    stopped_at: datetime,
    headers: Mapping[str, str],
    opener=urllib.request.urlopen,
) -> HttpResult:
    """Tell DNA the recording stopped. 409 means it was already stopped."""
    return _send_json(
        "POST",
        stop_url(api_base_url, recording_id),
        {"occurred_at": iso(stopped_at)},
        headers,
        opener,
    )


class _CountingFile:
    """A file that reports how much of it has been read."""

    def __init__(self, file, progress: Optional[Callable[[int], None]]):
        self._file = file
        self._progress = progress
        self._sent = 0

    def read(self, size: int = -1) -> bytes:
        data = self._file.read(UPLOAD_BLOCK_BYTES if size is None or size < 0 else size)
        self._sent += len(data)
        if self._progress:
            self._progress(self._sent)
        return data


def upload_media(
    api_base_url: str,
    recording_id: str,
    path: str,
    start: float,
    headers: Mapping[str, str],
    progress: Optional[Callable[[int], None]] = None,
    opener=urllib.request.urlopen,
    with_audio: bool = False,
) -> HttpResult:
    """Upload the recording's file as its only media. Never raises.

    ``start`` is how many seconds into the recording the file's first frame
    is. The file is streamed, not read into memory. Sending it again
    replaces the earlier upload, so a failed upload can be retried.
    """
    url = media_url(api_base_url, recording_id, start, os.path.basename(path), with_audio)
    result = HttpResult(ok=False, status=None, url=url, request_body=path, method="PUT")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as file:
            request = urllib.request.Request(
                url,
                data=_CountingFile(file, progress),
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(size),
                    "Accept": "application/json",
                    **dict(headers),
                },
                method="PUT",
            )
            with opener(request, timeout=UPLOAD_TIMEOUT_S) as response:
                status = int(getattr(response, "status", None) or response.getcode())
                return replace(
                    result,
                    ok=200 <= status < 300,
                    status=status,
                    response_body=response.read().decode("utf-8", errors="replace"),
                )
    except urllib.error.HTTPError as error:
        try:
            response_body = error.read().decode("utf-8", errors="replace")
        except Exception:
            response_body = str(error.reason or error)
        return replace(result, status=int(error.code), response_body=response_body)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return replace(result, response_body=str(error))


def failure_message(result: HttpResult, doing: str) -> str:
    """What to tell the user when a recording request failed."""
    if result.status is None:
        return f"DNA unreachable: could not {doing}"
    if result.status == 401:
        return "DNA sign-in expired. Choose DNA > Sign In..."
    if result.status == 404:
        return f"Could not {doing}: recording is not available on this DNA server"
    detail = _json_body(result)
    reason = detail.get("detail") if isinstance(detail, Mapping) else None
    if isinstance(reason, str) and reason:
        return f"Could not {doing}: {reason}"
    return f"Could not {doing} (DNA answered {result.status})"


# --- Recordings waiting to be uploaded ----------------------------------------------
#
# Each recording has a small file beside it saying where it goes, until DNA
# has it. Several can be waiting: one being recorded, others being sent.

LEGACY_PENDING = "pending.json"


def recordings_folder(home: Optional[str] = None) -> str:
    return os.path.join(home or os.path.expanduser("~"), ".dna", "recordings")


def pending_path(folder: str, recording_id: Optional[str] = None) -> str:
    name = f"pending-{recording_id}.json" if recording_id else LEGACY_PENDING
    return os.path.join(folder, name)


def save_pending(folder: str, pending: Mapping) -> None:
    """Remember a recording whose file has not reached DNA yet."""
    os.makedirs(folder, exist_ok=True)
    path = pending_path(folder, pending["recording_id"])
    partial = path + ".partial"
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(dict(pending), f)
    os.replace(partial, path)


def _read_pending(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            pending = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(pending, dict):
        return None
    required = ("recording_id", "api_base_url", "path")
    if not all(isinstance(pending.get(key), str) and pending[key] for key in required):
        return None
    if not os.path.isfile(pending["path"]):
        return None
    return pending


def _pending_files(folder: str) -> List[str]:
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return [
        os.path.join(folder, name)
        for name in sorted(names)
        if name == LEGACY_PENDING or (name.startswith("pending-") and name.endswith(".json"))
    ]


def list_pending(folder: str) -> List[dict]:
    """Recordings waiting to be uploaded whose files are still there, oldest first."""
    found = {}
    for path in _pending_files(folder):
        pending = _read_pending(path)
        if pending:
            found.setdefault(pending["recording_id"], pending)
    return sorted(
        found.values(),
        key=lambda p: (str(p.get("stopped_at") or "~"), p["recording_id"]),
    )


def load_pending(folder: str, recording_id: Optional[str] = None) -> Optional[dict]:
    """One waiting recording: the one asked for, or else the oldest."""
    for pending in list_pending(folder):
        if recording_id is None or pending["recording_id"] == recording_id:
            return pending
    return None


def clear_pending(
    folder: str, recording_id: Optional[str] = None, delete_file: bool = True
) -> None:
    """Forget a waiting recording, or all of them, with their files."""
    for path in _pending_files(folder):
        pending = _read_pending(path)
        if recording_id is not None and (
            not pending or pending["recording_id"] != recording_id
        ):
            continue
        if pending and delete_file:
            for media in (pending["path"], pending.get("audio_path")):
                if not isinstance(media, str) or not media:
                    continue
                try:
                    os.remove(media)
                except OSError:
                    pass
        try:
            os.remove(path)
        except OSError:
            pass
