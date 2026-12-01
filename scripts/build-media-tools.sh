#!/usr/bin/env bash
# Build shared native FFmpeg + FFprobe. Keep native input support and ARM SIMD.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/build/media-tools"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
revision=3a0867c2bfda4a4d4309ca1a8cbdc6175e67f587 # FFmpeg n7.1.5
mkdir -p "$out/lib"
rm -f "$out/lib/"*.so.*
git -C "$work" init -q
git -C "$work" fetch --depth=1 https://github.com/FFmpeg/FFmpeg.git "$revision"
git -C "$work" checkout -q --detach FETCH_HEAD
test "$(git -C "$work" rev-parse HEAD)" = "$revision"
cd "$work"
# AV1's native FFmpeg decoder alone is not sufficient for portable software
# decoding. Keep optimized dav1d, statically linked into libavcodec.
dav1d_revision=c720f4d3556a01916324aea155555d3efba842e8 # dav1d 1.5.2
dav1d_src="$work/dav1d-src"
dav1d_prefix="$work/dav1d-prefix"
mkdir -p "$dav1d_src"
git -C "$dav1d_src" init -q
git -C "$dav1d_src" fetch --depth=1 https://github.com/videolan/dav1d.git "$dav1d_revision"
git -C "$dav1d_src" checkout -q --detach FETCH_HEAD
test "$(git -C "$dav1d_src" rev-parse HEAD)" = "$dav1d_revision"
if ! command -v meson >/dev/null || ! command -v ninja >/dev/null; then
  python -m pip install --user 'meson>=1.3,<2' 'ninja>=1.11,<2'
fi
meson setup "$work/dav1d-build" "$dav1d_src" --prefix="$dav1d_prefix" --libdir=lib \
  --buildtype=release --default-library=static -Db_staticpic=true \
  -Denable_tools=false -Denable_tests=false -Denable_asm=true -Dtrim_dsp=false
meson compile -C "$work/dav1d-build" -j "${FFMPEG_BUILD_JOBS:-${FFPROBE_BUILD_JOBS:-4}}"
meson install -C "$work/dav1d-build"
export PKG_CONFIG_PATH="$dav1d_prefix/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
# Avoid relying on the Remote's OpenSSL version. Only FFmpeg's own libraries
# are dynamically shared; libssl/libcrypto are statically linked into libavformat.
ssl_dir="$(mktemp -d "$work/ssl.XXXXXX")"
libdir="$(pkg-config --variable=libdir openssl)"
ln -s "$libdir/libssl.a" "$ssl_dir/libssl.a"
ln -s "$libdir/libcrypto.a" "$ssl_dir/libcrypto.a"
test -f "$ssl_dir/libssl.a" && test -f "$ssl_dir/libcrypto.a"
# Keep all built-in decoders, parsers, demuxers, protocols and filters. Remove
# unused encoders; keep JPEG plus test/diagnostic fixture encoders. Do not use
# --enable-small or --disable-asm (which can sacrifice optimized code paths).
./configure --disable-static --enable-shared --enable-pic \
  --disable-ffplay --disable-doc --disable-debug --disable-autodetect \
  --enable-network --enable-openssl --enable-zlib --enable-libdav1d --enable-v4l2-m2m --pkg-config-flags=--static \
  --extra-ldflags="-L$ssl_dir" \
  --disable-encoders --enable-encoder=mjpeg,mpeg4,mpeg2video,rawvideo,wrapped_avframe
make -j"${FFMPEG_BUILD_JOBS:-${FFPROBE_BUILD_JOBS:-4}}" ffmpeg ffprobe
install -m755 ffmpeg ffprobe "$out/"
# Copy each actual library once under its runtime SONAME, not all symlink aliases.
for dir in libavcodec libavformat libavutil libavfilter libavdevice libswscale libswresample libpostproc; do
  for lib in "$dir"/*.so.*; do
    [[ -f "$lib" && ! -L "$lib" ]] || continue
    soname="$(readelf -d "$lib" | sed -n 's/.*(SONAME).*\[\(.*\)\].*/\1/p')"
    [[ -n "$soname" ]]
    install -m755 "$lib" "$out/lib/$soname"
  done
done
strip --strip-unneeded "$out/ffmpeg" "$out/ffprobe" "$out/lib/"*.so.*
cp COPYING.LGPLv2.1 "$out/FFmpeg-LGPL.txt"
cp "$dav1d_src/COPYING" "$out/dav1d-license.txt"
if test -f /usr/share/doc/libssl-dev/copyright; then cp /usr/share/doc/libssl-dev/copyright "$out/OpenSSL-license.txt"; fi
printf 'FFmpeg source: https://github.com/FFmpeg/FFmpeg/tree/%s\ndav1d source: https://github.com/videolan/dav1d/tree/%s\nBuild recipe: scripts/build-media-tools.sh\n' "$revision" "$dav1d_revision" > "$out/FFmpeg-source.txt"
export LD_LIBRARY_PATH="$out/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
for tool in "$out/ffmpeg" "$out/ffprobe"; do
  "$tool" -version
  if ldd "$tool" | grep -E 'not found|lib(ssl|crypto|dav1d)\.so'; then
    echo "Missing runtime library or unexpected dynamic OpenSSL/dav1d dependency" >&2; exit 1
  fi
done
