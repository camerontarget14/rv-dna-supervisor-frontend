#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""RV mode for the DNA Supervisor package: the DNA menu, sign-in, the playlist
RV has open, telling DNA which version is on screen, and recording."""

import os
import re
import time

from PySide6 import QtCore, QtGui, QtWidgets
from rv import commands, extra_commands, qtutils, rvtypes

from dna_sup_annotations import Annotations, is_paint_change
from dna_sup_api import (
    ApiError,
    clip_thumbnail,
    delete_attachment,
    ensure_session,
    list_projects,
    playlist_clips,
    playlist_drafts,
    playlist_versions,
    save_draft,
    set_in_review,
    unpublished_clips,
    upload_attachment,
    version_segments,
    write_note,
)
from dna_sup_auth import DnaSession, SessionStore, normalize_email, normalize_url
from dna_sup_background import Background
from dna_sup_clips import Clips, clip_key
from dna_sup_notes import (
    ATTACHING,
    FAILED,
    PUBLISHED,
    PUBLISHING,
    SAVED,
    SAVING,
    WRITING,
    Notes,
)
from dna_sup_panel import DnaPanel, EventFeed, PublishDialog
from dna_sup_publish import note_published, publish_rows, publish_version, summarize
from dna_sup_recorder import Recorder
from dna_sup_recording import iso, utc_now
from dna_sup_sg import (
    SG_CONTEXT_EVENT,
    parse_sg_context,
    parse_tracking_info,
    shotgrid_user_email,
)
from dna_sup_transcript import Transcript
from dna_sup_version_id import extract_version_id, load_version_id_paths

# Its own settings group, so it shares nothing with the rv-dna package.
SETTINGS_GROUP = "DNASupervisor"
DEBUG_SETTING = "debug"

# How long a playlist's version list is reused before asking DNA again.
PLAYLIST_VERSIONS_TTL_S = 30.0

# Events RV sends while media is loading or the view changes. The new source
# is often not in the timeline yet when they fire, so each one schedules a
# short deferred look instead of looking inline.
LOAD_EVENTS = (
    "source-group-complete",
    "after-progressive-loading",
    "source-media-set",
    "after-graph-view-change",
    "graph-node-inputs-changed",
    "range-changed",
)
# After one of those, RV is looked at this often, this many times: the first
# look can still find the version that was on screen before.
LOAD_SYNC_DELAY_MS = 150
LOAD_SYNC_ATTEMPTS = 14
# And always this often, for a change of version that none of the events
# announce (the playhead does not move when one version replaces another at
# the same frame). It costs one question to RV and nothing else unless the
# source changed.
WATCH_MS = 500

# What RV's annotation tools send when a drawing is finished or taken back.
# A pen stroke in progress is seen as its paint properties change instead.
PAINT_EVENTS = (
    "annotate-stroke-released",
    "annotate-shape-released",
    "annotate-text-committed",
    "undo-paint",
    "redo-paint",
    "clear-paint",
    "clear-all-paint",
)
# How long a drawing must be left alone before its frame is pictured.
PAINT_SETTLE_MS = 400
# RV's annotation tool: the mode to switch on (the first of these that RV
# has), and the title of the dock its tools are in.
ANNOTATE_MODES = ("annotate_mode", "annotate_beta_mode")
ANNOTATE_DOCK_TITLE = "Draw"
# A paint node's counters, which go with its strokes.
PAINT_COUNTERS = ("paint.nextId", "paint.nextAnnotationId")
# Set by production tracking's review package when a source is drawn on.
REVIEW_PACKAGE_UNSAVED_FLAG = "screeningRoom.newAnnotation"
RESTORE_TRIES = 20
# A version left without a note is looked at this often, and its note written
# once two looks running find the same lines; given up on after this long.
AUTO_NOTE_CHECK_MS = 2500
AUTO_NOTE_WAIT_S = 120.0
RESTORE_RETRY_MS = 250


def _read_setting(name, default):
    return commands.readSettings(SETTINGS_GROUP, name, default)


def _write_setting(name, value):
    commands.writeSettings(SETTINGS_GROUP, name, value)


def _string_property(path):
    try:
        return commands.getStringProperty(path) or []
    except Exception:
        return []


def gather_source_fields(source):
    """The property and metadata bags the version-id search paths look in."""
    properties = {}
    metadata = {}

    # A version opened from production tracking carries its id and code.
    tracking = parse_tracking_info(
        _string_property(f"{source}.tracking.info"),
        "".join(_string_property(f"{source}.tracking.infoStatus")[:1]),
    )
    for key, value in tracking.items():
        properties[f"tracking.{key}"] = value

    movie = "".join(_string_property(f"{source}.media.movie")[:1])
    if movie:
        properties["File"] = movie

    try:
        info = commands.sourceMediaInfo(source)
    except Exception:
        info = None
    if isinstance(info, dict):
        if isinstance(info.get("file"), str) and info["file"]:
            properties.setdefault("File", info["file"])
        for key, value in info.items():
            if isinstance(key, str) and key.lower() in ("version_id", "sg_version_id"):
                metadata[key] = value

    for name in ("version_id", "sg_version_id"):
        value = "".join(_string_property(f"{source}.attributes.{name}")[:1])
        if value:
            properties.setdefault(name, value)
            metadata.setdefault(name, value)

    return properties, metadata


class DnaSupervisorMode(rvtypes.MinorMode):
    def __init__(self):
        rvtypes.MinorMode.__init__(self)
        self._store = SessionStore(_read_setting, _write_setting)
        self._session = self._store.load_session()
        # The playlist open in RV's production tracking integration (an
        # SgContext), or None. DNA reviews into this one; it is never chosen here.
        self._playlist = None
        self._project_names = None  # show id -> name, from DNA; None: not asked yet
        self._version_id_paths = load_version_id_paths()
        self._debug = _read_setting(DEBUG_SETTING, "false") == "true"
        # In review: the version DNA was last told is on screen.
        self._last_source = None
        self._in_review = None  # (version id, name)
        self._last_notice = None
        self._session_ids = {}  # playlist id -> its DNA session id
        self._versions = {}  # playlist id -> (fetched at, {version id: name})
        self._load_sync_attempts = 0
        self._load_sync_timer = QtCore.QTimer()
        self._load_sync_timer.setSingleShot(True)
        self._load_sync_timer.setInterval(LOAD_SYNC_DELAY_MS)
        self._load_sync_timer.timeout.connect(self._run_load_sync)
        self._watch_timer = QtCore.QTimer()
        self._watch_timer.setInterval(WATCH_MS)
        self._watch_timer.timeout.connect(self._sync_current_source)
        self._watch_timer.timeout.connect(self._show_annotating)
        self._watch_timer.start()
        # The panel: made when first shown. The transcript is kept, and the
        # feed listened to, whether or not it is showing.
        self._panel = None
        self._transcript = Transcript()
        self._feed = EventFeed(self._on_dna_event)
        self._notes = Notes()
        # Annotated frames: a picture of the viewer once a drawing settles.
        self._annotations = Annotations()
        self._in_review_source = None  # the RV source of the version in review
        self._paint_frame = None  # the frame being drawn on
        self._picturing = False
        self._heard_changes = False
        self._paint_nodes = {}  # node name -> whether it holds drawings
        # Pictures taken off a note with the x: (version id, frame) -> the
        # drawing as it was then. Not pictured again until it changes.
        self._dismissed = {}
        self._pictured = {}  # (version id, frame) -> the drawing last pictured
        self._drawings = {}  # version id -> its paint properties, to put back
        self._annotation_tools_placed = False  # this run of RV
        self._paint_timer = QtCore.QTimer()
        self._paint_timer.setSingleShot(True)
        self._paint_timer.setInterval(PAINT_SETTLE_MS)
        self._paint_timer.timeout.connect(self._picture_annotation)
        self._work = Background()
        # Recordings are listed on a thread of their own: writing notes can
        # hold the other for minutes.
        self._clip_work = Background()
        self._clips = Clips()
        self._clips_loading = False
        self._was_sending = False  # a recording was being made or sent
        self._grab_problem_said = False
        # Versions moved on from without a note: version id -> what is waited for.
        self._awaiting_notes = {}
        self._auto_note_timer = QtCore.QTimer()
        self._auto_note_timer.setInterval(AUTO_NOTE_CHECK_MS)
        self._auto_note_timer.timeout.connect(self._write_awaited_notes)
        # Goes up when the notes are started afresh (another playlist, another
        # sign-in), so an answer from before is not filed under the new one.
        self._notes_epoch = 0
        self._publishing = 0  # versions still being published
        self._publish_results = []  # (version name, result) of the run under way
        self._recorder = Recorder(
            session=lambda: self._session,
            grab=self._grab_viewer,
            changed=self._rebuild_menu,
            started=self._recording_started,
            say=lambda message: extra_commands.displayFeedback(message, 6.0),
            warn=lambda message: self._warn("DNA recording", message),
            ask=self._ask,
            debug=self._debug_result,
        )
        self.init(
            "dna_supervisor",
            [
                (SG_CONTEXT_EVENT, self.on_sg_context_changed, "DNA"),
                ("frame-changed", self.on_frame_changed, "DNA"),
                *[(name, self.on_media_loaded, "DNA") for name in LOAD_EVENTS],
                ("before-session-deletion", self.on_session_closing, "DNA"),
                ("graph-state-change", self.on_graph_state_change, "DNA"),
                *[(name, self.on_paint_changed, "DNA") for name in PAINT_EVENTS],
            ],
            None,
            self._build_menu(),
        )
        self._sync_feed()

    def session(self):
        """The signed-in DnaSession (email, backend URL), or None."""
        return self._session

    def playlist(self):
        """The playlist open in RV (an SgContext), or None."""
        return self._playlist

    def on_sg_context_changed(self, event):
        """Follow the playlist the production tracking integration has open."""
        event.reject()  # other packages listen to this too
        context = parse_sg_context(event.contents())
        if context is None or not context.is_playlist:
            return  # browsing something else: keep the last playlist
        if context == self._playlist:
            return
        if self._recorder.recording or self._recorder.starting:
            # A recording belongs to one playlist's DNA session.
            self._recorder.stop()
            extra_commands.displayFeedback(
                "DNA recording stopped: another playlist was opened. Choose "
                "DNA > Start Recording to record this one.",
                8.0,
            )
        self._playlist = context
        self._forget_in_review()
        self._start_review_afresh()
        self._rebuild_menu()
        extra_commands.displayFeedback(f"DNA: playlist {context.display_name}", 3.0)
        self._sync_current_source()

    def dna_session_id(self):
        """The DNA session of the open playlist, or None (not signed in, no
        playlist, or DNA could not be asked). Asked of DNA once per playlist."""
        session, playlist = self._session, self._playlist
        if not session or not playlist:
            return None
        if playlist.entity_id not in self._session_ids:
            try:
                self._session_ids[playlist.entity_id] = ensure_session(
                    session.api_base_url,
                    session.email,
                    playlist.project_id,
                    playlist.entity_id,
                )
            except ApiError as e:
                self._report(e)
                return None
        return self._session_ids[playlist.entity_id]

    # -- In review ---------------------------------------------------------

    def _forget_in_review(self):
        self._last_source = None
        self._in_review = None
        self._in_review_source = None
        self._last_notice = None

    def on_frame_changed(self, event):
        event.reject()  # other packages listen to this too
        self._sync_current_source()

    def on_media_loaded(self, event):
        """New media or a new view: look as soon as the source is on screen."""
        event.reject()
        # RV reuses source node names across loads, so forget the last one.
        self._last_source = None
        self._load_sync_attempts = LOAD_SYNC_ATTEMPTS
        self._load_sync_timer.start()  # restarts, so a burst of events coalesces

    def _run_load_sync(self):
        # Keep looking for a moment even once a source is found: straight
        # after the event it is often still the one from before.
        self._sync_current_source()
        self._load_sync_attempts -= 1
        if self._load_sync_attempts > 0:
            self._load_sync_timer.start()

    def _sync_current_source(self):
        """Tell DNA the version on screen, if it changed.

        Returns False when there is no source at the current frame.
        """
        if not self._session:
            return True
        try:
            sources = commands.sourcesAtFrame(commands.frame())
        except Exception:
            return False
        if not sources:
            return False
        source = sources[0]
        if source != self._last_source:
            self._last_source = source
            self._push_source(source)
        return True

    def _push_source(self, source):
        session, playlist = self._session, self._playlist
        # Before any request: this is when the version came on screen. While
        # recording, DNA cuts the clips by it.
        seen_at = iso(utc_now()) if self._recorder.recording else None
        properties, metadata = gather_source_fields(source)
        version_id = extract_version_id(
            properties=properties, metadata=metadata, paths=self._version_id_paths
        )
        if not version_id:
            self._debug_say(f"no version id for {source}: {properties!r} {metadata!r}")
            return
        if not playlist:
            self._notify_once(
                "DNA: open a playlist from production tracking to review into"
            )
            return
        if self._in_review and self._in_review[0] == version_id:
            return
        versions = self._playlist_versions(playlist.entity_id, version_id)
        if versions is None:
            return
        name = versions.get(version_id)
        if name is None:
            label = properties.get("tracking.name") or f"version {version_id}"
            self._notify_once(
                f"DNA: {label} is not on playlist {playlist.display_name}"
            )
            return
        session_id = self.dna_session_id()
        if not session_id:
            return
        try:
            set_in_review(
                session.api_base_url,
                session.email,
                session_id,
                playlist.entity_id,
                version_id,
                occurred_at=seen_at,
            )
        except ApiError as e:
            self._report(e)
            return
        left = self._in_review[0] if self._in_review else None
        self._in_review = (version_id, name)
        self._in_review_source = source
        if left and left != version_id:
            self._note_on_leaving(left)
        self._restore_drawings(version_id, source)
        self._last_notice = None
        self._load_transcript(playlist.entity_id, version_id, name)
        self._notes.mark_reviewed(version_id, name)
        self._rebuild_menu()
        self._debug_say(f"in review: {name} ({version_id}) on session {session_id}")

    def _playlist_versions(self, playlist_id, version_id):
        """The playlist's versions, id -> name. None if DNA could not say.

        Asked again when ``version_id`` is not in a recent answer, in case it
        was only just added to the playlist.
        """
        session = self._session
        cached = self._versions.get(playlist_id)
        now = time.monotonic()
        if cached and version_id in cached[1]:
            if now - cached[0] < PLAYLIST_VERSIONS_TTL_S:
                return cached[1]
        try:
            versions = playlist_versions(
                session.api_base_url, session.email, playlist_id
            )
        except ApiError as e:
            self._report(e)
            return None
        self._versions[playlist_id] = (now, versions)
        return versions

    def _notify_once(self, message):
        """Say something over the viewer, once until something else happens."""
        if message == self._last_notice:
            return
        self._last_notice = message
        print(f"dna_supervisor: {message}", flush=True)
        extra_commands.displayFeedback(message, 5.0)

    def _report(self, error):
        """Tell the user a DNA request failed, once per distinct failure."""
        if error.status is None:
            self._notify_once("DNA unreachable: not following what is on screen")
        elif error.status == 409:
            self._notify_once("DNA: in review is pinned in DNA, so RV is not followed")
        elif error.status in (401, 403):
            self._notify_once("DNA did not accept the sign-in. Choose DNA > Sign In...")
        else:
            self._notify_once(f"DNA refused ({error.status}): {error}")

    def _debug_say(self, message):
        if self._debug:
            print(f"dna_supervisor: {message}", flush=True)
            extra_commands.displayFeedback(f"DNA debug: {message}", 6.0)

    def _debug_result(self, result):
        if result is None:
            return
        status = result.status if result.status is not None else "network error"
        body = (result.response_body or "(empty)").replace("\n", " ")[:240]
        self._debug_say(f"{result.method} {result.url} -> {status} {body}")

    # -- Recording ---------------------------------------------------------

    def _rebuild_menu(self):
        """Redraw the menu, and the panel, which shows the same state."""
        self.setMenuStrict(self._build_menu())
        recorder = self._recorder
        sending = bool(
            recorder.recording or recorder.starting or recorder.progress_lines()
        )
        if self._was_sending and not sending:
            self._load_clips()  # a recording has just reached DNA, or not
        self._was_sending = sending
        self._refresh_panel()

    # -- The panel ---------------------------------------------------------

    def _sync_feed(self):
        """Listen to DNA's events while there is a playlist to file them under."""
        if self._session and self._playlist:
            self._feed.open(self._session.api_base_url)
        else:
            self._feed.close()

    def _on_dna_event(self, message):
        # Inside the socket's handler: only take the text and redraw.
        if self._playlist and self._transcript.apply(message, self._playlist.entity_id):
            self._refresh_transcript()

    def _load_transcript(self, playlist_id, version_id, name):
        """What DNA already has for a version, the first time it is in review."""
        known = self._transcript.has(version_id)
        self._transcript.set_name(version_id, name)
        if known:
            return
        session = self._session
        try:
            segments = version_segments(
                session.api_base_url, session.email, playlist_id, version_id
            )
        except ApiError as e:
            self._debug_say(f"could not read the transcript of {name}: {e}")
            return
        self._transcript.load(version_id, segments)

    def _show_panel(self):
        if self._panel is None:
            window = qtutils.sessionWindow()
            self._panel = DnaPanel(
                window,
                on_generate=self.generate_notes,
                on_edit=self._note_edited,
                on_annotate=self.toggle_annotate,
                on_remove_picture=self._remove_picture,
                on_refresh_recordings=self._load_clips,
                on_visibility=self._refresh_panel,
            )
            window.addDockWidget(
                QtCore.Qt.DockWidgetArea.RightDockWidgetArea, self._panel
            )
        self._panel.show()
        self._refresh_panel()

    def toggle_panel(self, event=None):
        if self._panel is not None and self._panel.isVisible():
            self._panel.hide()
        else:
            self._show_panel()

    def _panel_menu_state(self):
        showing = self._panel is not None and self._panel.isVisible()
        return commands.CheckedMenuState if showing else commands.UncheckedMenuState

    def _panel_status(self):
        if not self._session:
            return "Not signed in. Choose DNA > Sign In..."
        if not self._playlist:
            return "Open a playlist from production tracking to review into."
        recorder = self._recorder
        if recorder.recording:
            state = f"● Recording. {recorder.microphone_line()}"
        elif recorder.starting:
            state = "Starting recording..."
        else:
            state = "Not recording"
        return f"{self._playlist.display_name} · {self._in_review_line()}\n{state}"

    def _refresh_panel(self):
        if self._panel is None or not self._panel.isVisible():
            return
        self._panel.set_status(self._panel_status())
        self._refresh_transcript()
        self._refresh_notes()
        self._refresh_recordings()

    def _refresh_transcript(self):
        if self._panel is None or not self._panel.isVisible():
            return
        current = self._in_review[0] if self._in_review else None
        self._panel.set_transcript(self._transcript.to_html(current), current)

    def _ask(self, message):
        answer = QtWidgets.QMessageBox.question(
            qtutils.sessionWindow(), "DNA recording", message
        )
        return answer == QtWidgets.QMessageBox.StandardButton.Yes

    def start_recording(self, event=None):
        if not self._session:
            return
        if not self._playlist:
            self._warn(
                "DNA recording",
                "Open a playlist from production tracking first. DNA files the "
                "recording under the playlist's versions.",
            )
            return
        session_id = self.dna_session_id()
        if not session_id:
            self._warn("DNA recording", "Could not reach DNA to start the recording.")
            return
        self._recorder.start(session_id)

    def stop_recording(self, event=None):
        was_recording = self._recorder.recording
        self._recorder.stop()
        if was_recording and self._in_review:
            # The last version of a review is never moved on from.
            self._note_on_leaving(self._in_review[0], stopped=True)

    def send_unsent(self, event=None):
        self._recorder.send_unsent()

    def _recording_started(self):
        # Report what is on screen now, timed on the recording's clock.
        self._forget_in_review()
        self._sync_current_source()

    def on_session_closing(self, event):
        """RV is closing mid-recording: finish the file so it can be sent later."""
        event.reject()
        self._recorder.stop(wait=True)

    def _recording_items(self, state):
        recorder = self._recorder
        ready = self._session is not None
        if recorder.starting:
            items = [("Starting recording...", None, None, state(False))]
        elif recorder.recording:
            items = [
                ("Stop Recording", self.stop_recording, None, state(True)),
                (recorder.microphone_line(), None, None, state(False)),
            ]
        else:
            items = [("Start Recording", self.start_recording, None, state(ready))]
        items += [(line, None, None, state(False)) for line in recorder.progress_lines()]
        unsent = len(recorder.unsent())
        if unsent:
            label = (
                "Send Unsent Recording to DNA"
                if unsent == 1
                else f"Send {unsent} Unsent Recordings to DNA"
            )
            items.append((label, self.send_unsent, None, state(ready)))
        return items

    # -- Notes --------------------------------------------------------------
    #
    # A note is a draft in DNA, one per version, until it is published.
    # Generate Notes has DNA write one from each reviewed version's
    # transcript; the panel shows them to be read and edited. Every request
    # here runs in the background: writing a note takes a language model a
    # while.

    def _start_review_afresh(self):
        """Another playlist, or another sign-in: nothing carries over."""
        self._transcript.clear()
        self._notes.clear()
        self._annotations.clear()
        self._awaiting_notes = {}
        self._dismissed = {}
        self._pictured = {}
        self._drawings = {}
        self._clips.clear()
        self._notes_epoch += 1
        self._sync_feed()
        self._load_drafts()
        self._load_clips()

    def _load_drafts(self):
        """Fetch the drafts this person already has on the playlist."""
        session, playlist = self._session, self._playlist
        if not session or not playlist:
            return
        epoch = self._notes_epoch
        api, email, playlist_id = session.api_base_url, session.email, playlist.entity_id

        def work():
            return (
                playlist_drafts(api, email, playlist_id),
                playlist_versions(api, email, playlist_id),
            )

        def done(result, error):
            if epoch != self._notes_epoch:
                return
            if error:
                self._debug_say(f"could not read the draft notes: {error}")
                return
            drafts, names = result
            self._notes.load_drafts(drafts, email, names)
            self._refresh_notes()

        self._work.submit(work, done)

    def generate_notes(self, event=None):
        session, playlist = self._session, self._playlist
        if not session or not playlist:
            self._warn(
                "DNA notes",
                "Sign in and open a playlist from production tracking first.",
            )
            return
        if self._panel is not None:
            self._panel.notes.flush()  # edits go to DNA first: it starts from them
        write, attach = self._notes_to_prepare()
        if not write and not attach:
            if not self._notes.writing():
                self._warn(
                    "DNA notes",
                    "There are no notes to prepare.\n\nDNA writes a note for each "
                    "version you have looked at here that has a transcript (from "
                    "recording with the microphone) and no note yet, and adds "
                    "the frames you have drawn on. To have a note written "
                    "again, empty its text first.",
                )
            return
        self._prepare_notes(write, attach)
        self._show_panel()
        self._panel.show_notes_tab()
        self._rebuild_menu()

    def _notes_to_prepare(self):
        """(versions DNA can write a note for, versions with frames to add)."""
        write = {
            note["version_id"]
            for note in self._notes.to_write(lambda v: bool(self._transcript.lines(v)))
        }
        attach = {
            v
            for v in self._annotations.versions_with_unsent()
            if (self._notes.get(v) or {}).get("state") not in (WRITING, ATTACHING)
            and not (self._notes.get(v) or {}).get("published")
        }
        return write, attach

    def _note_on_leaving(self, version_id, stopped=False):
        """A version has been moved on from: if it has no note, have one
        written once its transcript is in, as Generate Notes would.

        DNA files a line when it has been said to the end, which can be
        several seconds after the version is left, so the version is watched
        until its lines are in and have stopped changing. ``stopped`` is for
        the version on screen when the recording is stopped: it is not left,
        but nothing more will be said over it.
        """
        self._awaiting_notes[version_id] = {
            "stopped": stopped,
            "lines": None,
            "until": time.monotonic() + AUTO_NOTE_WAIT_S,
        }
        self._auto_note_timer.start()

    def _write_awaited_notes(self):
        if not self._session or not self._playlist:
            self._awaiting_notes = {}
        now = time.monotonic()
        on_screen = self._in_review[0] if self._in_review else None
        ready = set()
        for version_id, waiting in list(self._awaiting_notes.items()):
            note = self._notes.get(version_id) or {}
            back_on_it = version_id == on_screen and not waiting["stopped"]
            if back_on_it or note.get("content", "").strip() or now > waiting["until"]:
                # Back on it (it waits to be left again), has a note, or
                # nothing was said over it.
                del self._awaiting_notes[version_id]
                continue
            lines = [line.get("text") for line in self._transcript.lines(version_id)]
            if lines and lines == waiting["lines"]:
                ready.add(version_id)
                del self._awaiting_notes[version_id]
            waiting["lines"] = lines
        if not self._awaiting_notes:
            self._auto_note_timer.stop()
        if ready:
            write, attach = self._notes_to_prepare()
            ready &= write
        if ready:
            self._debug_say(f"writing the notes of versions left: {sorted(ready)}")
            self._prepare_notes(ready, attach & ready)
            self._rebuild_menu()

    def _prepare_notes(self, write, attach):
        session, playlist = self._session, self._playlist
        epoch = self._notes_epoch
        api, email, playlist_id = session.api_base_url, session.email, playlist.entity_id
        for note in [n for n in self._notes.shown_or_reviewed() if n["version_id"] in write | attach]:
            version_id = note["version_id"]
            writes = version_id in write
            unsent = self._annotations.unsent(version_id)
            kept = note["other_attachments"] + self._annotations.attachment_ids(version_id)
            self._notes.set_state(version_id, WRITING if writes else ATTACHING)

            def work(version_id=version_id, writes=writes, unsent=unsent, kept=kept):
                text = write_note(api, email, playlist_id, version_id) if writes else None
                sent = [
                    (frame, path, upload_attachment(api, email, path))
                    for frame, path in unsent
                ]
                save_draft(
                    api,
                    email,
                    playlist_id,
                    version_id,
                    content=text,
                    edited=False if writes else None,
                    attachment_ids=kept + [a for _, _, a in sent] if sent else None,
                )
                return text, sent

            def done(result, error, version_id=version_id):
                if epoch != self._notes_epoch:
                    return
                note = self._notes.get(version_id)
                if error:
                    self._notes.set_state(
                        version_id, FAILED, f"Could not prepare the note: {error}"
                    )
                else:
                    text, sent = result
                    for frame, path, attachment_id in sent:
                        self._annotations.sent(version_id, frame, path, attachment_id)
                    if text is not None:
                        self._notes.set_content(version_id, text)
                    else:
                        self._notes.set_state(version_id, SAVED)
                if not self._notes.writing():
                    extra_commands.displayFeedback(
                        "DNA: notes are ready to review in the DNA panel", 5.0
                    )
                self._rebuild_menu()

            self._work.submit(work, done)

    def _note_edited(self, version_id, text):
        """Text typed in the panel: save it as the draft."""
        session, playlist = self._session, self._playlist
        if not session or not playlist:
            return
        epoch = self._notes_epoch
        api, email, playlist_id = session.api_base_url, session.email, playlist.entity_id
        self._notes.set_content(version_id, text, SAVING)
        self._refresh_notes()

        def done(_result, error):
            note = self._notes.get(version_id)
            if epoch != self._notes_epoch or not note:
                return
            if error:
                self._notes.set_state(version_id, FAILED, f"Could not save: {error}")
            elif note["content"] == text and note["state"] == SAVING:
                self._notes.set_state(version_id, SAVED)
            self._refresh_notes()

        self._work.submit(
            lambda: save_draft(api, email, playlist_id, version_id, text, edited=True),
            done,
        )

    # -- Annotated frames -----------------------------------------------------
    #
    # When a drawing on a frame is left alone for a moment, RV pictures the
    # viewer, drawing and all, and keeps it for that frame of the version in
    # review. Drawing on the frame again replaces the picture; undoing the
    # drawing drops it. The pictures go to DNA when notes are prepared.

    def on_graph_state_change(self, event):
        event.reject()
        changed = event.contents() or ""
        if not self._heard_changes:
            self._heard_changes = True
            self._debug_say(f"RV is telling DNA of changes, first: {changed}")
        node, _, part = changed.partition(".")
        drawing = ":" in part.split(".")[0] or part in PAINT_COUNTERS
        if is_paint_change(changed) or (drawing and self._is_paint_node(node)):
            self._paint_changed(changed)

    def _is_paint_node(self, node):
        """Whether a node holds drawings, whatever it is called."""
        known = self._paint_nodes.get(node)
        if known is None:
            try:
                known = commands.nodeType(node) == "RVPaint"
            except Exception:
                known = False
            self._paint_nodes[node] = known
            if known:
                self._debug_say(f"drawings are kept on {node}")
        return known

    def on_paint_changed(self, event):
        event.reject()
        self._paint_changed()

    def _paint_changed(self, changed="an annotation event"):
        if self._picturing:
            return
        if not self._in_review:
            self._debug_say("drawing seen, but no version is in review")
            return
        try:
            self._paint_frame = commands.frame()
        except Exception as error:
            self._debug_say(f"drawing seen, but RV gave no frame: {error}")
            return
        if not self._paint_timer.isActive():
            self._debug_say(f"drawing seen on frame {self._paint_frame}: {changed}")
        self._paint_timer.start()  # restarts: waits for the drawing to settle

    def _picture_annotation(self):
        if not self._in_review or not self._session:
            self._debug_say("no picture: not signed in or no version in review")
            return
        try:
            frame = commands.frame()
            sources = commands.sourcesAtFrame(frame)
        except Exception as error:
            self._debug_say(f"no picture: {error}")
            return
        # The drawings are kept whatever happens to the picture: a frame
        # moved on from in the meantime is still a frame drawn on.
        self._picturing = True  # nothing done here is a new drawing
        try:
            self._keep_drawings(self._in_review[0], self._in_review_source)
        finally:
            QtCore.QTimer.singleShot(0, self._picturing_done)
        if frame != self._paint_frame or not sources:
            self._debug_say("no picture: the frame changed before the drawing settled")
            return
        if sources[0] != self._in_review_source:
            self._debug_say(
                f"no picture: {sources[0]} is not the version in review "
                f"({self._in_review_source})"
            )
            return
        version_id, name = self._in_review
        try:
            source_frame = int(extra_commands.sourceFrame(frame))
        except Exception:
            source_frame = frame
        try:
            annotated = frame in set(extra_commands.findAnnotatedFrames())
        except Exception:
            annotated = True
        key = (version_id, source_frame)
        drawing = self._drawing_on(frame, source_frame)
        if annotated and key in self._dismissed:
            if self._dismissed[key] == drawing:
                self._debug_say(
                    f"no picture: frame {source_frame} was taken off the note "
                    "and its drawing has not changed"
                )
                return
            del self._dismissed[key]
        elif not annotated:
            self._dismissed.pop(key, None)
        self._pictured[key] = drawing
        self._picturing = True  # looking at the drawing touches paint properties
        try:
            if annotated:
                path = self._annotations.new_path(name, source_frame)
                if not self._export_view(path):
                    self._debug_say(f"could not picture frame {source_frame} of {name}")
                    return
                replaced = self._annotations.set(version_id, source_frame, path)
                self._debug_say(f"pictured frame {source_frame} of {name}")
            else:
                self._debug_say(f"no picture: RV lists no drawing on frame {frame}")
                replaced = self._annotations.remove(version_id, source_frame)
        finally:
            QtCore.QTimer.singleShot(0, self._picturing_done)
        self._forget_attachment(version_id, replaced)
        self._notes.mark_reviewed(version_id, name)
        self._notes.set_pictures(version_id, self._annotations.pictures(version_id))
        self._refresh_notes()

    # Drawings through the review. Production tracking's review package
    # loads a version afresh each time it is chosen, without what was drawn
    # on it, and warns of "unsaved annotations" on the way out. DNA keeps
    # each version's drawings as they are made and puts them back when the
    # version is loaded again, and tells that package there is nothing to
    # warn about: DNA has the pictures.

    def _source_base(self, source):
        """The name RV gave a source's group, which its paint nodes carry."""
        try:
            return commands.nodeGroup(source) or None
        except Exception:
            return None

    def _paint_nodes_of(self, base):
        """Every paint node that draws on a source: its own, and the one the
        sequence showing it keeps for it, which is where RV draws."""
        mark = re.compile(re.escape(base) + r"(?!\d)")
        try:
            return [n for n in commands.nodesOfType("RVPaint") if mark.search(n)]
        except Exception as error:
            self._debug_say(f"no paint nodes found for {base}: {error}")
            return []

    def _read_paint(self, node):
        """A paint node's drawings: (property, type, width, values) each."""
        readers = {
            commands.IntType: commands.getIntProperty,
            commands.FloatType: commands.getFloatProperty,
            commands.StringType: commands.getStringProperty,
        }
        kept = []
        for name in commands.properties(node):
            part = name[len(node) + 1 :]
            component = part.split(".")[0]
            if ":" not in component and part not in PAINT_COUNTERS:
                continue  # strokes, text and frames are all named kind:...
            info = commands.propertyInfo(name)
            fact = info.get if isinstance(info, dict) else lambda k, d=None: getattr(info, k, d)
            kind = fact("type")
            reader = readers.get(kind)
            if reader is None:
                continue
            width = next((d for d in (fact("dimensions") or ()) if d), 1)
            kept.append((part, kind, width, list(reader(name))))
        return kept

    @staticmethod
    def _has_drawings(kept):
        return any(part.endswith(".order") and values for part, _, _, values in kept)

    def _keep_drawings(self, version_id, source):
        base = self._source_base(source)
        if not base:
            return
        kept = []  # (paint node, named with {} for the source, its drawings)
        for node in self._paint_nodes_of(base):
            try:
                drawings = self._read_paint(node)
            except Exception as error:
                self._debug_say(f"could not keep the drawings on {node}: {error}")
                continue
            if self._has_drawings(drawings):
                kept.append((node.replace(base, "{}"), drawings))
        if kept:
            self._drawings[version_id] = kept
            self._debug_say(
                f"kept the drawings of version {version_id} from "
                + ", ".join(name.format(base) for name, _ in kept)
            )
        elif self._drawings.pop(version_id, None):
            self._debug_say(f"version {version_id} has no drawings any more")
        self._calm_review_package(source)

    def _restore_drawings(self, version_id, source, tries=RESTORE_TRIES):
        """Put a version's drawings back on a source just loaded.

        The sequence's paint node for the source may not be there yet, so
        this looks again for a while.
        """
        kept = self._drawings.get(version_id)
        if not kept or not self._in_review or self._in_review[0] != version_id:
            return
        if source != self._in_review_source:
            return
        base = self._source_base(source)
        if not base:
            return
        writers = {
            commands.IntType: commands.setIntProperty,
            commands.FloatType: commands.setFloatProperty,
            commands.StringType: commands.setStringProperty,
        }
        waiting = []
        self._picturing = True  # putting them back is not a new drawing
        try:
            for template, drawings in kept:
                node = template.format(base)
                if not commands.nodeExists(node):
                    waiting.append(node)
                    continue
                if self._has_drawings(self._read_paint(node)):
                    continue  # RV still has them
                for part, kind, width, values in drawings:
                    name = f"{node}.{part}"
                    if not commands.propertyExists(name):
                        commands.newProperty(name, kind, width)
                    writers[kind](name, values, True)
                self._debug_say(f"put back the drawings of version {version_id} on {node}")
            self._calm_review_package(source)
            commands.redraw()
        except Exception as error:
            self._debug_say(f"could not put back the drawings: {error}")
            return
        finally:
            QtCore.QTimer.singleShot(0, self._picturing_done)
        if waiting and tries > 0:
            QtCore.QTimer.singleShot(
                RESTORE_RETRY_MS,
                lambda: self._restore_drawings(version_id, source, tries - 1),
            )
        elif waiting:
            self._debug_say(f"no paint node to put drawings back on: {waiting}")

    def _calm_review_package(self, source):
        """Tell production tracking's review package that the drawings on a
        source are looked after, so it does not warn they will be lost."""
        flag = f"{source}.{REVIEW_PACKAGE_UNSAVED_FLAG}"
        try:
            if not commands.propertyExists(flag):
                if not commands.propertyExists(f"{source}.tracking.info"):
                    return  # not a source of that package
                commands.newProperty(flag, commands.IntType, 1)
            elif commands.getIntProperty(flag) == [0]:
                return
            commands.setIntProperty(flag, [0], True)
        except Exception as error:
            self._debug_say(f"could not mark the drawings as kept: {error}")

    def _drawing_on(self, frame, source_frame):
        """What is drawn on a frame: the strokes RV lists for it, in order.

        Paint nodes number frames their own way, so both the frame of the
        view and the frame of the source are looked under.
        """
        marks = {f".frame:{int(n)}.order" for n in (frame, source_frame) if n is not None}
        drawn = []
        for node in sorted(n for n, is_paint in self._paint_nodes.items() if is_paint):
            try:
                names = commands.properties(node)
            except Exception:
                continue
            for name in sorted(names):
                if any(name.endswith(mark) for mark in marks):
                    try:
                        drawn.append((name, tuple(commands.getStringProperty(name))))
                    except Exception:
                        pass
        return tuple(drawn)

    def _forget_attachment(self, version_id, attachment_id):
        """A picture DNA was holding is no longer wanted: take it off the
        draft that lists it, then have DNA drop it."""
        session, playlist = self._session, self._playlist
        if not attachment_id or not session or not playlist:
            return
        api, email, playlist_id = session.api_base_url, session.email, playlist.entity_id
        note = self._notes.get(version_id) or {}
        kept = list(note.get("other_attachments") or [])
        kept += self._annotations.attachment_ids(version_id)

        def forget():
            save_draft(api, email, playlist_id, version_id, attachment_ids=kept)
            delete_attachment(api, email, attachment_id)

        self._work.submit(
            forget,
            lambda _result, error: error
            and self._debug_say(f"could not drop a picture: {error}"),
        )

    def _remove_picture(self, version_id, frame):
        """The x on a thumbnail: the picture comes off the note.

        The drawing itself stays in RV. Drawing on that frame again pictures
        it again; until then RV stirring the paint nodes does not.
        """
        self._dismissed[(version_id, frame)] = self._pictured.get((version_id, frame))
        self._forget_attachment(version_id, self._annotations.remove(version_id, frame))
        self._notes.set_pictures(version_id, self._annotations.pictures(version_id))
        self._refresh_notes()

    # RV's own annotation tool, switched on and off from the panel.

    def _annotate_mode(self):
        """(mode name, whether it is on) for RV's annotation tool."""
        for name in ANNOTATE_MODES:
            try:
                if commands.isModeActive(name):
                    return name, True
            except Exception:
                pass
        return ANNOTATE_MODES[0], False

    def toggle_annotate(self):
        """Switch RV's annotation tool, as Tools > Annotation does.

        Through RV's mode manager, which loads the tool the first time it is
        asked for: until then RV has no such mode to activate.
        """
        name, was_on = self._annotate_mode()
        self._ask_for_annotate(name)
        QtCore.QTimer.singleShot(
            400, lambda: self._annotate_switched(was_on, list(ANNOTATE_MODES[1:]))
        )

    def _ask_for_annotate(self, name):
        try:
            commands.sendInternalEvent("mode-manager-toggle-mode", name)
        except Exception as error:
            self._debug_say(f"could not ask RV for {name}: {error}")

    def _annotate_switched(self, was_on, others):
        """Check the tool did switch; if it did not come on, try RV's other one."""
        on = self._annotate_mode()[1]
        if on == was_on and not was_on and others:
            self._ask_for_annotate(others[0])
            QtCore.QTimer.singleShot(
                400, lambda: self._annotate_switched(was_on, others[1:])
            )
            return
        if on == was_on:
            extra_commands.displayFeedback(
                "DNA could not switch RV's annotation tool. Use Tools > Annotation.",
                6.0,
            )
        elif on:
            self._place_annotation_tools()
        self._show_annotating()

    def _place_annotation_tools(self):
        """RV's drawing tools as a window of their own, free to be moved,
        put at the right of the picture the first time."""
        try:
            window = qtutils.sessionWindow()
            for dock in window.findChildren(QtWidgets.QDockWidget):
                if dock is self._panel or dock.windowTitle() != ANNOTATE_DOCK_TITLE:
                    continue
                was_docked = not dock.isFloating()
                dock.setFloating(True)
                dock.show()
                if was_docked or not self._annotation_tools_placed:
                    view = self._viewer()
                    corner = view.mapToGlobal(QtCore.QPoint(view.width(), 0))
                    dock.move(corner.x() - dock.width() - 16, corner.y() + 48)
                    self._annotation_tools_placed = True
                dock.raise_()
                return
            self._debug_say("RV's drawing tools were not found to place")
        except Exception as error:
            self._debug_say(f"could not place RV's drawing tools: {error}")

    def _show_annotating(self):
        if self._panel is not None and self._panel.isVisible():
            self._panel.notes.show_annotating(self._annotate_mode()[1])

    def _picturing_done(self):
        self._picturing = False

    def _export_view(self, path):
        """Save what the viewer shows, drawing included. True if it worked."""
        try:
            commands.exportCurrentFrame(path)
        except Exception as error:
            self._debug_say(f"exportCurrentFrame failed: {error}")
        if os.path.isfile(path) and os.path.getsize(path):
            self._trim_picture(path)
            return True
        try:  # the viewer widget itself, as the recording does with the window
            return bool(self._viewer().grab().save(path, "PNG"))
        except Exception as error:
            self._debug_say(f"could not grab the viewer: {error}")
            return False

    def _grab_viewer(self):
        """A frame of the recording: RV's viewer and nothing around it.

        The viewer holds the media, what is drawn on it, and RV's timeline
        while that is showing. The panels and toolbars are left out.
        """
        viewer = self._viewer()
        try:
            image = viewer.grabFramebuffer()
            if not image.isNull():
                return image
        except Exception as error:
            if not self._grab_problem_said:
                self._grab_problem_said = True
                self._debug_say(f"the viewer gave no frame directly: {error}")
        return viewer.grab().toImage()

    def _viewer(self):
        """The widget RV shows the picture in.

        Not rv.qtutils.sessionGLView: in OpenRV it fails on a name it never
        imports.
        """
        try:
            import shiboken6
            from PySide6.QtOpenGLWidgets import QOpenGLWidget

            pointer = commands.sessionGLView()
            if pointer is not None:
                return shiboken6.wrapInstance(pointer, QOpenGLWidget)
        except Exception as error:
            self._debug_say(f"RV's viewer was not found directly: {error}")
        return qtutils.sessionWindow().centralWidget()

    def _trim_picture(self, path):
        """Cut the empty viewer around the image off a picture.

        RV saves the whole viewer, see-through wherever the image does not
        reach, which shows as white bands on a note. Keep what was drawn:
        the image and any stroke that runs off it.
        """
        try:
            picture = QtGui.QImage(path)
            if picture.isNull() or not picture.hasAlphaChannel():
                return
            mask = QtGui.QBitmap.fromImage(picture.createAlphaMask())
            drawn = QtGui.QRegion(mask).boundingRect()
            if drawn.isEmpty() or drawn == picture.rect():
                return
            picture.copy(drawn).save(path, "PNG")
        except Exception as error:
            self._debug_say(f"could not trim the picture: {error}")

    def _notes_summary(self, shown):
        """The line above the note: what is going on, and what else there is."""
        drafts = len(self._notes.shown())
        others = drafts - len(shown)
        writing = self._notes.writing()
        if writing:
            return f"DNA is preparing notes: {writing} to go."
        if not self._in_review:
            if drafts:
                return (
                    f"{drafts} draft note(s) in this review. Each shows when "
                    "its version is on screen."
                )
            return "No version in review. A note shows when its version is on screen."
        if shown:
            more = f" {others} more on other versions." if others else ""
            return (
                "Edit the note here: it is saved in DNA as a draft and is "
                f"not published.{more}"
            )
        more = f" There are {others} on other versions." if others else ""
        return (
            f"No note for {self._in_review[1]} yet.{more} Generate Notes has "
            "DNA write one for each version you have looked at that has a "
            "transcript, and adds the frames you have drawn on."
        )

    def _refresh_notes(self):
        """Show the note of the version in review, and only that one."""
        if self._panel is None or not self._panel.isVisible():
            return
        current = self._in_review[0] if self._in_review else None
        shown = [
            dict(n, has_transcript=bool(self._transcript.lines(current)))
            for n in self._notes.shown()
            if n["version_id"] == current
        ]
        ready = bool(self._session and self._playlist) and not self._notes.writing()
        self._panel.notes.show_notes(shown, self._notes_summary(shown), ready)

    # -- Recordings -----------------------------------------------------------
    #
    # The panel lists the clips DNA holds of the version in review, so what
    # Publish would send can be seen first. DNA is asked again when a
    # recording has been sent, after publishing, and on Refresh.

    def _load_clips(self):
        session, playlist = self._session, self._playlist
        if not session or not playlist:
            self._refresh_recordings()
            return
        epoch = self._notes_epoch
        api, email, playlist_id = session.api_base_url, session.email, playlist.entity_id
        self._clips_loading = True

        def done(versions, error):
            if epoch != self._notes_epoch:
                return  # another playlist or sign-in since
            self._clips_loading = False
            if error is None:
                self._clips.set(versions)
            elif getattr(error, "status", None) in (404, 501, 503):
                self._clips.failed("Recording is not switched on for this DNA server.")
            else:
                self._clips.failed(f"Could not read the recordings: {error}")
            self._refresh_recordings()

        self._clip_work.submit(lambda: playlist_clips(api, email, playlist_id), done)
        self._refresh_recordings()

    def _fetch_clip_picture(self, clip):
        session = self._session
        key = clip_key(clip)
        if not session or not self._clips.wants_picture(key):
            return
        self._clips.asked_for_picture(key)
        epoch = self._notes_epoch
        api, email = session.api_base_url, session.email

        def done(data, error):
            if epoch != self._notes_epoch:
                return
            if error is not None:
                self._debug_say(f"no picture of {clip['name']}: {error}")
                return
            self._clips.set_picture(key, data)
            self._refresh_recordings()

        self._clip_work.submit(lambda: clip_thumbnail(api, email, *key), done)

    def _recordings_notice(self):
        """What is not in DNA yet, so cannot be in the list below."""
        recorder = self._recorder
        lines = []
        if recorder.recording or recorder.starting:
            lines.append(
                "Recording now. Its clips show here once it is stopped and sent."
            )
        lines += recorder.progress_lines()
        unsent = len(recorder.unsent())
        if unsent:
            lines.append(
                f"{unsent} recording(s) on this computer not sent to DNA. Choose "
                "DNA > Send Unsent Recording to DNA before publishing."
            )
        return "\n".join(lines)

    def _refresh_recordings(self):
        """Show the clips of the version in review, and only those."""
        if self._panel is None or not self._panel.isVisible():
            return
        ready = bool(self._session and self._playlist)
        if not ready:
            self._panel.recordings.show_clips([], [], "", "", False)
            return
        current = self._in_review[0] if self._in_review else None
        clips = self._clips.of(current)
        for clip in clips:
            self._fetch_clip_picture(clip)
        self._panel.recordings.show_clips(
            clips,
            [self._clips.picture(clip_key(clip)) for clip in clips],
            self._clips.summary(current),
            self._recordings_notice(),
            not self._clips_loading,
        )

    # -- Publishing -----------------------------------------------------------
    #
    # Nothing leaves DNA until Publish is chosen and confirmed in the dialog,
    # which lists what each version has and lets any of it be held back.

    def publish(self, event=None):
        session, playlist = self._session, self._playlist
        if not session or not playlist or self._publishing:
            return
        recorder = self._recorder
        if recorder.recording or recorder.starting:
            self._warn("DNA publish", "Stop the recording before publishing.")
            return
        if recorder.progress_lines():
            self._warn(
                "DNA publish",
                "A recording is still on its way to DNA, so its clips are not "
                "ready. Publish once it has been sent.",
            )
            return
        if self._notes.writing():
            self._warn("DNA publish", "DNA is still preparing notes. Publish once it is done.")
            return
        if self._panel is not None:
            self._panel.notes.flush()
        api, email, playlist_id = session.api_base_url, session.email, playlist.entity_id
        try:
            clips = unpublished_clips(api, email, playlist_id)
        except ApiError as e:
            if e.status is None:
                self._warn("DNA publish", str(e))
                return
            clips = {}  # recording is not available on this server
        cached = self._versions.get(playlist_id)
        rows = publish_rows(
            self._notes.shown_or_reviewed(),
            cached[1] if cached else {},
            lambda v: bool(self._transcript.lines(v)),
            clips,
            busy_states=(WRITING, ATTACHING, SAVING, PUBLISHING),
            published_state=PUBLISHED,
        )
        if not rows:
            self._warn(
                "DNA publish",
                "There is nothing to publish from this review yet: no notes, "
                "no transcript and no recording clips.",
            )
            return
        dialog = PublishDialog(rows, playlist.display_name, qtutils.sessionWindow())
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        choices = dialog.choices()
        if not choices:
            return
        epoch = self._notes_epoch
        self._publish_results = []
        self._publishing = len(choices)
        for version_id, name, note, transcript, recording in choices:
            existing = self._notes.get(version_id) or {}
            unsent = self._annotations.unsent(version_id) if note else []
            kept = list(existing.get("other_attachments") or [])
            kept += self._annotations.attachment_ids(version_id)
            if note:
                self._notes.set_state(version_id, PUBLISHING)

            def work(version_id=version_id, note=note, transcript=transcript,
                     recording=recording, unsent=unsent, kept=kept):
                return publish_version(
                    api, email, playlist_id, version_id,
                    note, transcript, recording, unsent, kept,
                )

            def done(result, error, version_id=version_id, name=name, note=note):
                self._publishing -= 1
                if error:  # publish_version does not raise; a bug if it does
                    result = {"steps": [("Publish", False, repr(error))], "sent": []}
                self._publish_results.append((name, result))
                if epoch == self._notes_epoch:
                    for frame, path, attachment_id in result["sent"]:
                        self._annotations.sent(version_id, frame, path, attachment_id)
                    if note and note_published(result):
                        self._notes.set_state(version_id, PUBLISHED)
                    elif note:
                        problem = next(
                            (text for what, ok, text in result["steps"] if not ok), ""
                        )
                        self._notes.set_state(
                            version_id, FAILED, f"Not published: {problem}"
                        )
                self._rebuild_menu()
                if not self._publishing:
                    self._publish_finished()

            self._work.submit(work, done)
        self._rebuild_menu()
        extra_commands.displayFeedback("DNA: publishing...", 3.0)

    def _publish_finished(self):
        all_ok, text = summarize(self._publish_results)
        self._publish_results = []
        self._load_clips()  # what was published now says so
        print(f"dna_supervisor: published\n{text}", flush=True)
        box = QtWidgets.QMessageBox(qtutils.sessionWindow())
        box.setWindowTitle("DNA publish")
        box.setIcon(
            QtWidgets.QMessageBox.Icon.Information
            if all_ok
            else QtWidgets.QMessageBox.Icon.Warning
        )
        box.setText(
            "The review was published."
            if all_ok
            else "Some of the review was not published."
        )
        box.setInformativeText(text)
        box.exec()

    def _publish_item(self, state):
        if self._publishing:
            return (f"Publishing... {self._publishing} to go", None, None, state(False))
        ready = bool(self._session and self._playlist)
        return ("Publish...", self.publish, None, state(ready))

    def _notes_item(self, state):
        writing = self._notes.writing()
        if writing:
            return (f"Writing notes... {writing} to go", None, None, state(False))
        ready = bool(self._session and self._playlist)
        return ("Generate Notes", self.generate_notes, None, state(ready))

    def toggle_debug(self, event=None):
        self._debug = not self._debug
        _write_setting(DEBUG_SETTING, "true" if self._debug else "false")
        extra_commands.displayFeedback(
            f"DNA debug mode {'on' if self._debug else 'off'}", 2.0
        )

    def _in_review_line(self):
        if not self._in_review:
            return "In review: nothing yet"
        return f"In review: {self._in_review[1]}"

    def _status_line(self):
        if not self._session:
            return "Not signed in"
        return f"Signed in as {self._session.email}"

    def _show_line(self):
        if not self._playlist:
            return "Show: none"
        return f"Show: {self._project_name(self._playlist.project_id)}"

    def _playlist_line(self):
        if not self._playlist:
            return "Playlist: none (open one from production tracking)"
        return f"Playlist: {self._playlist.display_name}"

    def _project_name(self, project_id):
        """The show's name from DNA, which RV is only told the id of."""
        session = self._session
        if self._project_names is None and session:
            self._project_names = {}  # asked once per sign-in, even if it fails
            try:
                projects = list_projects(session.api_base_url, session.email)
            except ApiError as e:
                print(f"dna_supervisor: could not read show names: {e}", flush=True)
            else:
                self._remember_projects(projects)
        return (self._project_names or {}).get(project_id) or f"#{project_id}"

    def _remember_projects(self, projects):
        self._project_names = {p.id: p.display_name for p in projects}

    def _build_menu(self):
        signed_in = self._session is not None

        def state(enabled):
            return lambda: (
                commands.NeutralMenuState if enabled else commands.DisabledMenuState
            )

        account_item = (
            ("Sign Out", self.sign_out) if signed_in else ("Sign In...", self.sign_in)
        )
        return [
            (
                # The menu bar is the one place that is not in the recording.
                "DNA ● REC" if self._recorder.recording else "DNA",
                [
                    (self._status_line(), None, None, state(False)),
                    (self._show_line(), None, None, state(False)),
                    (self._playlist_line(), None, None, state(False)),
                    (self._in_review_line(), None, None, state(False)),
                    (*account_item, None, state(True)),
                    ("_", None),
                    *self._recording_items(state),
                    self._notes_item(state),
                    self._publish_item(state),
                    ("Show DNA Panel", self.toggle_panel, None, self._panel_menu_state),
                    ("_", None),
                    ("Set DNA Backend URL...", self.set_url, None, state(True)),
                    (
                        "Debug mode",
                        self.toggle_debug,
                        None,
                        lambda: (
                            commands.CheckedMenuState
                            if self._debug
                            else commands.UncheckedMenuState
                        ),
                    ),
                ],
            )
        ]

    def _refresh(self, projects=None):
        self._session = self._store.load_session()
        self._project_names = None
        if projects is not None:
            self._remember_projects(projects)
        self._session_ids = {}
        self._versions = {}
        self._forget_in_review()
        self._start_review_afresh()
        self._rebuild_menu()

    def sign_in(self, event=None):
        """SPIKE sign-in: as whoever is logged in to ShotGrid in this RV, by
        their email address, or an email address typed in when RV has none."""
        url = self._store.url or self._prompt_for_url()
        if not url:
            return
        text = ""
        sg_email = shotgrid_user_email()
        if sg_email:
            try:
                email = normalize_email(sg_email)
                return self._signed_in(url, email, list_projects(url, email), "ShotGrid")
            except ValueError:
                pass  # not an email address after all: ask
            except ApiError as e:
                self._warn(
                    "DNA sign-in failed",
                    f"Could not sign in as {sg_email}, the ShotGrid user in RV."
                    f"\n\n{self._signin_problem(e, url)}",
                )
                if e.status != 404:
                    return
                text = sg_email  # DNA does not know it: offer another
        parent = qtutils.sessionWindow()
        while True:
            text, ok = QtWidgets.QInputDialog.getText(
                parent,
                "Sign in to DNA",
                "Your email address in DNA:",
                QtWidgets.QLineEdit.Normal,
                text,
            )
            if not ok:
                return
            try:
                email = normalize_email(text)
                projects = list_projects(url, email)
            except ValueError as e:
                self._warn("DNA sign-in failed", str(e))
                continue
            except ApiError as e:
                self._warn("DNA sign-in failed", self._signin_problem(e, url))
                if e.status is None:
                    return
                continue
            break
        self._signed_in(url, email, projects)

    def _signed_in(self, url, email, projects, source=None):
        self._store.save_session(DnaSession(email=email, api_base_url=url))
        self._refresh(projects)
        via = f" (from {source})" if source else ""
        extra_commands.displayFeedback(f"Signed in to DNA as {email}{via}", 3.0)
        self._sync_current_source()

    def _signin_problem(self, error, url):
        if error.status == 404:
            return f"DNA does not know that email address.\n\n{error}"
        if error.status in (401, 403):
            return (
                "DNA did not accept an email address as a sign-in. This package "
                "only signs in to a DNA backend running with AUTH_PROVIDER=none."
            )
        return str(error)

    def _warn(self, title, message):
        QtWidgets.QMessageBox.warning(qtutils.sessionWindow(), title, message)

    def sign_out(self, event=None):
        self._recorder.stop()
        self._store.clear_session()
        self._refresh()
        extra_commands.displayFeedback("Signed out of DNA", 3.0)

    def set_url(self, event=None):
        self._prompt_for_url()

    def _prompt_for_url(self):
        """Ask for the backend URL and save it. Returns it, or None if cancelled."""
        parent = qtutils.sessionWindow()
        text = self._store.url or ""
        while True:
            text, ok = QtWidgets.QInputDialog.getText(
                parent,
                "DNA Backend URL",
                "DNA backend URL (for example http://localhost:8000):",
                QtWidgets.QLineEdit.Normal,
                text,
            )
            if not ok:
                return None
            try:
                if normalize_url(text) != self._store.url:
                    self._recorder.stop()  # a new backend signs out
                url = self._store.set_url(text)
            except ValueError as e:
                self._warn("Invalid DNA backend URL", str(e))
                continue
            self._refresh()
            return url


the_mode = None


def createMode():
    global the_mode
    the_mode = DnaSupervisorMode()
    return the_mode


def theMode():
    return the_mode
