"""Find bundled FFmpeg tools and isolate their shared libraries from PyInstaller."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def bundled_tools() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "tools"


def ffmpeg_path() -> str:
    override = os.getenv("UC_STREAM_VIEW_FFMPEG") or os.getenv("IMAGEIO_FFMPEG_EXE")
    if override:
        return override
    bundled = bundled_tools() / "ffmpeg"
    if bundled.is_file():
        return str(bundled)
    if getattr(sys, "frozen", False):
        raise RuntimeError("Bundled FFmpeg is missing")
    # Development installs can still use the imageio wheel or a system binary.
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        executable = shutil.which("ffmpeg")
        if executable:
            return executable
        raise RuntimeError("FFmpeg is not installed") from None


def tool_env(executable: str) -> dict[str, str]:
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        # Do not let PyInstaller's Python extension libraries shadow libav/SSL.
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    tool = Path(executable)
    if tool.name in {"ffmpeg", "ffprobe"}:
        libs = tool.resolve().parent / "lib"
        if libs.is_dir() and any(libs.glob("libavcodec.so.*")):
            old = env.get("LD_LIBRARY_PATH")
            env["LD_LIBRARY_PATH"] = str(libs) + (os.pathsep + old if old else "")
    return env
