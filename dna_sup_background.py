#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""Slow requests to DNA, made off RV's main thread, one after another."""

import queue
import threading

from PySide6 import QtCore

POLL_MS = 100


class Background(QtCore.QObject):
    """Runs jobs in order on one worker thread.

    ``submit(work, done)``: ``work()`` runs on the worker; then, on RV's main
    thread, ``done(result, error)`` with what it returned, or the exception
    it raised. One worker, so a save asked for before a job runs before it.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._jobs = queue.Queue()
        self._results = queue.Queue()
        self._outstanding = 0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._deliver)
        thread = threading.Thread(target=self._run, name="dna-background", daemon=True)
        thread.start()

    def submit(self, work, done):
        self._outstanding += 1
        self._jobs.put((work, done))
        self._timer.start()

    def _run(self):
        while True:
            work, done = self._jobs.get()
            try:
                self._results.put((done, work(), None))
            except Exception as error:  # handed to done(), on the main thread
                self._results.put((done, None, error))

    def _deliver(self):
        while True:
            try:
                done, result, error = self._results.get_nowait()
            except queue.Empty:
                break
            self._outstanding -= 1
            try:
                done(result, error)
            except Exception as problem:
                print(f"dna_supervisor: {problem!r}", flush=True)
        if not self._outstanding:
            self._timer.stop()
