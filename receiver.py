"""Screen Mirror receiver. Frameless fullscreen MJPEG viewer with status overlay."""
import sys
import time
import argparse

import requests
from PyQt5 import QtCore, QtGui, QtWidgets


DEFAULT_PORT = 8765


def parse_mjpeg(response):
    boundary_marker = b"--frame"
    buf = b""
    for chunk in response.iter_content(chunk_size=16384):
        if not chunk:
            continue
        buf += chunk
        while True:
            b_idx = buf.find(boundary_marker)
            if b_idx < 0:
                break
            hdr_end = buf.find(b"\r\n\r\n", b_idx)
            if hdr_end < 0:
                break
            header = buf[b_idx:hdr_end].decode("latin-1", errors="ignore")
            length = None
            for line in header.split("\r\n"):
                if line.lower().startswith("content-length:"):
                    try:
                        length = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        length = None
                    break
            if length is None:
                buf = buf[hdr_end + 4:]
                continue
            data_start = hdr_end + 4
            data_end = data_start + length
            if len(buf) < data_end:
                break
            yield buf[data_start:data_end]
            buf = buf[data_end:]


class StreamThread(QtCore.QThread):
    frame_ready = QtCore.pyqtSignal(bytes)
    status = QtCore.pyqtSignal(str, str)  # state, message

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self.url = url
        self._running = True

    def run(self):
        while self._running:
            self.status.emit("connecting", f"Connecting to {self.url}")
            try:
                with requests.get(self.url, stream=True, timeout=(5, 10)) as r:
                    if r.status_code == 503:
                        self.status.emit("waiting", "Sender is stopped — click Start in its tray icon")
                        self._sleep(2.0)
                        continue
                    if r.status_code != 200:
                        self.status.emit("error", f"HTTP {r.status_code} from sender")
                        self._sleep(2.0)
                        continue
                    self.status.emit("streaming", "Receiving stream")
                    for jpg in parse_mjpeg(r):
                        if not self._running:
                            return
                        self.frame_ready.emit(jpg)
                self.status.emit("error", "Sender closed the connection")
                self._sleep(1.5)
            except requests.exceptions.ConnectTimeout:
                self.status.emit("error", f"Connection timed out — is the sender on and reachable at {self.url}?")
                self._sleep(2.0)
            except requests.exceptions.ConnectionError as e:
                msg = "Cannot reach sender. Check IP, that sender.exe is running, and firewall allows port."
                self.status.emit("error", msg)
                self._sleep(2.0)
            except requests.exceptions.RequestException as e:
                self.status.emit("error", f"{type(e).__name__}: {e}")
                self._sleep(2.0)

    def _sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while self._running and time.time() < end:
            self.msleep(100)

    def stop(self) -> None:
        self._running = False


RESIZE_BORDER = 6


class Viewer(QtWidgets.QWidget):
    def __init__(self, url: str):
        super().__init__()
        self.setWindowTitle("Screen Mirror")
        self.setWindowFlags(QtCore.Qt.FramelessWindowHint | QtCore.Qt.Window)
        self.setStyleSheet("background-color: black;")
        self.setMouseTracking(True)
        self.setMinimumSize(320, 180)

        self.image_label = QtWidgets.QLabel(self)
        self.image_label.setAlignment(QtCore.Qt.AlignCenter)
        self.image_label.setStyleSheet("background-color: black;")
        self.image_label.setMouseTracking(True)
        self.image_label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)

        self.status_label = QtWidgets.QLabel(self)
        self.status_label.setStyleSheet(
            "color: #ddd; background-color: rgba(0,0,0,160); "
            "padding: 8px 12px; border-radius: 4px; font-size: 14px;"
        )
        self.status_label.setText("Starting...")
        self.status_label.adjustSize()
        self.status_label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)

        self.hint_label = QtWidgets.QLabel(self)
        self.hint_label.setStyleSheet(
            "color: #888; background-color: rgba(0,0,0,140); "
            "padding: 4px 8px; border-radius: 3px; font-size: 11px;"
        )
        self.hint_label.setText("Esc: quit   F1: info   F11: fullscreen   drag edges to resize")
        self.hint_label.adjustSize()
        self.hint_label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)

        self.size_grip = QtWidgets.QSizeGrip(self)
        self.size_grip.resize(16, 16)
        self.size_grip.setStyleSheet("background-color: rgba(255,255,255,40);")

        self._url = url
        self._pix = QtGui.QPixmap()
        self._state = "connecting"
        self._last_frame_at = 0.0
        self._showing_pixmap = False
        self._drag_pos: QtCore.QPoint | None = None
        self._resize_edge: int = 0  # bitmask: 1=L 2=R 4=T 8=B
        self._resize_start_geom: QtCore.QRect | None = None
        self._resize_start_global: QtCore.QPoint | None = None

        self.resize(960, 540)
        self._center_on_screen()
        self._reposition_overlays()

        self.thread = StreamThread(url)
        self.thread.frame_ready.connect(self.on_frame)
        self.thread.status.connect(self.on_status)
        self.thread.start()

        self._idle_timer = QtCore.QTimer(self)
        self._idle_timer.timeout.connect(self._check_idle)
        self._idle_timer.start(1000)

    @QtCore.pyqtSlot(bytes)
    def on_frame(self, jpg: bytes):
        img = QtGui.QImage.fromData(jpg, "JPG")
        if img.isNull():
            self.on_status("error", "Failed to decode frame")
            return
        self._pix = QtGui.QPixmap.fromImage(img)
        self._last_frame_at = time.time()
        self._showing_pixmap = True
        self._render()
        if self._state != "streaming":
            self.on_status("streaming", "Receiving stream")

    @QtCore.pyqtSlot(str, str)
    def on_status(self, state: str, message: str):
        self._state = state
        color = {
            "connecting": "#ddd",
            "waiting": "#ffd45a",
            "streaming": "#7fdc8a",
            "error": "#ff6b6b",
        }.get(state, "#ddd")
        self.status_label.setStyleSheet(
            f"color: {color}; background-color: rgba(0,0,0,160); "
            "padding: 8px 12px; border-radius: 4px; font-size: 14px;"
        )
        self.status_label.setText(f"[{state}] {message}")
        self.status_label.adjustSize()
        self._reposition_overlays()
        if state in ("connecting", "waiting", "error") and not self._showing_pixmap:
            self.image_label.setText("")

    def _render(self):
        if self._pix.isNull():
            return
        self.image_label.setPixmap(
            self._pix.scaled(
                self.image_label.size(),
                QtCore.Qt.KeepAspectRatio,
                QtCore.Qt.SmoothTransformation,
            )
        )

    def _check_idle(self):
        if self._state == "streaming" and self._last_frame_at and time.time() - self._last_frame_at > 4.0:
            self.on_status("error", "No frames for 4s — sender may have stopped")

    def _reposition_overlays(self):
        margin = 12
        self.status_label.move(margin, margin)
        self.hint_label.move(margin, margin + self.status_label.height() + 6)
        self.image_label.setGeometry(0, 0, self.width(), self.height())
        self.size_grip.move(self.width() - self.size_grip.width(), self.height() - self.size_grip.height())

    def _center_on_screen(self):
        screen = QtWidgets.QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(geo.center() - self.rect().center())

    def _edge_at(self, pos: QtCore.QPoint) -> int:
        e = 0
        if pos.x() <= RESIZE_BORDER:
            e |= 1
        if pos.x() >= self.width() - RESIZE_BORDER:
            e |= 2
        if pos.y() <= RESIZE_BORDER:
            e |= 4
        if pos.y() >= self.height() - RESIZE_BORDER:
            e |= 8
        return e

    def _cursor_for_edge(self, edge: int):
        if edge == 1 or edge == 2:
            return QtCore.Qt.SizeHorCursor
        if edge == 4 or edge == 8:
            return QtCore.Qt.SizeVerCursor
        if edge == (1 | 4) or edge == (2 | 8):
            return QtCore.Qt.SizeFDiagCursor
        if edge == (2 | 4) or edge == (1 | 8):
            return QtCore.Qt.SizeBDiagCursor
        return QtCore.Qt.ArrowCursor

    def mouseMoveEvent(self, e: QtGui.QMouseEvent):
        if self.isFullScreen():
            self.unsetCursor()
            return super().mouseMoveEvent(e)
        if self._resize_edge and (e.buttons() & QtCore.Qt.LeftButton):
            self._do_resize(e.globalPos())
            return
        if self._drag_pos is not None and (e.buttons() & QtCore.Qt.LeftButton):
            self.move(e.globalPos() - self._drag_pos)
            return
        edge = self._edge_at(e.pos())
        self.setCursor(self._cursor_for_edge(edge))
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e: QtGui.QMouseEvent):
        if e.button() != QtCore.Qt.LeftButton or self.isFullScreen():
            return super().mousePressEvent(e)
        edge = self._edge_at(e.pos())
        if edge:
            self._resize_edge = edge
            self._resize_start_geom = self.geometry()
            self._resize_start_global = e.globalPos()
        else:
            self._drag_pos = e.globalPos() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent):
        self._drag_pos = None
        self._resize_edge = 0
        self._resize_start_geom = None
        self._resize_start_global = None
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e: QtGui.QMouseEvent):
        if e.button() == QtCore.Qt.LeftButton:
            self._toggle_fullscreen()
        super().mouseDoubleClickEvent(e)

    def _do_resize(self, global_pos: QtCore.QPoint):
        if self._resize_start_geom is None or self._resize_start_global is None:
            return
        delta = global_pos - self._resize_start_global
        g = QtCore.QRect(self._resize_start_geom)
        min_w = self.minimumWidth()
        min_h = self.minimumHeight()
        if self._resize_edge & 1:
            new_left = g.left() + delta.x()
            if g.right() - new_left + 1 < min_w:
                new_left = g.right() - min_w + 1
            g.setLeft(new_left)
        if self._resize_edge & 2:
            new_right = g.right() + delta.x()
            if new_right - g.left() + 1 < min_w:
                new_right = g.left() + min_w - 1
            g.setRight(new_right)
        if self._resize_edge & 4:
            new_top = g.top() + delta.y()
            if g.bottom() - new_top + 1 < min_h:
                new_top = g.bottom() - min_h + 1
            g.setTop(new_top)
        if self._resize_edge & 8:
            new_bottom = g.bottom() + delta.y()
            if new_bottom - g.top() + 1 < min_h:
                new_bottom = g.top() + min_h - 1
            g.setBottom(new_bottom)
        self.setGeometry(g)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def resizeEvent(self, e):
        self._reposition_overlays()
        self._render()
        super().resizeEvent(e)

    def keyPressEvent(self, e: QtGui.QKeyEvent):
        if e.key() == QtCore.Qt.Key_Escape:
            self.close()
        elif e.key() == QtCore.Qt.Key_F1:
            QtWidgets.QMessageBox.information(
                self,
                "Screen Mirror",
                f"URL: {self._url}\nState: {self._state}\n\n"
                "Esc: quit\nF1: info\nF11 / double-click: toggle fullscreen\n"
                "Drag inside: move window\nDrag edges/corners: resize",
            )
        elif e.key() == QtCore.Qt.Key_F11:
            self._toggle_fullscreen()

    def closeEvent(self, e):
        self.thread.stop()
        self.thread.wait(2000)
        e.accept()


def prompt_host(default: str = "") -> str:
    text, ok = QtWidgets.QInputDialog.getText(
        None,
        "Screen Mirror",
        f"Enter sender IP or host[:port]\n(default port {DEFAULT_PORT}):",
        QtWidgets.QLineEdit.Normal,
        default,
    )
    if not ok:
        return ""
    return text.strip()


def build_url(host: str, port: int) -> str:
    if not host.startswith("http"):
        if ":" in host:
            return f"http://{host}/stream"
        return f"http://{host}:{port}/stream"
    return host


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("host", nargs="?", help="Sender IP or host[:port]")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    host = args.host or prompt_host()
    if not host:
        return 0
    url = build_url(host, args.port)

    viewer = Viewer(url)
    viewer.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
