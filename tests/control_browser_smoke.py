"""Real control page + CSP in Chromium, with synthetic media only.

Run with: python -m tests.control_browser_smoke
Requires FFmpeg and Python Playwright with Chromium (or Microsoft Edge).
"""
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace

from playwright.sync_api import sync_playwright, Error
from droidlatch.web import Web

TOKEN = "synthetic-session"
CSRF = "synthetic-csrf"
DEVICE = SimpleNamespace(id="fixture", label="测试手机", transport="legacy")


def test(video, image):
    operations = []

    class Control:
        video_available = enabled = True
        fail = False

        @contextmanager
        def video(self, device, permitted, *, owner, view):
            yield iter(()) if self.fail else iter(self.chunks)

        def video_lease_action(self, ident, owner, view, *, stop=False):
            if stop:
                stopped.set()
            return True

        def video_input(self, device, owner, view, operation, args):
            operations.append((operation, dict(args)))
            return {"ok": True}

        def screen(self, device):
            return image

        def tone(self):
            for i in range(0, len(video), 3200):
                yield video[i:i + 3200]
            stopped.wait(8)

        @property
        def chunks(self):
            return self.tone()

    stopped = threading.Event()
    sessions = SimpleNamespace(get=lambda key: CSRF if key == TOKEN else "", allow=lambda *_: True)
    svc = SimpleNamespace(c=SimpleNamespace(port=0, allow_insecure_public_http=False, insecure_local=True,
                                           control=None, origin=""),
                          control=Control(), sessions=sessions, fault=False,
                          paused_devices=set(), devices={DEVICE.id: DEVICE},
                          available_devices=lambda: {DEVICE.id: DEVICE})
    with Web(svc) as web:
        svc.c.origin = f"http://127.0.0.1:{web.server_address[1]}"
        t = threading.Thread(target=web.serve_forever, daemon=True)
        t.start()
        try:
            with sync_playwright() as p:
                try:
                    browser = p.chromium.launch()
                except Error:
                    browser = p.chromium.launch(channel="msedge")
                page = browser.new_page(viewport={"width": 375, "height": 760}, is_mobile=True, has_touch=True)
                page.context.add_cookies([{"name": "dl_session", "value": TOKEN, "url": svc.c.origin}])
                page.add_init_script("""(() => {
                    const nativePlay = HTMLMediaElement.prototype.play;
                    let first = true;
                    HTMLMediaElement.prototype.play = function () {
                        if (first) { first = false; return Promise.reject(new DOMException('blocked', 'NotAllowedError')); }
                        return nativePlay.call(this);
                    };
                })();""")
                console = []
                bad = []
                page.on("console", lambda msg: console.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: bad.append(str(err)))
                page.on("request", lambda req: bad.append("implicit stream start")
                        if "/control/video?" in req.url and not started.is_set() else None)
                started = threading.Event()
                res = page.goto(svc.c.origin + "/control?device=fixture")
                assert "media-src 'self' blob:" in res.headers["content-security-policy"]
                assert "media-src" not in page.request.get(svc.c.origin + "/healthz").headers["content-security-policy"]
                assert "camera=(), microphone=()" in res.headers["permissions-policy"]
                toggle = page.locator("[data-toggle-video]")
                assert toggle.bounding_box()["y"] < 430
                started.set()
                toggle.click()
                page.locator("[data-resume-video]").click(timeout=10000)
                page.wait_for_function("""() => {
                    const video = document.querySelector('video');
                    return !video.hidden && video.currentTime > 0.2 && video.muted;
                }""", timeout=12000)
                screen = page.locator("[data-live-video]")
                frame = screen.bounding_box()
                assert not screen.evaluate("(element) => element.controls")
                with page.expect_response(lambda r: "/control/input" in r.url and r.request.method == "POST") as tapped:
                    page.touchscreen.tap(frame["x"] + frame["width"] / 2, frame["y"] + frame["height"] / 2)
                assert tapped.value.ok
                op, args = operations[-1]
                assert op == "live-tap" and 78 <= int(args["x"]) <= 82 and 118 <= int(args["y"]) <= 122, args
                page.locator("[data-phone-input]").wait_for(state="visible")
                assert not bad, bad
                assert not any("Content Security Policy" in msg for msg in console), console
                toggle.click()
                assert stopped.wait(3), "stop did not release the stream"
                svc.control.fail = True
                toggle.click()
                page.wait_for_function("""() => {
                    const img = document.querySelector('[data-phone-image]');
                    return !img.hidden && img.naturalWidth > 0 &&
                        document.querySelector('[data-phone-status]').textContent.includes('已切换到截图');
                }""", timeout=8000)
                assert not bad, bad
                browser.close()
        finally:
            stopped.set()
            web.shutdown()
            t.join(3)


def main():
    with tempfile.TemporaryDirectory() as temp:
        video, image = Path(temp) / "sample.mp4", Path(temp) / "sample.png"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=160x240:rate=20", "-t", "5", "-c:v", "libx264", "-g", "10",
                        "-movflags", "+empty_moov+default_base_moof+frag_keyframe", str(video)], check=True)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video),
                        "-frames:v", "1", "-threads", "1", str(image)], check=True)
        test(video.read_bytes(), image.read_bytes())
    print("CONTROL_BROWSER_PLAYBACK_STOP_AND_FALLBACK_OK")


if __name__ == "__main__":
    main()
