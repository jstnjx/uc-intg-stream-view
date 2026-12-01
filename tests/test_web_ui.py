import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
WEB = ROOT / "web"


def test_ui_uses_local_uc_style_assets():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    js = (WEB / "admin.js").read_text(encoding="utf-8")
    css = (WEB / "styles.css").read_text(encoding="utf-8")
    markup = html + "\n" + js

    for required in (
        "navbar",
        "button--primary",
        "form-item--textfield",
        "list-row",
        "modal__wrapper",
        "status",
        "badge",
    ):
        assert required in markup

    assert 'font-family: "Poppins"' in css
    assert 'font-family: "Space Mono"' in css
    assert 'font-family: "Font Awesome 6 Free"' in css


def test_ui_has_no_external_asset_dependencies_or_raw_colours():
    combined = "\n".join(
        (WEB / name).read_text(encoding="utf-8")
        for name in ("admin.html", "viewer.html", "admin.js", "styles.css")
    )
    assert not re.search(
        r"https?://(fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|use\.fontawesome\.com|kit\.fontawesome\.com)",
        combined,
    )
    assert not re.search(
        r"(?<![\w&#-])#[0-9a-fA-F]{3,6}(?![0-9a-fA-F\w-])",
        (WEB / "styles.css").read_text(encoding="utf-8"),
    )


def test_ui_fonts_and_licenses_are_bundled():
    font_dir = WEB / "assets" / "fonts"
    for name in (
        "poppins-v20-latin-ext_latin-300.woff2",
        "poppins-v20-latin-ext_latin-regular.woff2",
        "poppins-latin-ext_latin-medium.woff2",
        "space-mono-v11-latin-ext_latin-regular.woff2",
        "fa-solid-900.woff2",
        "LICENSES.md",
        "FONTAWESOME-LICENSE.txt",
    ):
        assert (font_dir / name).is_file()


def test_editor_uses_concise_labels_and_protocol_specific_options():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    js = (WEB / "admin.js").read_text(encoding="utf-8")
    css = (WEB / "styles.css").read_text(encoding="utf-8")
    assert 'Image fit' in html and 'Canvas fit' not in html
    assert 'name="area"' not in html
    assert 'id="streamNameHelp">Display name</p>' in html
    assert 'decoded by the integration backend' not in html
    for protocol in ("rtsp", "rtsps", "http", "https", "udp", "tcp"):
        assert f'<option value="{protocol}">' in html
    assert re.search(r'<div[^>]*data-rtsp-only[^>]*>.*?id="rtspTransport"', html)
    assert "protocolSelect.value === 'rtsp' || protocolSelect.value === 'rtsps'" in js
    assert "source_url: sourceAddress()" in js
    assert "body.source_url = sourceAddress()" in js
    assert "[data-rtsp-only][hidden]" in css


def test_styleguide_spacing_and_one_primary_per_view():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    css = (WEB / "styles.css").read_text(encoding="utf-8")
    main = html.split("<main", 1)[1].split("</main>", 1)[0]
    assert main.count("button--primary") == 1
    assert ".sv-stream-section" in css and 'class="sv-stream-section"' in main
    assert ".sv-form-status:empty" in css
    assert "gap: var(--uc-space-10)" in css
    assert ".select-extra > .form-item__description { grid-column: 1 / -1" in css
    assert ".sv-core-body" in css and 'id="coreDialog"' in html


def test_mjpeg_processing_option_replaces_beta():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    js = (WEB / "admin.js").read_text(encoding="utf-8")
    assert 'name="source_mode"' in html and 'value="mjpeg"' in html
    assert 'name="playback_mode"' not in html and 'data-beta-only' not in html
    assert 'data-transcode-only' in html and 'data-mjpeg-only' in html
    assert 'recommendation.mjpeg_passthrough' in js


def test_core_setup_and_simplified_ui():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    js = (WEB / "admin.js").read_text(encoding="utf-8")
    assert 'id="corePin" name="pin" type="password"' in html
    assert "/api/core/connect" in js and "/api/core/status" in js
    assert "add-entity" in js
    assert "Hardware diagnostics" not in html and "hostPerformance" not in html + js
    assert "Host CPU" not in js and "Driver CPU" not in js
    assert "output FPS" in js


def test_settings_are_in_top_right_modal():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    js = (WEB / "admin.js").read_text(encoding="utf-8")
    css = (WEB / "styles.css").read_text(encoding="utf-8")
    header = html.split("<header", 1)[1].split("</header>", 1)[0]
    main = html.split("<main", 1)[1].split("</main>", 1)[0]
    settings = html.split('<dialog id="settingsDialog"', 1)[1].split("</dialog>", 1)[0]
    assert 'id="openSettings"' in header and "&#xf013;" in header
    assert 'aria-label="Settings"' in header
    for field in ("coreState", "connectCore", "publicBase", "saveSettings"):
        assert f'id="{field}"' in settings
        assert f'id="{field}"' not in main
    assert 'id="coreNotice"' in main
    assert 'API key configured' not in js
    assert 'New streams are added automatically.' not in js
    assert 'settingsForm.onsubmit' in js and 'settingsDialog.showModal()' in js
    assert 'openCore();' in js and 'returnToSettings' in js
    assert ".sv-settings-divider" in css


def test_rgb_only_background_and_external_streaming_setting():
    html = (WEB / "admin.html").read_text(encoding="utf-8")
    js = (WEB / "admin.js").read_text(encoding="utf-8")
    assert 'name="background_color" type="color"' in html
    assert 'id="backgroundMode"' not in html
    assert 'value="transparent"' not in html
    assert 'id="continuousStreaming"' in html
    assert 'continuous_streaming: continuousStreaming.value' in js
