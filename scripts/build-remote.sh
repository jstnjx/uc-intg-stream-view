#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(uname -m)" != aarch64 ]]; then
  echo "Run this script inside the Unfolded Circle ARM64 PyInstaller image." >&2
  exit 1
fi
export PATH="$HOME/.local/bin:$PATH"
python -m pip install --user -r requirements.txt -r test-requirements.txt
# Build before regression tests so the actual packaged playback tools are exercised.
bash scripts/build-media-tools.sh
export UC_STREAM_VIEW_FFMPEG="$PWD/build/media-tools/ffmpeg"
export UC_STREAM_VIEW_FFPROBE="$PWD/build/media-tools/ffprobe"
python -m pytest -q
python -m PyInstaller --clean --noconfirm --onedir --name driver --strip \
  --collect-all ucapi --collect-submodules zeroconf --exclude-module imageio_ffmpeg \
  --copy-metadata ucapi \
  --add-data 'driver.json:.' --add-data 'web:web' src/driver.py
# Add the toolchain after freezing; avoid PyInstaller collecting duplicate ELF aliases.
cp -a build/media-tools dist/driver/_internal/tools
unset UC_STREAM_VIEW_FFMPEG UC_STREAM_VIEW_FFPROBE

version="$(python -c 'import json; print(json.load(open("driver.json"))["version"])')"
mkdir -p artifacts
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
cp driver.json "$stage/driver.json"
mv dist/driver "$stage/bin"
test -x "$stage/bin/driver"
test -f "$stage/bin/_internal/driver.json"
test -f "$stage/bin/_internal/web/admin.html"
test -f "$stage/bin/_internal/web/viewer.js"
readelf -h "$stage/bin/driver" | grep -q AArch64

# Validate the actual packaged toolchain (not the development wheel).
tools="$stage/bin/_internal/tools"
ffmpeg="$tools/ffmpeg"
ffprobe="$tools/ffprobe"
for tool in "$ffmpeg" "$ffprobe"; do
  test -x "$tool"
  readelf -h "$tool" | grep -q AArch64
done
LD_LIBRARY_PATH="$tools/lib" bash scripts/test-media-tools.sh "$ffmpeg" "$ffprobe"
# Verify that the frozen program actually starts and serves its bundled UI.
python - "$stage" <<'PY'
import json, os, pathlib, socket, subprocess, sys, tempfile, time, urllib.request
stage = pathlib.Path(sys.argv[1])
with tempfile.TemporaryDirectory() as config:
    env = dict(os.environ, UC_CONFIG_HOME=config,
               UC_INTEGRATION_HTTP_PORT="9001", UC_STREAM_VIEW_HTTP_PORT="19312",
               UC_STREAM_VIEW_ADMIN_TOKEN="smoke-test-only")
    proc = subprocess.Popen([str(stage / "bin" / "driver")], env=env, cwd=config)
    try:
        for _ in range(60):
            if proc.poll() is not None:
                raise SystemExit(f"Frozen driver exited: {proc.returncode}")
            try:
                headers = {"Authorization": "Bearer smoke-test-only"}
                with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:19312/api/core/status", headers=headers), timeout=2) as response:
                    assert json.load(response)["configured"] is False
                with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:19312/api/streams", headers=headers), timeout=2) as response:
                    assert response.status == 200
                with urllib.request.urlopen("http://127.0.0.1:19312/", timeout=2) as response:
                    assert response.status == 200 and response.read()
                with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:19312/api/hardware", headers=headers), timeout=40) as response:
                    report = json.load(response)
                    assert response.status == 200 and "host" in report and "ffmpeg" in report
                with socket.create_connection(("127.0.0.1", 9001), timeout=2):
                    pass
                break
            except OSError:
                time.sleep(1)
        else:
            raise SystemExit("Frozen driver failed HTTP smoke test")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
PY

archive="uc-intg-stream-view-${version}-aarch64.tar.gz"
tar -C "$stage" -cf - driver.json bin | gzip -9 > "artifacts/$archive"
du -ah "$stage/bin" | sort -hr | head -25 || true
printf "Archive bytes: %s\n" "$(wc -c < "artifacts/$archive")"
# Enforce the Remote's 100 MB upload ceiling (decimal, conservative).
test "$(wc -c < "artifacts/$archive")" -le 100000000
(cd artifacts && sha256sum "$archive" > "$archive.sha256")
echo "Created artifacts/$archive"
