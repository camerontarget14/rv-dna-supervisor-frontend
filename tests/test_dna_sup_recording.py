#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_recording import (  # noqa: E402
    AUDIO_FRAME_BYTES,
    AUDIO_RATE,
    AudioFramer,
    FrameWriter,
    audio_path_for,
    audio_peak,
    audio_seconds,
    audio_socket_url,
    clear_pending,
    encoded_size,
    failure_message,
    ffmpeg_command,
    find_ffmpeg,
    fit_rect,
    iso,
    list_pending,
    load_pending,
    media_url,
    mux_audio,
    mux_command,
    save_pending,
    start_recording,
    stop_recording,
    upload_media,
)

API = "http://localhost:8000"
WHEN = datetime(2026, 10, 14, 17, 0, 0, 250000, tzinfo=timezone.utc)


class _FakeResponse:
    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


def _opener(seen, status=200, body=b"{}"):
    def opener(request, timeout=10):
        seen["url"] = request.full_url
        seen["method"] = request.get_method()
        seen["headers"] = dict(request.header_items())
        seen["timeout"] = timeout
        data = request.data
        if hasattr(data, "read"):
            chunks = []
            while True:
                chunk = data.read(4)
                if not chunk:
                    break
                chunks.append(chunk)
            seen["body"] = b"".join(chunks)
        else:
            seen["body"] = json.loads(data.decode("utf-8")) if data else None
        return _FakeResponse(status, body)

    return opener


def _http_error(status, body=b""):
    def opener(request, timeout=10):
        raise urllib.error.HTTPError(
            request.full_url, status, "err", hdrs=None, fp=io.BytesIO(body)
        )

    return opener


class FfmpegTest(unittest.TestCase):
    def test_find_ffmpeg_prefers_the_override(self):
        found = find_ffmpeg(
            {"DNA_FFMPEG": "/studio/ffmpeg"},
            which=lambda name: "/usr/bin/ffmpeg",
            is_executable=lambda path: True,
        )
        self.assertEqual(found, "/studio/ffmpeg")

    def test_a_broken_override_is_not_papered_over(self):
        found = find_ffmpeg(
            {"DNA_FFMPEG": "/nope/ffmpeg"},
            which=lambda name: "/usr/bin/ffmpeg",
            is_executable=lambda path: False,
        )
        self.assertIsNone(found)

    def test_find_ffmpeg_on_the_path(self):
        self.assertEqual(
            find_ffmpeg({}, which=lambda name: "/bin/ffmpeg", is_executable=lambda p: False),
            "/bin/ffmpeg",
        )

    def test_find_ffmpeg_in_the_usual_places(self):
        found = find_ffmpeg(
            {},
            which=lambda name: None,
            is_executable=lambda path: path == "/opt/homebrew/bin/ffmpeg",
        )
        self.assertEqual(found, "/opt/homebrew/bin/ffmpeg")

    def test_no_ffmpeg(self):
        self.assertIsNone(
            find_ffmpeg({}, which=lambda name: None, is_executable=lambda p: False)
        )

    def test_encoded_size_caps_the_width_and_keeps_sides_even(self):
        self.assertEqual(encoded_size(2048, 1276), (1920, 1196))
        self.assertEqual(encoded_size(1025, 639), (1024, 638))
        self.assertEqual(encoded_size(1280, 720), (1280, 720))
        self.assertEqual(encoded_size(1, 1), (2, 2))

    def test_a_frame_of_the_recordings_shape_fills_it(self):
        self.assertEqual(fit_rect(2048, 1276, 1920, 1196), (0, 0, 1920, 1196))
        self.assertEqual(fit_rect(1920, 1196, 1920, 1196), (0, 0, 1920, 1196))

    def test_rounding_to_even_sides_does_not_letterbox(self):
        # encoded_size(2048, 1277) is 1920 x 1196; the true height is 1197.2.
        self.assertEqual(encoded_size(2048, 1277), (1920, 1196))
        self.assertEqual(fit_rect(2048, 1277, 1920, 1196), (0, 0, 1920, 1196))
        self.assertEqual(fit_rect(1025, 639, 1024, 638), (0, 0, 1024, 638))

    def test_a_resized_window_is_centred_with_its_shape_kept(self):
        self.assertEqual(fit_rect(1000, 1196, 1920, 1196), (460, 0, 1000, 1196))
        self.assertEqual(fit_rect(3840, 1196, 1920, 1196), (0, 299, 1920, 598))

    def test_an_empty_frame_does_not_divide_by_zero(self):
        self.assertEqual(fit_rect(0, 0, 1920, 1196), (0, 0, 1920, 1196))

    def test_command_stamps_frames_on_arrival_at_a_constant_rate(self):
        command = ffmpeg_command("/bin/ffmpeg", 1920, 1196, "/tmp/out.mp4")
        self.assertEqual(command[0], "/bin/ffmpeg")
        self.assertEqual(command[-1], "/tmp/out.mp4")
        self.assertLess(
            command.index("-use_wallclock_as_timestamps"), command.index("-i")
        )
        self.assertEqual(command[command.index("-s") + 1], "1920x1196")
        self.assertEqual(command[command.index("-fps_mode") + 1], "cfr")
        self.assertEqual(command[command.index("-r") + 1], "24")


class _FakeProcess:
    def __init__(self, code=0, stderr=b"", fail_after=None):
        self.stdin = self
        self.stderr = io.BytesIO(stderr)
        self.frames = []
        self.closed = False
        self._code = code
        self._fail_after = fail_after

    def write(self, data):
        if self._fail_after is not None and len(self.frames) >= self._fail_after:
            raise BrokenPipeError("gone")
        self.frames.append(data)

    def close(self):
        self.closed = True

    def wait(self, timeout=None):
        return self._code

    def kill(self):
        pass


def _writer(process):
    writer = FrameWriter(["ffmpeg"], popen=lambda *args, **kwargs: process)
    writer.start()
    return writer


class FrameWriterTest(unittest.TestCase):
    def test_writes_frames_in_order_and_finishes(self):
        process = _FakeProcess()
        writer = _writer(process)
        for frame in (b"a", b"b", b"c"):
            self.assertTrue(writer.offer(frame))
        self.assertFalse(writer.finished)
        writer.stop()
        self.assertTrue(writer.wait(5))
        self.assertTrue(writer.finished)
        self.assertEqual(process.frames, [b"a", b"b", b"c"])
        self.assertTrue(process.closed)
        self.assertEqual(writer.frames_written, 3)
        self.assertIsNone(writer.error)

    def test_frames_after_stop_are_refused(self):
        writer = _writer(_FakeProcess())
        writer.stop()
        self.assertFalse(writer.can_take_frame)
        self.assertFalse(writer.offer(b"late"))
        writer.wait(5)

    def test_a_full_queue_skips_the_frame_without_blocking(self):
        writer = FrameWriter(["ffmpeg"], popen=lambda *a, **k: _FakeProcess())
        # Not started: nothing drains the queue.
        while writer.can_take_frame:
            writer.offer(b"x")
        started = time.monotonic()
        self.assertFalse(writer.offer(b"one too many"))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(writer.frames_skipped, 1)

    def test_ffmpeg_dying_is_reported(self):
        writer = _writer(_FakeProcess(code=1, stderr=b"disk full", fail_after=1))
        writer.offer(b"a")
        writer.offer(b"b")
        writer.stop()
        writer.wait(5)
        self.assertIn("disk full", writer.error)
        self.assertFalse(writer.offer(b"c"))

    def test_a_failed_exit_is_reported(self):
        writer = _writer(_FakeProcess(code=1, stderr=b"unknown encoder"))
        writer.stop()
        writer.wait(5)
        self.assertIn("unknown encoder", writer.error)


@unittest.skipUnless(find_ffmpeg() and shutil.which("ffprobe"), "ffmpeg is not installed")
class RealFfmpegTest(unittest.TestCase):
    def test_uneven_frames_make_a_file_as_long_as_the_clock(self):
        width, height = 320, 180
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "out.mp4")
            writer = FrameWriter(ffmpeg_command(find_ffmpeg(), width, height, path))
            writer.start()
            frame = bytes(width * height * 4)
            started = time.monotonic()
            while time.monotonic() - started < 2.0:
                writer.offer(frame)
                time.sleep(1 / 10)  # far fewer frames than the 24 a second asked for
            writer.stop()
            self.assertTrue(writer.wait(30))
            self.assertIsNone(writer.error)
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries",
                    "format=duration:stream=codec_name,width,height,avg_frame_rate",
                    "-of", "json", path,
                ],  # fmt: skip
                check=True,
                capture_output=True,
                text=True,
            )
            info = json.loads(probe.stdout)
            self.assertAlmostEqual(float(info["format"]["duration"]), 2.0, delta=0.3)
            stream = info["streams"][0]
            self.assertEqual(
                (stream["codec_name"], stream["width"], stream["height"]),
                ("h264", width, height),
            )
            self.assertEqual(stream["avg_frame_rate"], "24/1")


def _tone(seconds, level=0.5):
    count = int(AUDIO_RATE * seconds)
    return struct.pack(f"<{count}f", *([level, -level] * (count // 2)))


def _probe(path):
    done = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,start_time,duration",
            "-of", "json", path,
        ],  # fmt: skip
        check=True,
        capture_output=True,
        text=True,
    )
    info = json.loads(done.stdout)
    streams = {stream["codec_type"]: stream for stream in info["streams"]}
    return float(info["format"]["duration"]), streams


def _loudness(path, start, seconds):
    """Peak of the file's sound over ``seconds`` from ``start``."""
    done = subprocess.run(
        [
            find_ffmpeg(), "-v", "error", "-ss", str(start), "-t", str(seconds),
            "-i", path, "-vn", "-f", "f32le", "-ar", str(AUDIO_RATE), "-ac", "1", "-",
        ],  # fmt: skip
        check=True,
        capture_output=True,
    )
    return audio_peak(done.stdout)


class AudioTest(unittest.TestCase):
    def test_seconds_and_peak(self):
        self.assertEqual(audio_seconds(AUDIO_RATE * 4), 1.0)
        self.assertEqual(audio_peak(b""), 0.0)
        self.assertEqual(audio_peak(bytes(400)), 0.0)
        self.assertAlmostEqual(audio_peak(struct.pack("<3f", 0.1, -0.75, 0.2)), 0.75)
        # A torn last sample is ignored, not an error.
        self.assertAlmostEqual(audio_peak(struct.pack("<f", 0.5) + b"\x00\x00"), 0.5)

    def test_framer_makes_whole_frames_and_keeps_the_rest(self):
        framer = AudioFramer(frame_bytes=8)
        self.assertEqual(framer.feed(b"abc"), [])
        self.assertEqual(framer.feed(b"defghij"), [b"abcdefgh"])
        self.assertEqual(framer.feed(b"klmnop" + b"12345678" + b"9"), [b"ijklmnop", b"12345678"])
        self.assertEqual(framer.feed(b"0000000"), [b"90000000"])

    def test_frames_are_100_ms_of_whole_samples(self):
        self.assertEqual(audio_seconds(AUDIO_FRAME_BYTES), 0.1)
        frames = AudioFramer().feed(_tone(0.25))
        self.assertEqual([len(frame) for frame in frames], [AUDIO_FRAME_BYTES] * 2)

    def test_socket_url(self):
        self.assertEqual(
            audio_socket_url("http://localhost:8000/", "s1", "a b"),
            "ws://localhost:8000/ws/sessions/s1/audio?token=a+b",
        )
        self.assertTrue(
            audio_socket_url("https://dna.example.com", "s1", "t").startswith(
                "wss://dna.example.com/ws/sessions/s1/audio?"
            )
        )



@unittest.skipUnless(find_ffmpeg() and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class RealMuxTest(unittest.TestCase):
    def _video(self, folder, seconds=2):
        path = os.path.join(folder, "rec.mp4")
        subprocess.run(
            [
                find_ffmpeg(), "-v", "error", "-f", "lavfi",
                "-i", f"color=c=gray:s=320x180:r=24:d={seconds}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", path,
            ],  # fmt: skip
            check=True,
        )
        return path

    def _audio(self, folder, seconds):
        path = os.path.join(folder, "rec.f32")
        with open(path, "wb") as f:
            f.write(_tone(seconds))
        return path

    def test_late_audio_starts_late_and_the_video_keeps_its_length(self):
        with tempfile.TemporaryDirectory() as folder:
            video, audio = self._video(folder), self._audio(folder, 1.5)
            self.assertIsNone(mux_audio(find_ffmpeg(), video, audio, 0.5))
            self.assertEqual(os.listdir(folder), ["rec.mp4"])
            duration, streams = _probe(video)
            self.assertAlmostEqual(duration, 2.0, delta=0.1)
            self.assertAlmostEqual(float(streams["video"]["start_time"]), 0.0, delta=0.01)
            self.assertEqual(streams["audio"]["codec_name"], "aac")
            # Silent until the microphone started, then heard, then silent
            # again once its samples run out.
            self.assertLess(_loudness(video, 0.0, 0.4), 0.01)
            self.assertGreater(_loudness(video, 0.7, 0.4), 0.1)

    def test_early_or_long_audio_does_not_stretch_the_video(self):
        with tempfile.TemporaryDirectory() as folder:
            video, audio = self._video(folder), self._audio(folder, 4.0)
            self.assertIsNone(mux_audio(find_ffmpeg(), video, audio, -0.5))
            duration, streams = _probe(video)
            self.assertAlmostEqual(duration, 2.0, delta=0.15)
            self.assertAlmostEqual(float(streams["video"]["start_time"]), 0.0, delta=0.01)
            self.assertGreater(_loudness(video, 0.0, 0.3), 0.1)


class ApiTest(unittest.TestCase):
    def test_iso_is_utc_with_milliseconds(self):
        self.assertEqual(iso(WHEN), "2026-10-14T17:00:00.250Z")
        pacific = WHEN.astimezone(timezone(timedelta(hours=-7)))
        self.assertEqual(iso(pacific), "2026-10-14T17:00:00.250Z")

    def test_start_recording(self):
        seen = {}
        recording_id, result = start_recording(
            API,
            "s1",
            WHEN,
            {"Authorization": "Bearer t"},
            opener=_opener(seen, body=b'{"_id": "rec1", "state": "recording"}'),
        )
        self.assertEqual(recording_id, "rec1")
        self.assertTrue(result.ok)
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["url"], f"{API}/sessions/s1/recordings")
        self.assertEqual(
            seen["body"],
            {
                "source": "rv",
                "client_started_at": "2026-10-14T17:00:00.250Z",
                "tracks": [{"id": "screen", "kind": "video", "role": "screen"}],
            },
        )
        self.assertEqual(seen["headers"]["Authorization"], "Bearer t")

    def test_start_recording_with_sound_from_dna(self):
        seen = {}
        start_recording(
            API,
            "s1",
            WHEN,
            {},
            opener=_opener(seen, body=b'{"_id": "rec1"}'),
            live_audio=True,
        )
        self.assertIs(seen["body"]["live_audio"], True)
        self.assertEqual([t["id"] for t in seen["body"]["tracks"]], ["screen"])

    def test_start_recording_without_an_id_is_a_failure(self):
        recording_id, result = start_recording(API, "s1", WHEN, {}, opener=_opener({}))
        self.assertIsNone(recording_id)
        self.assertFalse(result.ok)

    def test_start_recording_refused(self):
        recording_id, result = start_recording(
            API, "s1", WHEN, {}, opener=_http_error(409, b'{"detail": "busy"}')
        )
        self.assertIsNone(recording_id)
        self.assertEqual(result.status, 409)

    def test_stop_recording(self):
        seen = {}
        result = stop_recording(API, "rec1", WHEN, {}, opener=_opener(seen))
        self.assertTrue(result.ok)
        self.assertEqual(seen["url"], f"{API}/recordings/rec1/stop")
        self.assertEqual(seen["body"], {"occurred_at": "2026-10-14T17:00:00.250Z"})

    def test_media_url(self):
        self.assertEqual(
            media_url(API + "/", "rec1", 0.25, "rec1.mp4"),
            f"{API}/recordings/rec1/media/0?start=0.250&filename=rec1.mp4&track_id=screen",
        )
        self.assertTrue(
            media_url(API, "rec1", 0.0, "a.mp4", with_audio=True).endswith(
                "&track_id=screen&track_id=mic"
            )
        )
        self.assertIn("start=0.000", media_url(API, "rec1", -1.0, "a.mp4"))

    def test_upload_streams_the_file_and_reports_progress(self):
        seen, sent = {}, []
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "rec1.mp4")
            with open(path, "wb") as f:
                f.write(b"0123456789")
            result = upload_media(
                API,
                "rec1",
                path,
                0.5,
                {"Authorization": "Bearer t"},
                progress=sent.append,
                opener=_opener(seen),
            )
        self.assertTrue(result.ok)
        self.assertEqual(seen["method"], "PUT")
        self.assertEqual(
            seen["url"], f"{API}/recordings/rec1/media/0?start=0.500&filename=rec1.mp4&track_id=screen"
        )
        self.assertEqual(seen["body"], b"0123456789")
        self.assertEqual(seen["headers"]["Content-length"], "10")
        self.assertEqual(seen["headers"]["Content-type"], "video/mp4")
        self.assertEqual(seen["headers"]["Authorization"], "Bearer t")
        self.assertGreater(seen["timeout"], 60)
        self.assertEqual(sent[-1], 10)

    def test_upload_of_a_missing_file_does_not_raise(self):
        result = upload_media(API, "rec1", "/nope/rec1.mp4", 0.0, {}, opener=_opener({}))
        self.assertFalse(result.ok)
        self.assertIsNone(result.status)

    def test_upload_rejected(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
            f.write(b"x")
            f.flush()
            result = upload_media(
                API, "rec1", f.name, 0.0, {}, opener=_http_error(422, b'{"detail": "empty"}')
            )
        self.assertEqual(result.status, 422)

    def test_failure_messages(self):
        _, unreachable = start_recording(
            API, "s1", WHEN, {}, opener=lambda r, timeout=10: (_ for _ in ()).throw(OSError("x"))
        )
        self.assertIn("DNA unreachable", failure_message(unreachable, "start recording"))
        _, off = start_recording(API, "s1", WHEN, {}, opener=_http_error(404))
        self.assertIn("not available", failure_message(off, "start recording"))
        _, expired = start_recording(API, "s1", WHEN, {}, opener=_http_error(401))
        self.assertIn("Sign In", failure_message(expired, "start recording"))
        _, refused = start_recording(
            API, "s1", WHEN, {}, opener=_http_error(422, b'{"detail": "No tracks"}')
        )
        self.assertEqual(
            failure_message(refused, "start recording"),
            "Could not start recording: No tracks",
        )
        _, odd = start_recording(API, "s1", WHEN, {}, opener=_http_error(500, b"boom"))
        self.assertIn("500", failure_message(odd, "start recording"))



class PendingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = os.path.join(self._tmp.name, "recordings")
        self.path = os.path.join(self._tmp.name, "rec1.mp4")
        with open(self.path, "wb") as f:
            f.write(b"video")

    def _pending(self, **overrides):
        pending = {"recording_id": "rec1", "api_base_url": API, "path": self.path, "start": 0.2}
        pending.update(overrides)
        return pending

    def test_round_trip(self):
        self.assertIsNone(load_pending(self.folder))
        save_pending(self.folder, self._pending(stopped=True))
        self.assertEqual(load_pending(self.folder), self._pending(stopped=True))

    def test_nothing_pending_once_the_file_is_gone(self):
        save_pending(self.folder, self._pending())
        os.remove(self.path)
        self.assertIsNone(load_pending(self.folder))

    def test_malformed_is_ignored(self):
        save_pending(self.folder, {"recording_id": "rec1"})
        self.assertIsNone(load_pending(self.folder))
        with open(os.path.join(self.folder, "pending.json"), "w") as f:
            f.write("not json")
        self.assertIsNone(load_pending(self.folder))

    def test_clear_removes_the_file_too(self):
        save_pending(self.folder, self._pending())
        clear_pending(self.folder)
        self.assertIsNone(load_pending(self.folder))
        self.assertFalse(os.path.exists(self.path))

    def test_several_recordings_can_wait_and_are_cleared_one_at_a_time(self):
        second = os.path.join(self._tmp.name, "rec2.mp4")
        with open(second, "wb") as f:
            f.write(b"video")
        save_pending(
            self.folder,
            self._pending(recording_id="rec2", path=second, stopped_at="2026-10-14T18:00:00Z"),
        )
        save_pending(self.folder, self._pending(stopped_at="2026-10-14T17:00:00Z"))
        # Still being recorded: no stop time yet, so it sorts last.
        third = os.path.join(self._tmp.name, "rec3.mp4")
        open(third, "wb").close()
        save_pending(self.folder, self._pending(recording_id="rec3", path=third))

        waiting = [p["recording_id"] for p in list_pending(self.folder)]
        self.assertEqual(waiting, ["rec1", "rec2", "rec3"])
        self.assertEqual(load_pending(self.folder, "rec2")["path"], second)
        self.assertIsNone(load_pending(self.folder, "nope"))

        clear_pending(self.folder, "rec1")
        self.assertFalse(os.path.exists(self.path))
        self.assertTrue(os.path.exists(second))
        self.assertEqual(
            [p["recording_id"] for p in list_pending(self.folder)], ["rec2", "rec3"]
        )
        clear_pending(self.folder)
        self.assertEqual(list_pending(self.folder), [])
        self.assertFalse(os.path.exists(second))

    def test_a_recording_left_by_an_older_version_is_still_found(self):
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "pending.json"), "w") as f:
            json.dump(self._pending(), f)
        self.assertEqual(load_pending(self.folder)["recording_id"], "rec1")
        clear_pending(self.folder, "rec1")
        self.assertEqual(os.listdir(self.folder), [])

    def test_clear_removes_unmerged_audio_too(self):
        audio = os.path.join(self._tmp.name, "rec1.f32")
        with open(audio, "wb") as f:
            f.write(b"samples")
        save_pending(self.folder, self._pending(audio_path=audio))
        clear_pending(self.folder)
        self.assertFalse(os.path.exists(audio))
        self.assertFalse(os.path.exists(self.path))

    def test_clear_can_keep_the_file(self):
        save_pending(self.folder, self._pending())
        clear_pending(self.folder, delete_file=False)
        self.assertTrue(os.path.exists(self.path))
        self.assertFalse(os.path.exists(os.path.join(self.folder, "pending.json")))


if __name__ == "__main__":
    unittest.main()
