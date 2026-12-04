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
from droidlatch.scrcpy import LiveControlClosed

TOKEN = "synthetic-session"
CSRF = "synthetic-csrf"
DEVICE = SimpleNamespace(id="fixture", label="测试手机", transport="legacy")


def test(video, image):
    operations, starts, ended = [], [], {}
    resume_frames = threading.Event()
    # Three MP4 fragments (0.5 s each), then an unchanged picture for several seconds.
    index = -1
    for _ in range(4):
        index = video.index(b"moof", index + 1)
    idle_split = index - 4

    class Control:
        video_available = enabled = True
        fail = reject_once = False

        @contextmanager
        def video(self, device, permitted, *, owner, view, profile, kbps):
            starts.append((view, profile, kbps))
            ended[view] = threading.Event()
            yield iter(()) if self.fail else self.tone(view, profile == "custom" and kbps == "100")

        def video_lease_action(self, ident, owner, view, *, stop=False):
            if view not in ended or ended[view].is_set():
                return False
            if stop:
                ended[view].set()
                stopped.set()
            return True

        def video_input(self, device, owner, view, operation, args):
            if self.reject_once:
                self.reject_once = False
                raise LiveControlClosed("synthetic disconnect")
            operations.append((operation, dict(args)))
            return {"ok": True}

        def screen(self, device):
            return image

        def tone(self, view, hold_frames):
            split = idle_split if hold_frames else len(video)
            for i in range(0, split, 3200):
                yield video[i:min(i + 3200, split)]
            if hold_frames:
                resume_frames.wait(15)
                if not ended[view].is_set():
                    for i in range(split, len(video), 3200):
                        yield video[i:i + 3200]
            ended[view].wait(22)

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
                with page.expect_response(lambda r: "/control/video/presence?" in r.url) as presence:
                    toggle.click()
                assert presence.value.ok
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
                page.evaluate("""() => {
                    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
                page.wait_for_timeout(500)
                assert not stopped.is_set(), "background visibility released the viewer"
                page.evaluate("""() => {
                    delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
                toggle.click()
                assert stopped.wait(3), "stop did not release the stream"
                quality = page.locator("[data-video-quality]")
                quality.select_option("low")
                toggle.click()

                def playing():
                    page.wait_for_function("() => document.querySelector('[data-phone-mode]').textContent.includes('实时 ·')",
                                           timeout=10000)

                def touch():
                    xy = screen.bounding_box()
                    with page.expect_response(lambda r: "/control/input" in r.url) as response:
                        page.touchscreen.tap(xy["x"] + xy["width"] / 2, xy["y"] + xy["height"] / 2)
                    return response.value

                playing()
                assert starts[-1][1] == "low"
                assert touch().ok
                # Keep the last decoded frame interactive even if the player stops advancing.
                screen.evaluate("(video) => video.pause()")
                assert touch().ok
                old = starts[-1][0]
                quality.select_option("high")
                playing()
                assert starts[-1][1] == "high" and starts[-1][0] != old
                assert ended[old].is_set(), "changing profile left its old lease open"
                assert touch().ok
                sent = len(operations)
                svc.control.reject_once = True
                with page.expect_request(lambda r: "/control/video?" in r.url, timeout=10000):
                    assert touch().status == 409
                playing()
                assert starts[-1][1] == "high"
                assert len(operations) == sent, "disconnected touch was replayed"
                pos = screen.evaluate("(video) => video.currentTime")
                assert touch().ok
                page.wait_for_function("(pos) => document.querySelector('video').currentTime > pos + 0.25",
                                       arg=pos, timeout=5000)
                quality.select_option("custom")
                page.locator("[data-video-bitrate]").fill("0.01")
                page.locator("[data-apply-bitrate]").click()
                playing()
                assert starts[-1][1:] == ("custom", "10"), starts
                assert touch().ok
                toggle.click()
                quality.select_option("custom")
                page.locator("[data-video-bitrate]").fill("0.10")
                page.locator("[data-apply-bitrate]").click()
                toggle.click()
                playing()
                idle_view = starts[-1][0]
                assert starts[-1][1:] == ("custom", "100")
                screen.evaluate("""video => new Promise(resolve => {
                    if (video.currentTime >= 1.4) return resolve();
                    video.addEventListener('waiting', resolve, {once:true});
                    setTimeout(resolve, 2300);
                })""")
                assert touch().ok
                page.wait_for_timeout(3100)
                assert starts[-1][0] == idle_view, "a successful touch on a static frame restarted the stream"
                assert touch().ok
                page.wait_for_timeout(3100)
                assert starts[-1][0] == idle_view, "a second successful touch restarted the stream"
                resume_frames.set()
                page.wait_for_function("() => document.querySelector('video').currentTime > 1.75", timeout=5000)
                assert starts[-1][0] == idle_view and not ended[idle_view].is_set()
                toggle.click()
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
            resume_frames.set()
            for ev in ended.values():
                ev.set()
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
