#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""The DNA panel docked in RV's window, and the socket that feeds it."""

import json

from PySide6 import QtCore, QtGui, QtWebSockets, QtWidgets

from dna_sup_clips import duration_text
from dna_sup_notes import ATTACHING, PUBLISHING, WRITING, placeholder_text, status_text
from dna_sup_transcript import events_socket_url

RECONNECT_MS = 5000
# How long after the last keystroke an edited note is saved.
SAVE_AFTER_MS = 1500
THUMBNAIL_HEIGHT = 64
CLIP_THUMBNAIL_WIDTH = 112
CLIP_THUMBNAIL_HEIGHT = 63


class EventFeed(QtCore.QObject):
    """DNA's live events, as decoded messages handed to ``on_message``.

    Reconnects by itself for as long as it is open. ``on_message`` must not
    open or close the feed: it runs inside the socket's own handler.
    """

    def __init__(self, on_message, parent=None):
        super().__init__(parent)
        self._on_message = on_message
        self._url = None
        self._socket = None
        self._retry = QtCore.QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(RECONNECT_MS)
        self._retry.timeout.connect(self._connect)

    def open(self, api_base_url):
        """Listen to this DNA server. Does nothing if it already is."""
        url = events_socket_url(api_base_url)
        if url == self._url:
            return
        self.close()
        self._url = url
        self._connect()

    def close(self):
        self._url = None
        self._retry.stop()
        self._drop_socket()

    def _drop_socket(self):
        socket, self._socket = self._socket, None
        if socket is None:
            return
        for signal, slot in (
            (socket.disconnected, self._on_disconnected),
            (socket.textMessageReceived, self._on_text),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        socket.close()
        socket.deleteLater()

    def _connect(self):
        if not self._url:
            return
        self._drop_socket()
        socket = QtWebSockets.QWebSocket(
            "", QtWebSockets.QWebSocketProtocol.Version.VersionLatest, self
        )
        socket.textMessageReceived.connect(self._on_text)
        socket.disconnected.connect(self._on_disconnected)
        self._socket = socket
        socket.open(QtCore.QUrl(self._url))

    def _on_disconnected(self):
        # Only arms a timer: the socket is replaced from the event loop.
        if self._url:
            self._retry.start()

    def _on_text(self, text):
        try:
            message = json.loads(text)
        except ValueError:
            return
        try:
            self._on_message(message)
        except Exception as error:  # never out into Qt's socket code
            print(f"dna_supervisor: could not take a DNA event: {error!r}", flush=True)


class Thumbnail(QtWidgets.QLabel):
    """An annotated frame's picture, with an x in its corner to remove it."""

    def __init__(self, frame, path, on_remove, parent=None):
        super().__init__(parent)
        pixmap = QtGui.QPixmap(path)
        if pixmap.isNull():
            self.setText(f"frame {frame}")
            self.setMinimumSize(72, THUMBNAIL_HEIGHT)
        else:
            self.setPixmap(
                pixmap.scaledToHeight(
                    THUMBNAIL_HEIGHT, QtCore.Qt.TransformationMode.SmoothTransformation
                )
            )
        self.setToolTip(f"Annotated frame {frame}")
        self._remove = QtWidgets.QToolButton(self)
        self._remove.setText("\u00d7")
        self._remove.setToolTip("Remove this picture from the note")
        self._remove.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._remove.setFixedSize(18, 18)
        self._remove.setStyleSheet(
            "QToolButton { color: white; background: rgba(0, 0, 0, 170);"
            " border: none; border-radius: 9px; font-weight: bold; }"
            "QToolButton:hover { background: #c0392b; }"
        )
        self._remove.clicked.connect(lambda: on_remove(frame))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._remove.move(self.width() - self._remove.width() - 2, 2)


class NoteCard(QtWidgets.QFrame):
    """One version's draft note: its name, the text to edit, and a status."""

    def __init__(self, version_id, on_edit, on_remove_picture, parent=None):
        super().__init__(parent)
        self.version_id = version_id
        self._on_edit = on_edit
        self._on_remove_picture = on_remove_picture
        self._dirty = False  # typed here and not handed on yet
        self._title = QtWidgets.QLabel()
        self._title.setStyleSheet("font-weight: bold;")
        self._title.setWordWrap(True)
        self._text = QtWidgets.QPlainTextEdit()
        self._text.setMinimumHeight(90)
        self._text.setTabChangesFocus(True)
        self._text.textChanged.connect(self._on_text_changed)
        self._text.installEventFilter(self)
        self._pictures = None  # the (frame, path) list on show
        self._strip = QtWidgets.QHBoxLayout()
        self._strip.setContentsMargins(0, 0, 0, 0)
        self._strip.addStretch()
        self._status = QtWidgets.QLabel()
        self._status.setStyleSheet("color: #888;")
        self._status.setWordWrap(True)
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_AFTER_MS)
        self._save_timer.timeout.connect(self.flush)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self._title)
        layout.addWidget(self._text)
        layout.addLayout(self._strip)
        layout.addWidget(self._status)

    def _show_pictures(self, pictures):
        """A thumbnail per annotated frame, in frame order."""
        if pictures == self._pictures:
            return
        self._pictures = list(pictures)
        while self._strip.count() > 1:  # all but the stretch
            item = self._strip.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for index, (frame, path) in enumerate(pictures):
            thumbnail = Thumbnail(
                frame,
                path,
                lambda frame: self._on_remove_picture(self.version_id, frame),
            )
            self._strip.insertWidget(index, thumbnail)

    def show_note(self, note):
        self._title.setText(note["name"] or f"Version {note['version_id']}")
        self._status.setText(status_text(note))
        self._text.setPlaceholderText(
            placeholder_text(note, bool(note.get("has_transcript")))
        )
        self._text.setReadOnly(note["state"] in (WRITING, ATTACHING, PUBLISHING))
        self._show_pictures(note["pictures"])
        # Text typed here and not yet handed on is newer than the note's.
        if not self._dirty and self._text.toPlainText() != note["content"]:
            blocked = self._text.blockSignals(True)
            self._text.setPlainText(note["content"])
            self._text.blockSignals(blocked)

    def _on_text_changed(self):
        self._dirty = True
        self._save_timer.start()

    def eventFilter(self, watched, event):
        if watched is self._text and event.type() == QtCore.QEvent.Type.FocusOut:
            self.flush()
        return False

    def flush(self):
        """Hand on what was typed, if anything was."""
        self._save_timer.stop()
        if self._dirty:
            self._dirty = False
            self._on_edit(self.version_id, self._text.toPlainText())


class NotesTab(QtWidgets.QWidget):
    """The draft note of the version in review."""

    def __init__(self, on_generate, on_edit, on_annotate, on_remove_picture, parent=None):
        super().__init__(parent)
        self._on_edit = on_edit
        self._on_remove_picture = on_remove_picture
        self._annotate = QtWidgets.QPushButton("Annotate")
        self._annotate.setCheckable(True)
        self._annotate.setToolTip(
            "Turn RV's annotation tool on or off. A frame you draw on is "
            "pictured and added to the version's note."
        )
        # clicked, not toggled: only a press by the user asks RV for anything.
        self._annotate.clicked.connect(lambda _checked: on_annotate())
        self._cards = {}  # version id -> NoteCard
        self._generate = QtWidgets.QPushButton("Generate Notes")
        self._generate.clicked.connect(lambda: on_generate())
        self._summary = QtWidgets.QLabel()
        self._summary.setWordWrap(True)
        self._summary.setStyleSheet("color: #888;")
        self._list = QtWidgets.QVBoxLayout()
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.addStretch()
        holder = QtWidgets.QWidget()
        holder.setLayout(self._list)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(holder)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self._generate)
        buttons.addWidget(self._annotate)
        layout.addLayout(buttons)
        layout.addWidget(self._summary)
        layout.addWidget(scroll)

    def show_annotating(self, on):
        """Show whether RV's annotation tool is on."""
        if self._annotate.isChecked() != on:
            self._annotate.setChecked(on)

    def show_notes(self, notes, summary, can_generate):
        self._summary.setText(summary)
        self._generate.setEnabled(can_generate)
        wanted = [note["version_id"] for note in notes]
        for version_id in [v for v in self._cards if v not in wanted]:
            card = self._cards.pop(version_id)
            card.flush()  # what was typed is saved before the card goes
            self._list.removeWidget(card)
            card.deleteLater()
        for index, note in enumerate(notes):
            card = self._cards.get(note["version_id"])
            if card is None:
                card = NoteCard(
                    note["version_id"], self._on_edit, self._on_remove_picture
                )
                self._cards[note["version_id"]] = card
                self._list.insertWidget(index, card)
            card.show_note(note)

    def flush(self):
        """Hand on every edit not saved yet."""
        for card in list(self._cards.values()):
            card.flush()


class ClipRow(QtWidgets.QFrame):
    """One recording clip: its picture, name, length and whether it is out."""

    def __init__(self, clip, picture, parent=None):
        super().__init__(parent)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Maximum
        )
        thumbnail = QtWidgets.QLabel()
        thumbnail.setFixedSize(CLIP_THUMBNAIL_WIDTH, CLIP_THUMBNAIL_HEIGHT)
        thumbnail.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        thumbnail.setStyleSheet("background: #1b1b1b; color: #777;")
        pixmap = QtGui.QPixmap()
        if picture and pixmap.loadFromData(picture):
            thumbnail.setPixmap(
                pixmap.scaled(
                    thumbnail.size(),
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            thumbnail.setText("no picture")
        full_name = clip["name"] or f"clip {clip['clip_index']}"
        # Clip names are long and have no spaces: let them break at an
        # underscore so a narrow panel does not have to scroll sideways.
        name = QtWidgets.QLabel(full_name.replace("_", "_\u200b"))
        name.setWordWrap(True)
        name.setToolTip(full_name)
        name.setMinimumWidth(40)
        length = QtWidgets.QLabel(duration_text(clip["duration"]))
        length.setStyleSheet("color: #888;")
        state = QtWidgets.QLabel("Published" if clip["published"] else "Not published")
        state.setStyleSheet(
            "color: #6fbf73;" if clip["published"] else "color: #e0a84a;"
        )
        facts = QtWidgets.QHBoxLayout()
        facts.addWidget(length)
        facts.addWidget(state)
        facts.addStretch()
        text = QtWidgets.QVBoxLayout()
        text.addWidget(name)
        text.addLayout(facts)
        text.addStretch()
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(thumbnail, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        layout.addLayout(text, 1)


class RecordingsTab(QtWidgets.QWidget):
    """The recording clips of the version in review, as Publish would send."""

    def __init__(self, on_refresh, parent=None):
        super().__init__(parent)
        self._shown = None  # what the rows were last built from
        self._refresh = QtWidgets.QPushButton("Refresh")
        self._refresh.setToolTip("Ask DNA again for this review's recordings")
        self._refresh.clicked.connect(lambda: on_refresh())
        self._notice = QtWidgets.QLabel()
        self._notice.setWordWrap(True)
        self._notice.setStyleSheet("color: #e0a84a;")
        self._summary = QtWidgets.QLabel()
        self._summary.setWordWrap(True)
        self._summary.setStyleSheet("color: #888;")
        self._list = QtWidgets.QVBoxLayout()
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.addStretch()
        holder = QtWidgets.QWidget()
        holder.setLayout(self._list)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(holder)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self._refresh)
        buttons.addStretch()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(buttons)
        layout.addWidget(self._notice)
        layout.addWidget(self._summary)
        layout.addWidget(scroll)

    def show_clips(self, clips, pictures, summary, notice, can_refresh):
        """``clips`` with ``pictures``, the JPEG of each or None, in step."""
        self._summary.setText(summary)
        self._notice.setText(notice)
        self._notice.setVisible(bool(notice))
        self._refresh.setEnabled(can_refresh)
        shown = [
            (clip["recording_id"], clip["version_id"], clip["clip_index"],
             clip["name"], clip["duration"], clip["published"], bool(picture))
            for clip, picture in zip(clips, pictures)
        ]
        if shown == self._shown:
            return  # asked to redraw often; the rows are only rebuilt on change
        self._shown = shown
        while self._list.count() > 1:
            row = self._list.takeAt(0).widget()
            if row is not None:
                row.deleteLater()
        for index, (clip, picture) in enumerate(zip(clips, pictures)):
            self._list.insertWidget(index, ClipRow(clip, picture))


class PublishDialog(QtWidgets.QDialog):
    """What to publish: a row per version, a tick per thing it has.

    ``rows`` come from ``publish_rows``. After ``exec()`` is accepted,
    ``choices()`` is ``[(version_id, name, note, transcript, recording)]``
    for the rows with at least one tick.
    """

    COLUMNS = ("note", "transcript", "clips")

    def __init__(self, rows, playlist_name, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Publish to production tracking")
        self._rows = rows
        intro = QtWidgets.QLabel(
            f"Publish this review of {playlist_name}. Untick anything that "
            "should stay in DNA for now."
        )
        intro.setWordWrap(True)
        self._table = QtWidgets.QTableWidget(len(rows), 4)
        self._table.setHorizontalHeaderLabels(["Version", "Note", "Transcript", "Recording"])
        self._table.verticalHeader().hide()
        self._table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self._table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        # Real checkboxes, drawn by this dialog's own style: RV's style
        # sheet does not draw the tick of a checkable table cell.
        self._table.setStyleSheet(
            "QCheckBox { spacing: 6px; }"
            "QCheckBox::indicator { width: 14px; height: 14px;"
            " border: 1px solid #9a9aa8; border-radius: 3px; background: transparent; }"
            "QCheckBox::indicator:checked { background: #8b5cf6; border-color: #8b5cf6; }"
        )
        self._boxes = {}  # (row, column) -> QCheckBox
        for index, row in enumerate(rows):
            name = QtWidgets.QTableWidgetItem(row["name"])
            name.setFlags(QtCore.Qt.ItemFlag.ItemIsEnabled)
            self._table.setItem(index, 0, name)
            for column, key in enumerate(self.COLUMNS, start=1):
                if not row[key]:
                    item = QtWidgets.QTableWidgetItem("none")
                    item.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
                    item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    self._table.setItem(index, column, item)
                    continue
                if key == "clips":
                    label = "1 clip" if row["clips"] == 1 else f"{row['clips']} clips"
                else:
                    label = "Publish"
                box = QtWidgets.QCheckBox(label)
                box.setChecked(True)
                holder = QtWidgets.QWidget()
                inner = QtWidgets.QHBoxLayout(holder)
                inner.setContentsMargins(8, 0, 8, 0)
                inner.addWidget(box)
                self._table.setCellWidget(index, column, holder)
                self._boxes[(index, column)] = box
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            header.setSectionResizeMode(
                column, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
            )
        buttons = QtWidgets.QDialogButtonBox()
        publish = buttons.addButton(
            "Publish", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole
        )
        publish.setDefault(True)
        buttons.addButton(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self._table)
        layout.addWidget(buttons)
        self.resize(640, min(150 + 34 * len(rows), 600))

    def _ticked(self, index, column):
        box = self._boxes.get((index, column))
        return box is not None and box.isChecked()

    def choices(self):
        chosen = []
        for index, row in enumerate(self._rows):
            ticks = [self._ticked(index, column) for column in (1, 2, 3)]
            if any(ticks):
                chosen.append((row["version_id"], row["name"], *ticks))
        return chosen


class DnaPanel(QtWidgets.QDockWidget):
    """A status line, then the transcript, note and recordings of the version
    in review, a tab each."""

    def __init__(
        self,
        parent,
        on_generate,
        on_edit,
        on_annotate,
        on_remove_picture,
        on_refresh_recordings,
        on_visibility=None,
    ):
        super().__init__("DNA", parent)
        self.setObjectName("dna_supervisor_panel")
        self.setAllowedAreas(
            QtCore.Qt.DockWidgetArea.LeftDockWidgetArea
            | QtCore.Qt.DockWidgetArea.RightDockWidgetArea
        )
        self._version_id = None  # whose transcript is showing
        self._status = QtWidgets.QLabel()
        self._status.setWordWrap(True)
        self._status.setContentsMargins(6, 6, 6, 2)
        self._transcript = QtWidgets.QTextBrowser()
        self._transcript.setOpenLinks(False)
        self._tabs = QtWidgets.QTabWidget()
        self._tabs.addTab(self._transcript, "Transcript")
        self.notes = NotesTab(on_generate, on_edit, on_annotate, on_remove_picture)
        self._tabs.addTab(self.notes, "Notes")
        self.recordings = RecordingsTab(on_refresh_recordings)
        self._tabs.addTab(self.recordings, "Recordings")

        body = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._status)
        layout.addWidget(self._tabs)
        self.setWidget(body)
        self.setMinimumWidth(280)
        if on_visibility:
            self.visibilityChanged.connect(lambda _visible: on_visibility())

    def show_notes_tab(self):
        self._tabs.setCurrentWidget(self.notes)

    def set_status(self, text):
        self._status.setText(text)

    def set_transcript(self, html, version_id=None):
        """Show a version's transcript.

        More of the same version keeps the reader's place, or the end if they
        were there; another version starts at its end, where the talk is.
        """
        bar = self._transcript.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        position = bar.value()
        self._transcript.setHtml(html)
        same = version_id == self._version_id
        self._version_id = version_id
        bar.setValue(position if same and not at_end else bar.maximum())
