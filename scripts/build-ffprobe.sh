#!/usr/bin/env bash
# Build only the source-analysis tool. Keep the proven playback FFmpeg unchanged.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/build/ffprobe"
mkdir -p "$out"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
revision=3a0867c2bfda4a4d4309ca1a8cbdc6175e67f587 # FFmpeg n7.1.5
git -C "$work" init -q
git -C "$work" fetch --depth=1 https://github.com/FFmpeg/FFmpeg.git "$revision"
git -C "$work" checkout -q --detach FETCH_HEAD
test "$(git -C "$work" rev-parse HEAD)" = "$revision"
cd "$work"
# Link OpenSSL statically so the Remote does not require a system libssl ABI.
ssl_dir="$(mktemp -d "$work/ssl.XXXXXX")"
libdir="$(pkg-config --variable=libdir openssl)"
ln -s "$libdir/libssl.a" "$ssl_dir/libssl.a"
ln -s "$libdir/libcrypto.a" "$ssl_dir/libcrypto.a"
test -f "$ssl_dir/libssl.a" && test -f "$ssl_dir/libcrypto.a"
./configure --disable-programs --enable-ffprobe --disable-doc --disable-debug \
  --disable-autodetect --disable-everything --enable-small --disable-asm \
  --enable-network --enable-openssl --pkg-config-flags=--static \
  --extra-ldflags="-L$ssl_dir" \
  --enable-protocol=http,https,tcp,tls,udp,rtp,crypto,httpproxy,file,pipe \
  --enable-demuxer=rtsp,sdp,rtp,hls,mpegts,mpegtsraw,mov,matroska,flv,avi,h264,hevc,mjpeg,mpjpeg,mpegvideo,ivf,asf,webm_dash_manifest \
  --enable-parser=h264,hevc,av1,vp8,vp9,mpeg4video,mpegvideo,mjpeg,aac,aac_latm,opus,ac3 \
  --enable-decoder=h264,hevc,av1,vp8,vp9,mpeg4,mpeg2video,mjpeg,aac,opus,mp3,ac3
make -j"${FFPROBE_BUILD_JOBS:-4}" ffprobe
install -m755 ffprobe "$out/ffprobe"
cp COPYING.LGPLv2.1 "$out/FFprobe-LGPL.txt"
# The OpenSSL exception/license and exact source revision accompany the build.
if test -f /usr/share/doc/libssl-dev/copyright; then cp /usr/share/doc/libssl-dev/copyright "$out/OpenSSL-license.txt"; fi
printf 'FFmpeg source: https://github.com/FFmpeg/FFmpeg/tree/%s\nBuild recipe: scripts/build-ffprobe.sh\n' "$revision" > "$out/FFprobe-source.txt"
"$out/ffprobe" -version
if ldd "$out/ffprobe" | grep -E 'lib(ssl|crypto)\.so'; then
  echo "ffprobe unexpectedly depends on shared OpenSSL" >&2
  exit 1
fi
