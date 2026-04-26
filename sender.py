"""Screen Mirror sender. System tray controlled. Consent on first launch."""
import sys
import time
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tkinter as tk
from tkinter import messagebox

import mss
import cv2
import numpy as np
from PIL import Image, ImageDraw
import pystray

WIDTH, HEIGHT = 1280, 720
JPEG_QUALITY = 70
FPS = 6
PORT = 8765
BOUNDARY = "frame"

_latest_frame: bytes | None = None
_frame_lock = threading.Lock()
_streaming = False
_running = True
_server: ThreadingHTTPServer | None = None
_tray_icon: pystray.Icon | None = None


def get_local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def ask_consent(ip: str) -> bool:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    msg = (
        "Screen Mirror will stream this screen on your local network when you click Start "
        "from the system tray.\n\n"
        f"Stream URL: http://{ip}:{PORT}/stream\n"
        f"Resolution: {WIDTH}x{HEIGHT}    Frame rate: {FPS} fps\n"
        "No audio. View-only. Anyone on this LAN with the URL can view while streaming.\n\n"
        "Allow this app to capture your screen when you click Start?"
    )
    ok = messagebox.askyesno("Screen Mirror — Consent", msg)
    root.destroy()
    return bool(ok)


def show_info(title: str, msg: str) -> None:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    messagebox.showinfo(title, msg)
    root.destroy()


def capture_loop() -> None:
    global _latest_frame
    interval = 1.0 / FPS
    encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY]
    sct = mss.mss()
    try:
        while _running:
            if not _streaming:
                with _frame_lock:
                    _latest_frame = None
                time.sleep(0.1)
                continue
            t0 = time.time()
            try:
                mon = sct.monitors[1]
                shot = sct.grab(mon)
                frame = np.array(shot)
                frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
                if frame.shape[1] != WIDTH or frame.shape[0] != HEIGHT:
                    frame = cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
                ok, jpg = cv2.imencode(".jpg", frame, encode_params)
                if ok:
                    with _frame_lock:
                        _latest_frame = jpg.tobytes()
            except Exception:
                pass
            dt = time.time() - t0
            if dt < interval:
                time.sleep(interval - dt)
    finally:
        sct.close()


class MJPEGHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a, **k):
        return

    def do_GET(self):
        if self.path == "/":
            self._send_landing()
            return
        if self.path != "/stream":
            self.send_response(404)
            self.end_headers()
            return
        self._send_stream()

    def _send_landing(self):
        body = (
            b"<!doctype html><html><head><meta charset='utf-8'>"
            b"<title>Screen Mirror</title>"
            b"<style>html,body{margin:0;background:#000;height:100%}"
            b"img{display:block;width:100%;height:100vh;object-fit:contain}</style>"
            b"</head><body><img src='/stream' alt='stream'></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_stream(self):
        if not _streaming:
            self.send_response(503)
            self.send_header("Retry-After", "2")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            body = b"Stream not active. Click Start in the sender's tray icon."
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Age", "0")
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.end_headers()
        interval = 1.0 / FPS
        try:
            while _running and _streaming:
                with _frame_lock:
                    f = _latest_frame
                if f is None:
                    time.sleep(0.05)
                    continue
                self.wfile.write(f"--{BOUNDARY}\r\n".encode())
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(f)}\r\n\r\n".encode())
                self.wfile.write(f)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                time.sleep(interval)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def make_icon_image(active: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fg = (40, 200, 90, 255) if active else (180, 180, 180, 255)
    bg = (30, 30, 30, 255)
    d.rounded_rectangle((6, 10, size - 6, size - 18), radius=6, fill=bg, outline=fg, width=3)
    d.rectangle((size // 2 - 14, size - 18, size // 2 + 14, size - 14), fill=fg)
    d.rectangle((size // 2 - 20, size - 14, size // 2 + 20, size - 10), fill=fg)
    if active:
        d.ellipse((size // 2 - 7, 22, size // 2 + 7, 36), fill=fg)
    else:
        d.rectangle((size // 2 - 6, 22, size // 2 - 2, 36), fill=fg)
        d.rectangle((size // 2 + 2, 22, size // 2 + 6, 36), fill=fg)
    return img


def refresh_icon() -> None:
    if _tray_icon is None:
        return
    _tray_icon.icon = make_icon_image(_streaming)
    _tray_icon.title = f"Screen Mirror — {'streaming' if _streaming else 'stopped'}"


def on_start(icon, item):
    global _streaming
    _streaming = True
    refresh_icon()


def on_stop(icon, item):
    global _streaming
    _streaming = False
    refresh_icon()


def on_show_url(icon, item):
    ip = get_local_ip()
    show_info(
        "Screen Mirror — Stream Info",
        f"Stream URL: http://{ip}:{PORT}/stream\n"
        f"Browser:    http://{ip}:{PORT}/\n\n"
        f"Resolution: {WIDTH}x{HEIGHT}    FPS: {FPS}\n"
        f"Status:     {'streaming' if _streaming else 'stopped'}",
    )


def on_quit(icon, item):
    global _running, _streaming
    _streaming = False
    _running = False
    if _server is not None:
        threading.Thread(target=_server.shutdown, daemon=True).start()
    icon.stop()


def main() -> int:
    global _server, _tray_icon
    ip = get_local_ip()
    if not ask_consent(ip):
        return 0

    threading.Thread(target=capture_loop, daemon=True).start()

    _server = ThreadingHTTPServer(("0.0.0.0", PORT), MJPEGHandler)
    threading.Thread(target=_server.serve_forever, daemon=True).start()

    menu = pystray.Menu(
        pystray.MenuItem(
            lambda item: "Start streaming" if not _streaming else "● Streaming",
            on_start,
            enabled=lambda item: not _streaming,
            default=True,
        ),
        pystray.MenuItem(
            "Stop streaming",
            on_stop,
            enabled=lambda item: _streaming,
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Show stream URL...", on_show_url),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", on_quit),
    )
    _tray_icon = pystray.Icon(
        "screen_mirror",
        make_icon_image(False),
        "Screen Mirror — stopped",
        menu,
    )
    _tray_icon.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
