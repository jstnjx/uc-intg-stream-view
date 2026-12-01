import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import media_tools


def test_bundled_tool_resolution_and_library_isolation(monkeypatch, tmp_path):
    tools = tmp_path / "tools"
    libs = tools / "lib"
    libs.mkdir(parents=True)
    (libs / "libavcodec.so.61").touch()
    (tools / "ffmpeg").touch()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("UC_STREAM_VIEW_FFMPEG", raising=False)
    monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/frozen/python/libs")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/original/libs")
    assert media_tools.ffmpeg_path() == str(tools / "ffmpeg")
    assert media_tools.tool_env(str(tools / "ffmpeg"))["LD_LIBRARY_PATH"] == f"{libs}:/original/libs"
    assert media_tools.tool_env("/usr/bin/ls")["LD_LIBRARY_PATH"] == "/original/libs"
