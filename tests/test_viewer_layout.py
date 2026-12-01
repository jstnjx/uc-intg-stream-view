"""Optional real-browser layout regression (requires playwright and Chromium)."""
import io
import base64
import json
import shutil
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
Image = pytest.importorskip("PIL.Image")
CHROMIUM = shutil.which("chromium") or shutil.which("chromium-browser")
pytestmark = pytest.mark.skipif(not CHROMIUM, reason="Chromium is not installed")
WEB = Path(__file__).parents[1] / "web"


def test_native_and_canvas_fit_inside_embedded_widget():
    # Use two source aspect ratios and two widget aspect ratios to check both axes.
    background = (18, 52, 86)
    jpeg_cache = {}
    for size in [(640, 360), (360, 640)]:
        image = Image.new("RGB", size, (230, 15, 15))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=95)
        jpeg_cache[size] = buf.getvalue()
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for renderer in ("native", "canvas"):
                for viewport, source in [((240, 400), (640, 360)), ((400, 240), (360, 640))]:
                    w, h = viewport
                    for fit in ("contain", "cover", "stretch"):
                        page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
                        jpeg = base64.b64encode(jpeg_cache[source]).decode()
                        config = {"name": "Test", "source_mode": "mjpeg", "fit": fit, "background_color": "#123456", "native_active": True}
                        # Isolate the actual viewer JS/CSS from HTTP. Multipart
                        # transport has a separate Python integration test.
                        html = (WEB / "viewer.html").read_text().replace('<link rel="stylesheet" href="/styles.css">', '<style>' + (WEB / "tokens.css").read_text() + (WEB / "styles.css").read_text() + '</style>')
                        shim = f"""<script>
                        const fixtureConfig = {json.dumps(config)};
                        const fixtureJPEG = '{jpeg}';
                        let delivered = false;
                        window.fetch = async (url) => {{
                          if (url.includes('/config')) return new Response(JSON.stringify(fixtureConfig));
                          if (delivered) return new Promise(() => {{}});
                          delivered = true;
                          return new Response(Uint8Array.from(atob(fixtureJPEG), c => c.charCodeAt(0)), {{headers: {{'X-Frame-Sequence': '1', 'Content-Type': 'image/jpeg'}}}});
                        }};
                        const native = document.querySelector('#native-frame');
                        if ({json.dumps(renderer)} === 'canvas') native.remove();
                        else {{
                          const descriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
                          Object.defineProperty(native, 'src', {{get: () => descriptor.get.call(native), set: () => descriptor.set.call(native, 'data:image/jpeg;base64,' + fixtureJPEG)}});
                        }}
                        </script>"""
                        html = html.replace('<script src="/viewer.js"></script>', shim + '<script>' + (WEB / "viewer.js").read_text() + '</script>')
                        page.set_content(html, wait_until="domcontentloaded")
                        if renderer == "native":
                            page.wait_for_function("document.querySelector('#native-frame').naturalWidth > 0 && !document.querySelector('#native-frame').hidden", timeout=5000)
                        else:
                            page.wait_for_function("document.querySelector('#frame').getContext('2d').getImageData(innerWidth/2,innerHeight/2,1,1).data[0] > 200", timeout=5000)
                        element = page.locator("#native-frame" if renderer == "native" else "#frame")
                        assert element.bounding_box() == {"x": 0, "y": 0, "width": w, "height": h}
                        shot = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
                        assert shot.getpixel((w // 2, h // 2))[0] > 200
                        points = [(2, h // 2), (w - 3, h // 2), (w // 2, 2), (w // 2, h - 3)]
                        expected = [background if fit == "contain" and ((i < 2) == (w > h)) else None for i in range(4)]
                        for pos, color in zip(points, expected):
                            actual = shot.getpixel(pos)
                            if color is not None:
                                assert actual == color, (renderer, fit, pos, actual)
                            else:
                                assert actual[0] > 200, (renderer, fit, pos, actual)
                        page.close()
        finally:
            browser.close()
