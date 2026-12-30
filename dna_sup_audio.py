#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""The microphone while RV records a review for DNA.

``Microphone`` reads the default input in the format DNA takes and hands the
samples on. ``LiveAudio`` streams them to DNA's audio socket, which
transcribes them against whatever is in review. Both live on RV's main
thread and neither ever raises into it: a microphone or a transcription
server that is not there is reported through ``problem`` and the recording
carries on without it.
"""

import json

from PySide6 import QtCore, QtMultimedia, QtWebSockets

from dna_sup_recording import AUDIO_RATE, AudioFramer, audio_peak, audio_socket_url

# With no sound at all for this long the microphone is taken to be blocked:
# macOS hands an app it has not allowed pure silence, not an error.
SILENCE_CHECK_S = 3.0

RECONNECT_MS = 5000
MAX_RECONNECTS = 6
# Close codes after which trying again cannot help (switched off, signed out).
FINAL_CLOSE_CODES = (1003, 1008)

BLOCKED = (
    "The microphone is silent. Allow RV in System Settings > Privacy & "
    "Security > Microphone, or check the input device."
)


def microphone_format():
    fmt = QtMultimedia.QAudioFormat()
    fmt.setSampleRate(AUDIO_RATE)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QtMultimedia.QAudioFormat.SampleFormat.Float)
    return fmt


class Microphone(QtCore.QObject):
    """The default microphone as 16 kHz mono float32 samples.

    ``on_samples(bytes)`` is called as audio arrives. ``heard`` turns True
    with the first sound. ``problem`` is set, and ``on_problem(text)`` called
    once, if the microphone turns out silent.
    """

    def __init__(self, on_samples, on_problem=None, parent=None):
        super().__init__(parent)
        self._on_samples = on_samples
        self._on_problem = on_problem
        self._source = None
        self._io = None
        self.heard = False
        self._checked_bytes = 0
        self.device_name = ""
        self.problem = None

    def start(self):
        """Open the microphone. Returns an error to show, or None."""
        try:
            device = QtMultimedia.QMediaDevices.defaultAudioInput()
            if device.isNull():
                return "No microphone was found."
            fmt = microphone_format()
            if not device.isFormatSupported(fmt):
                return f"{device.description()} cannot record 16 kHz mono audio."
            self.device_name = device.description()
            self._source = QtMultimedia.QAudioSource(device, fmt, self)
            self._io = self._source.start()
            if self._io is None or self._source.error() != QtMultimedia.QAudio.Error.NoError:
                error = self._source.error()
                self.stop()
                return f"Could not open {self.device_name} ({error})."
            self._io.readyRead.connect(self._read)
        except Exception as error:
            self.stop()
            return f"Could not open the microphone: {error}"
        return None

    def _read(self):
        if self._io is None:
            return
        samples = bytes(self._io.readAll().data())
        if not samples:
            return
        if not self.heard and self.problem is None:
            self._check_for_silence(samples)
        self._on_samples(samples)

    def _check_for_silence(self, samples):
        if audio_peak(samples) > 0.0:
            self.heard = True
            return
        self._checked_bytes += len(samples)
        if self._checked_bytes >= SILENCE_CHECK_S * AUDIO_RATE * 4:
            self.problem = BLOCKED
            if self._on_problem:
                self._on_problem(BLOCKED)

    def stop(self):
        """Close the microphone, handing on anything it still holds."""
        source, self._source = self._source, None
        if source is None:
            return
        try:
            source.suspend()
            self._read()
        except Exception:
            pass
        self._io = None
        try:
            source.stop()
        except Exception:
            pass
        source.deleteLater()


class LiveAudio(QtCore.QObject):
    """Streams microphone audio to DNA for live transcription.

    ``state`` is ``connecting``, ``live``, ``off`` (given up; ``problem``
    says why) or ``stopped``. ``failures`` counts connections lost or
    refused. ``on_change()`` is called when either changes.
    Audio fed before DNA is ready, or while reconnecting, is not sent: the
    transcript has a gap there, and the recording itself is unaffected.
    """

    def __init__(self, api_base_url, session_id, token, on_change=None, parent=None):
        super().__init__(parent)
        self._url = audio_socket_url(api_base_url, session_id, token)
        self._on_change = on_change
        self._framer = AudioFramer()
        self._socket = None
        self._dna_recording_id = None
        self._reconnects = 0
        self.failures = 0
        self._retry = QtCore.QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(RECONNECT_MS)
        self._retry.timeout.connect(self._connect)
        self.state = "connecting"
        self.problem = None

    def start(self):
        self._connect()

    def feed(self, samples):
        frames = self._framer.feed(samples)
        if self.state != "live" or self._socket is None:
            return
        for frame in frames:
            self._socket.sendBinaryMessage(QtCore.QByteArray(frame))

    def stop(self):
        """Tell DNA the audio is over and close."""
        if self.state == "stopped":
            return
        self._retry.stop()
        socket, self._socket = self._socket, None
        was_live = self.state == "live"
        self.state = "stopped"
        if socket is None:
            return
        try:
            socket.disconnected.disconnect(self._on_disconnected)
        except (RuntimeError, TypeError):
            pass
        if was_live:
            socket.sendTextMessage(json.dumps({"type": "stop"}))
            socket.flush()
        socket.close()
        socket.deleteLater()

    # -- Internals -----------------------------------------------------------

    def _set(self, state, problem=None):
        if (state, problem) == (self.state, self.problem):
            return
        self.state, self.problem = state, problem
        if self._on_change:
            self._on_change()

    def _connect(self):
        if self.state in ("stopped", "off"):
            return
        self._drop_socket()
        socket = QtWebSockets.QWebSocket(
            "", QtWebSockets.QWebSocketProtocol.Version.VersionLatest, self
        )
        socket.connected.connect(self._on_connected)
        socket.textMessageReceived.connect(self._on_text)
        socket.disconnected.connect(self._on_disconnected)
        self._socket = socket
        socket.open(QtCore.QUrl(self._url))

    def _drop_socket(self):
        socket, self._socket = self._socket, None
        if socket is None:
            return
        try:
            socket.disconnected.disconnect(self._on_disconnected)
        except (RuntimeError, TypeError):
            pass
        socket.abort()
        socket.deleteLater()

    def _on_connected(self):
        start = {"type": "start", "sample_rate": AUDIO_RATE}
        if self._dna_recording_id:
            start["resume"] = self._dna_recording_id
        self._socket.sendTextMessage(json.dumps(start))

    def _on_text(self, text):
        try:
            message = json.loads(text)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind == "ready":
            self._dna_recording_id = message.get("recording_id") or self._dna_recording_id
            self._reconnects = 0
            self._set("live")
        elif kind == "stopped":
            # Someone started transcribing this session from elsewhere.
            self._give_up_later("Transcription was taken over by another DNA client.")
        elif kind == "error":
            self._give_up_later(str(message.get("error") or "DNA refused the audio."))

    def _give_up_later(self, problem):
        # Not from inside the socket's own message handler: giving up closes
        # the socket, and Qt carries on reading from it when the handler
        # returns, which crashes RV.
        QtCore.QTimer.singleShot(0, lambda: self._give_up(problem))

    def _give_up(self, problem):
        if self.state in ("stopped", "off"):
            return
        self.failures += 1
        self._retry.stop()
        self._drop_socket()
        self._set("off", problem)

    def _on_disconnected(self):
        if self.state in ("stopped", "off"):
            return
        socket = self._socket
        code = socket.closeCode() if socket is not None else 0
        code = int(getattr(code, "value", code))  # an enum in PySide6
        reason = socket.closeReason() if socket is not None else ""
        if code in FINAL_CLOSE_CODES:
            self._give_up(f"Live transcription is not available: {reason or code}.")
            return
        if self._reconnects >= MAX_RECONNECTS:
            self._give_up("DNA's transcription could not be reached.")
            return
        self._reconnects += 1
        self.failures += 1
        self._retry.start()
        self.state = "connecting"
        if self._on_change:
            self._on_change()
