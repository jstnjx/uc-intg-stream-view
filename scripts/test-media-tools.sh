#!/usr/bin/env bash
# Verify input/decoder/filter parity and real transcoding on the staged binaries.
set -euo pipefail
ffmpeg="$1"; ffprobe="$2"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
"$ffmpeg" -version
"$ffprobe" -version
"$ffmpeg" -hide_banner -decoders > "$work/decoders"
"$ffmpeg" -hide_banner -protocols > "$work/protocols"
"$ffmpeg" -hide_banner -demuxers > "$work/demuxers"
"$ffmpeg" -hide_banner -filters > "$work/filters"
for codec in h264 hevc mjpeg libdav1d vp8 vp9 mpeg2video mpeg4 h264_v4l2m2m hevc_v4l2m2m; do
  grep -Eq "^[[:space:]]*[VAS][^[:space:]]*[[:space:]]+$codec[[:space:]]" "$work/decoders"
done
for protocol in http https tcp tls udp rtp crypto; do
  grep -Eq "^[[:space:]]+$protocol$" "$work/protocols"
done
for format in rtsp hls mpegts mpjpeg; do
  grep -Eq "^[[:space:]]*D[[:space:]]+$format[[:space:]]" "$work/demuxers"
done
for filter in fps scale; do
  grep -Eq "[[:space:]]+$filter[[:space:]]" "$work/filters"
done
# The existing wheel is only a build/test dependency. Use it to generate
# compressed input fixtures; it must not be copied into the package.
fixture_encoder="$(python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')"
for pair in 'libx264:h264' 'libx265:hevc' 'libaom-av1:av1' 'libvpx:vp8' 'libvpx-vp9:vp9' 'mpeg2video:mpeg2video' 'mpeg4:mpeg4' 'mjpeg:mjpeg'; do
  encoder="${pair%:*}"; codec="${pair#*:}"
  # Matroska accepts all these codecs; MJPEG requires full-range pixels.
  pix_fmt=yuv420p
  [[ "$codec" != mjpeg ]] || pix_fmt=yuvj420p
  "$fixture_encoder" -hide_banner -loglevel error -f lavfi -i testsrc=size=320x240:rate=15 \
    -frames:v 8 -pix_fmt "$pix_fmt" -threads 1 -c:v "$encoder" -y "$work/$codec.mkv"
  "$ffprobe" -v error -select_streams v:0 -show_entries stream=codec_name,width,height -of json "$work/$codec.mkv" \
    | python -c 'import json,sys; s=json.load(sys.stdin)["streams"][0]; assert (s["codec_name"],s["width"],s["height"]) == (sys.argv[1],320,240)' "$codec"
  "$ffmpeg" -hide_banner -loglevel error -i "$work/$codec.mkv" -an \
    -vf "fps=5,scale='min(160,iw)':-2" -q:v 3 -f image2pipe -vcodec mjpeg "$work/$codec.jpgs"
  "$ffprobe" -v error -f mjpeg -select_streams v:0 -show_entries stream=width,height -of json "$work/$codec.jpgs" \
    | python -c 'import json,sys; s=json.load(sys.stdin)["streams"][0]; assert (s["width"],s["height"]) == (160,120)'
done
echo "Media toolchain codec, protocol and JPEG transcoding checks passed."
