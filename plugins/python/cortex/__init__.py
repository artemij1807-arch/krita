# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry point installed by Krita's Python Plugin Manager."""
from krita import Extension, Krita
from .qt import QTimer, QMessageBox
from .bridge import Queue
from .studio import Studio


class Cortex(Extension):
    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.queue = self.studio = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    def setup(self):
        self.app.notifier().applicationClosing.connect(self.stop)

    def createActions(self, window):
        for key, name, slot in [
                ("toggle", "Cortex: Start / stop agent", self.toggle),
                ("attach", "Cortex: Share current document", self.share)]:
            action = window.createAction("cortex_"+key, name, "tools/scripts")
            action.triggered.connect(slot)

    def message(self, text):
        QMessageBox.information(self.app.activeWindow().qwindow(), "Cortex", text)

    def toggle(self, checked=False):
        if self.queue:
            self.stop()
            self.message("Cortex stopped. Documents remain open.")
            return
        try:
            self.queue = Queue()
            self.studio = Studio(self.app, self.queue.box)
            self.timer.start(100)
        except Exception as exc:
            self.stop()
            self.message(str(exc))
            return
        self.message("Cortex started. Local programs under your account can create new "
                     "canvases. To grant access to an existing one, use Share current document.")

    def share(self, checked=False):
        if not self.studio:
            self.message("Start Cortex first.")
            return
        try:
            c = self.studio.attach(self.app.activeDocument())
            self.message("Shared document "+c.id+". Only new agent layers are writable.")
        except Exception as exc:
            self.message(str(exc))

    def stop(self):
        self.timer.stop()
        queue, self.queue, self.studio = self.queue, None, None
        if queue:
            queue.close()

    def poll(self):
        try:
            queue = self.queue
            if queue:
                queue.tick(self.studio.dispatch)
                if self.queue is queue:
                    self.timer.setInterval(10 if queue.job else 100)
        except Exception as exc:
            self.stop()
            self.message("Stopped: "+str(exc))


Krita.instance().addExtension(Cortex(Krita.instance()))
