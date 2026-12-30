#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""Recording a review in RV for DNA: start, stop, and getting the file there.

RV's window is grabbed 24 times a second and encoded by ffmpeg into a file on
this computer, with the microphone beside it. The microphone also goes live
to DNA, which transcribes it against the version in review. When recording
stops the file is sent to DNA, which cuts it into a clip per version from
the in-review changes RV reported meanwhile.

``Recorder`` holds all of that for the mode, which owns the menu. It lives on
RV's main thread; only the upload runs on a thread of its own.
"""

import os
import threading
from datetime import datetime, timedelta

from PySide6 import QtCore, QtGui

from dna_sup_audio import LiveAudio, Microphone
from dna_sup_recording import (
    FPS,
    FrameWriter,
    audio_path_for,
    audio_seconds,
    clear_pending,
    encoded_size,
    failure_message,
    ffmpeg_command,
    find_ffmpeg,
    fit_rect,
    iso,
    list_pending,
    load_pending,
    mux_audio,
    recordings_folder,
    save_pending,
    start_recording,
    stop_recording,
    upload_media,
    utc_now,
)

# RV is closing: how long to let ffmpeg finish the file before giving up.
CLOSE_WAIT_S = 5.0
POLL_MS = 200
# How long the microphone and DNA's transcription get to answer before the
# start is called off. The first transcription after its server restarts
# loads a model, which takes a while.
AUDIO_READY_TIMEOUT_MS = 30000
NO_TRANSCRIPTION = "DNA's live transcription could not be reached."
NO_FFMPEG = (
    "Recording needs ffmpeg, which was not found on this computer.\n\n"
    "Install it (for example: brew install ffmpeg), or set the DNA_FFMPEG "
    "environment variable to its full path, then restart RV."
)
PICTURE_ONLY = (
    "Record the picture without the microphone?\n\n"
    "Nothing will be transcribed, so DNA will have nothing to write notes from."
)
SEND_LATER = "DNA > Send Unsent Recording to DNA"


def fit_image(image, width, height):
    """A grabbed frame as a ``width`` x ``height`` image for the recording."""
    if image.width() == width and image.height() == height:
        return image
    x, y, w, h = fit_rect(image.width(), image.height(), width, height)
    scaled = image.scaled(w, h)
    if (w, h) == (width, height):
        return scaled
    # A grab from a Retina display is marked as two pixels to the point, and
    # a painter would draw it at half size: paint it in plain pixels.
    scaled.setDevicePixelRatio(1.0)
    canvas = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGBA8888)
    canvas.fill(QtGui.QColor(0, 0, 0))
    painter = QtGui.QPainter(canvas)
    painter.drawImage(QtCore.QRect(x, y, w, h), scaled)
    painter.end()
    return canvas


class Recorder:
    """One recording at a time, and the earlier ones on their way to DNA.

    The mode passes in what the recorder needs of RV:

    - ``session()``: the signed-in DnaSession, or None.
    - ``grab()``: RV's window as a QImage.
    - ``changed()``: the recording state changed (redraw the menu).
    - ``started()``: a recording has begun (report what is on screen).
    - ``say(message)``: a line over the viewer.
    - ``warn(message)``: a dialog.
    - ``ask(message)``: a yes/no dialog; True for yes.
    - ``debug(result)``: an HttpResult, for debug mode.
    """

    def __init__(self, session, grab, changed, started, say, warn, ask, debug):
        self._session = session
        self._grab = grab
        self._changed = changed
        self._started = started
        self._say = say
        self._warn = warn
        self._ask = ask
        self._debug = debug
        self._starting = None  # waiting for the microphone and transcription
        self._recording = None  # being recorded now
        self._finishing = []  # stopped; ffmpeg is completing their files
        self._upload_queue = []  # recording ids to send, in order
        self._upload = None  # the file on its way to DNA
        # Its own folder: the rv-dna package keeps recordings one level up.
        self._folder = os.path.join(recordings_folder(), "supervisor")
        self._frame_timer = QtCore.QTimer()
        self._frame_timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self._frame_timer.setInterval(int(1000 / FPS))
        self._frame_timer.timeout.connect(self._record_frame)
        self._poll_timer = QtCore.QTimer()
        self._poll_timer.setInterval(POLL_MS)
        self._poll_timer.timeout.connect(self._poll)
        self._audio_ready_timer = QtCore.QTimer()
        self._audio_ready_timer.setSingleShot(True)
        self._audio_ready_timer.setInterval(AUDIO_READY_TIMEOUT_MS)
        self._audio_ready_timer.timeout.connect(
            lambda: self._call_off(NO_TRANSCRIPTION)
        )

    # -- What is going on ----------------------------------------------------

    @property
    def starting(self):
        return self._starting is not None

    @property
    def recording(self):
        return self._recording is not None

    def session_id(self):
        """The DNA session being recorded, or started on, or None."""
        current = self._recording or self._starting
        return current["session_id"] if current else None

    def microphone_line(self):
        """What the microphone is doing in the recording under way."""
        audio = self._recording.get("audio") if self._recording else None
        if not audio:
            return "Microphone: not recorded, no transcript"
        if audio["mic"].problem:
            return "Microphone: silent (check macOS permission)"
        live = audio["live"]
        if live.state == "live":
            return "Microphone: recording and transcribing"
        if live.state == "connecting":
            return "Microphone: recording, connecting to transcription..."
        return "Microphone: recording, no live transcription"

    def progress_lines(self):
        """Menu lines for earlier recordings on their way to DNA."""
        lines = []
        if self._finishing:
            lines.append("Saving recording...")
        if self._upload:
            lines.append(f"Sending recording to DNA... {self._upload['percent']}%")
        return lines

    def unsent(self):
        """Recordings on this computer that are not on their way to DNA."""
        if self._upload or self._upload_queue:
            return []
        busy = {r["id"] for r in self._finishing}
        if self._recording:
            busy.add(self._recording["id"])
        return [
            pending
            for pending in list_pending(self._folder)
            if pending["recording_id"] not in busy
        ]

    # -- Starting ------------------------------------------------------------
    #
    # A recording only starts once the microphone is heard and DNA is
    # transcribing, so that what is said from the first frame is in the
    # transcript. If either cannot be had, the user is asked whether to
    # record the picture alone.

    def start(self, session_id):
        """Start recording the DNA session ``session_id``. Returns at once."""
        session = self._session()
        if not session or self._starting or self._recording:
            return
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self._warn(NO_FFMPEG)
            return
        self._close_abandoned(session)
        mic = Microphone(self._on_samples, self._on_microphone_problem)
        error = mic.start()
        if error:
            if self._ask(f"{error}\n\n{PICTURE_ONLY}"):
                self._begin(session, session_id, ffmpeg)
            return
        live = LiveAudio(
            session.api_base_url, session_id, session.token, self._on_live_change
        )
        self._starting = {
            "mic": mic,
            "live": live,
            "session": session,
            "session_id": session_id,
            "ffmpeg": ffmpeg,
        }
        self._audio_ready_timer.start()
        self._changed()
        self._say("Starting DNA recording...")
        live.start()

    def _close_abandoned(self, session):
        """Tell DNA that recordings RV never got to stop are over.

        A recording cut short (RV crashed or was killed) is still under way
        as far as DNA knows, and DNA records a session once at a time: until
        it is stopped, every new recording of that session is refused.
        """
        for pending in self.unsent():
            if pending.get("stopped") or pending["api_base_url"] != session.api_base_url:
                continue
            try:
                # The last thing written to the file is the best guess at when.
                stopped_at = datetime.fromtimestamp(
                    os.path.getmtime(pending["path"]), tz=utc_now().tzinfo
                )
            except OSError:
                stopped_at = utc_now()
            result = stop_recording(
                session.api_base_url,
                pending["recording_id"],
                stopped_at,
                session.auth_headers(),
            )
            self._debug(result)
            if result.ok or result.status in (404, 409):
                pending["stopped"] = True
                pending["stopped_at"] = iso(stopped_at)
                save_pending(self._folder, pending)

    def _audio_changed_while_starting(self):
        # The microphone and the socket call in from their own handlers.
        # Starting, or calling the start off, closes them and may open a
        # dialog, neither of which is safe in there: do it from the event loop.
        QtCore.QTimer.singleShot(0, self._check_audio_ready)

    def _check_audio_ready(self):
        starting = self._starting
        if not starting:
            return
        mic, live = starting["mic"], starting["live"]
        if mic.problem:
            self._call_off(mic.problem)
        elif live.state == "off" or live.failures:
            self._call_off(live.problem or NO_TRANSCRIPTION)
        elif live.state == "live" and mic.heard:
            self._audio_ready_timer.stop()
            self._starting = None
            started = self._begin(
                starting["session"],
                starting["session_id"],
                starting["ffmpeg"],
                audio=(mic, live),
            )
            if not started:
                mic.stop()
                live.stop()
                self._changed()

    def call_off(self):
        """Stop waiting to start, quietly."""
        self._call_off(None)

    def _call_off(self, reason):
        starting, self._starting = self._starting, None
        self._audio_ready_timer.stop()
        if not starting:
            return
        starting["mic"].stop()
        starting["live"].stop()
        self._changed()
        if not reason:
            return
        print(f"dna_supervisor: no microphone for the recording: {reason}", flush=True)
        if self._ask(f"{reason}\n\n{PICTURE_ONLY}"):
            self._begin(starting["session"], starting["session_id"], starting["ffmpeg"])

    def _begin(self, session, session_id, ffmpeg, audio=None):
        """Start recording now. ``audio`` is the open (microphone, live audio).

        Returns whether it started; if not, the reason has been shown.
        """
        first = self._grab()
        width, height = encoded_size(first.width(), first.height())
        started_at = utc_now()
        recording_id, result = start_recording(
            session.api_base_url,
            session_id,
            started_at,
            session.auth_headers(),
            with_audio=audio is not None,
        )
        self._debug(result)
        if not recording_id:
            if result.status == 409:
                message = (
                    "DNA is already recording this playlist's session, from "
                    "another RV or from the DNA web app. Stop that recording "
                    "first."
                )
            else:
                message = failure_message(result, "start recording")
            self._warn(message)
            return False

        os.makedirs(self._folder, exist_ok=True)
        path = os.path.join(self._folder, f"{recording_id}.mp4")
        writer = FrameWriter(ffmpeg_command(ffmpeg, width, height, path))
        audio_file = None
        try:
            if audio:
                audio_file = open(audio_path_for(path), "wb")
            writer.start()
        except OSError as error:
            if audio_file:
                audio_file.close()
                os.remove(audio_file.name)
            stop_recording(
                session.api_base_url, recording_id, utc_now(), session.auth_headers()
            )
            self._warn(f"Could not start the recording: {error}")
            return False

        self._recording = {
            "id": recording_id,
            "session_id": session_id,
            "api_base_url": session.api_base_url,
            "path": path,
            "writer": writer,
            "size": (width, height),
            "started_at": started_at,
            "first_frame_at": None,
        }
        if audio:
            self._recording["audio"] = {
                "mic": audio[0],
                "live": audio[1],
                "file": audio_file,
                "path": audio_file.name,
                "first_at": None,
                "bytes": 0,
            }
        self._save_pending(self._recording, stopped=False, complete=False)
        self._record_frame()
        self._frame_timer.start()
        self._changed()
        self._say("DNA recording started")
        self._started()
        return True

    # -- The microphone ------------------------------------------------------

    def _on_samples(self, samples):
        if self._starting:
            self._audio_changed_while_starting()
            return
        audio = self._recording.get("audio") if self._recording else None
        if not audio or audio["file"] is None:
            return
        if audio["first_at"] is None:
            # The samples just handed over ended now, so they began this long ago.
            audio["first_at"] = utc_now() - timedelta(seconds=audio_seconds(len(samples)))
        try:
            audio["file"].write(samples)
            audio["bytes"] += len(samples)
        except OSError as error:
            print(f"dna_supervisor: could not save microphone audio: {error}", flush=True)
        audio["live"].feed(samples)

    def _on_microphone_problem(self, problem):
        if self._starting:
            self._audio_changed_while_starting()
            return
        print(f"dna_supervisor: {problem}", flush=True)
        self._say(problem)
        self._changed()

    def _on_live_change(self):
        if self._starting:
            self._audio_changed_while_starting()
            return
        audio = self._recording.get("audio") if self._recording else None
        if not audio:
            return
        live = audio["live"]
        if live.state == "off":
            # Lost part-way through: what is recorded so far is worth keeping.
            print(f"dna_supervisor: live transcription stopped: {live.problem}", flush=True)
            self._say(
                f"Live transcription stopped: {live.problem} The recording continues."
            )
        self._changed()

    def _stop_audio(self, recording):
        """Close the microphone; note what there is to merge into the video."""
        audio = recording.pop("audio", None)
        if not audio:
            return
        audio["mic"].stop()  # hands over the last samples
        audio["live"].stop()
        file, audio["file"] = audio["file"], None
        try:
            file.close()
        except OSError:
            pass
        first_frame = recording["first_frame_at"]
        usable = audio["bytes"] and audio["first_at"] and first_frame
        if not usable or audio["mic"].problem:
            try:
                os.remove(audio["path"])
            except OSError:
                pass
            return
        recording["audio_path"] = audio["path"]
        recording["audio_offset"] = (audio["first_at"] - first_frame).total_seconds()

    # -- The picture ---------------------------------------------------------

    def _record_frame(self):
        recording = self._recording
        if not recording:
            return
        writer = recording["writer"]
        if writer.error:
            # ffmpeg died mid-recording: stop, and keep what was written.
            print(f"dna_supervisor: recording stopped: {writer.error}", flush=True)
            self.stop()
            self._warn(f"Recording stopped early.\n\n{writer.error}")
            return
        if not writer.can_take_frame:
            writer.skip()  # ffmpeg is behind: the file repeats the last frame
            return
        try:
            image = fit_image(self._grab(), *recording["size"])
            image = image.convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
            frame = bytes(image.constBits())
        except Exception as error:
            print(f"dna_supervisor: could not grab a frame: {error}", flush=True)
            return
        if recording["first_frame_at"] is None:
            recording["first_frame_at"] = utc_now()
        writer.offer(frame)

    # -- Stopping ------------------------------------------------------------

    def stop(self, wait=False):
        """Stop the recording under way and queue its file for DNA.

        ``wait`` is for RV closing: give ffmpeg a moment to finish the file,
        which is then sent the next time RV runs.
        """
        self._call_off(None)
        recording = self._recording
        if not recording:
            return
        self._frame_timer.stop()
        stopped_at = utc_now()
        self._stop_audio(recording)
        recording["writer"].stop()
        if wait:
            recording["writer"].wait(CLOSE_WAIT_S)
        session = self._session()
        stopped = False
        if session:
            result = stop_recording(
                recording["api_base_url"],
                recording["id"],
                stopped_at,
                session.auth_headers(),
            )
            self._debug(result)
            stopped = result.ok or result.status == 409
        self._save_pending(recording, stopped, complete=wait, stopped_at=stopped_at)
        recording["stopped"] = stopped
        recording["stopped_at"] = stopped_at
        self._recording = None
        if wait:
            return
        self._finishing.append(recording)
        self._poll_timer.start()
        self._changed()
        self._say("DNA recording stopped. Saving...")

    def _save_pending(self, recording, stopped, complete, stopped_at=None):
        first = recording["first_frame_at"]
        start = (first - recording["started_at"]).total_seconds() if first else 0.0
        save_pending(
            self._folder,
            {
                "recording_id": recording["id"],
                "api_base_url": recording["api_base_url"],
                "path": recording["path"],
                "start": max(start, 0.0),
                "stopped": stopped,
                "stopped_at": iso(stopped_at) if stopped_at else None,
                "complete": complete,
                # Microphone samples still to be merged into the video.
                "audio_path": recording.get("audio_path"),
                "audio_offset": recording.get("audio_offset"),
                "has_audio": False,
            },
        )

    # -- Sending to DNA ------------------------------------------------------

    def _tell(self, message):
        """A dialog, unless RV is recording: a dialog would be in the picture."""
        if self._recording or self._starting:
            print(f"dna_supervisor: {message}", flush=True)
            self._say(message.split("\n\n")[0])
        else:
            self._warn(message)

    def _poll(self):
        for recording in [r for r in self._finishing if r["writer"].finished]:
            self._finishing.remove(recording)
            self._file_finished(recording)
        if self._upload and not self._upload["thread"].is_alive():
            self._upload_finished()
        elif self._upload:
            upload = self._upload
            percent = int(upload["sent"] * 100 / upload["size"]) if upload["size"] else 0
            # Redraw the menu in steps, not on every poll.
            if percent // 10 != upload["percent"] // 10:
                upload["percent"] = percent
                self._changed()
        if not self._upload and self._upload_queue:
            self._start_upload(self._upload_queue.pop(0))
        if not (self._finishing or self._upload or self._upload_queue):
            self._poll_timer.stop()

    def _file_finished(self, recording):
        """ffmpeg has closed a recording's file: queue it for DNA."""
        writer = recording["writer"]
        if writer.frames_skipped:
            print(
                f"dna_supervisor: recording repeated {writer.frames_skipped} of "
                f"{writer.frames_written + writer.frames_skipped} frames",
                flush=True,
            )
        if writer.error and not os.path.isfile(recording["path"]):
            clear_pending(self._folder, recording["id"])
            self._changed()
            self._tell(f"The recording was lost.\n\n{writer.error}")
            return
        self._save_pending(
            recording,
            recording["stopped"],
            complete=True,
            stopped_at=recording["stopped_at"],
        )
        self._upload_queue.append(recording["id"])
        self._changed()

    def _upload_finished(self):
        upload, self._upload = self._upload, None
        result = upload["result"]
        self._debug(result)
        if result is not None and result.ok:
            clear_pending(self._folder, upload["recording_id"])
            message = "Recording sent to DNA. Its clips will be ready there shortly."
            if upload["note"]:
                message = f"{message} {upload['note']}"
            self._say(message)
        else:
            reason = (
                failure_message(result, "send the recording to DNA")
                if result is not None
                else "Could not send the recording to DNA."
            )
            self._tell(
                f"{reason}\n\nThe recording is kept on this computer. Choose "
                f"{SEND_LATER} to try again."
            )
        self._changed()

    def send_unsent(self):
        """Send every recording that is waiting on this computer."""
        self._upload_queue = [p["recording_id"] for p in self.unsent()]
        if self._upload_queue:
            self._poll_timer.start()
            self._poll()

    def _start_upload(self, recording_id):
        """Send a waiting recording to DNA from a thread; RV stays usable."""
        pending = load_pending(self._folder, recording_id)
        session = self._session()
        if not pending:
            self._changed()
            return
        if not session or session.api_base_url != pending["api_base_url"]:
            self._upload_queue = []
            self._changed()
            self._tell(
                "Sign in to the DNA server this recording was made on, then "
                f"choose {SEND_LATER}."
            )
            return
        headers = session.auth_headers()
        upload = {
            "recording_id": recording_id,
            "sent": 0,
            "size": os.path.getsize(pending["path"]),
            "percent": 0,
            "result": None,
            "note": None,
        }
        folder = self._folder

        def merge_audio():
            """Put the microphone into the video; without it, send the video."""
            audio_path = pending.get("audio_path")
            if not audio_path:
                return
            if not os.path.isfile(audio_path):
                error = "the microphone audio is missing"
            else:
                ffmpeg = find_ffmpeg()
                error = (
                    mux_audio(
                        ffmpeg,
                        pending["path"],
                        audio_path,
                        float(pending.get("audio_offset") or 0.0),
                    )
                    if ffmpeg
                    else "ffmpeg was not found"
                )
            if error:
                print(f"dna_supervisor: recording sent without sound: {error}", flush=True)
                upload["note"] = "The microphone could not be added to it."
                return
            # Merged: remember that, so sending again does not merge again.
            pending["audio_path"] = None
            pending["has_audio"] = True
            save_pending(folder, pending)
            upload["size"] = os.path.getsize(pending["path"])

        def run():
            merge_audio()
            if not pending.get("stopped"):
                # The stop never reached DNA (RV closed, or DNA was down).
                try:
                    stopped_at = datetime.fromisoformat(
                        (pending.get("stopped_at") or "").replace("Z", "+00:00")
                    )
                except ValueError:
                    stopped_at = utc_now()
                stop_recording(
                    pending["api_base_url"], pending["recording_id"], stopped_at, headers
                )
            upload["result"] = upload_media(
                pending["api_base_url"],
                pending["recording_id"],
                pending["path"],
                float(pending.get("start") or 0.0),
                headers,
                progress=lambda sent: upload.__setitem__("sent", sent),
                with_audio=bool(pending.get("has_audio")),
            )

        upload["thread"] = threading.Thread(target=run, name="dna-upload", daemon=True)
        self._upload = upload
        upload["thread"].start()
        self._changed()
