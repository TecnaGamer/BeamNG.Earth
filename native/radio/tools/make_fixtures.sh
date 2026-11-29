#!/bin/sh
# Generate all S4 media from local synthetic tones. No input files are needed.
set -eu
cd "$(dirname "$0")/../tests/fixtures"
tone() {
    input=$1
    shift
    /usr/bin/ffmpeg -nostdin -hide_banner -loglevel error -y -filter_threads 1 \
        -f lavfi -i "$input" -threads 1 -fflags +bitexact -flags:a +bitexact \
        -map_metadata -1 "$@"
}
tone 'sine=frequency=440:sample_rate=44100:duration=1.6' \
    -c:a libmp3lame -b:a 64k -write_xing 0 -id3v2_version 0 tone.mp3
tone 'sine=frequency=440:sample_rate=22050:duration=1.6' \
    -c:a aac -profile:a aac_low -b:a 40k -f adts tone.aac
tone 'aevalsrc=0.12*sin(2*PI*440*t)|0.12*sin(2*PI*880*t):s=48000:d=1.6' \
    -c:a libvorbis -q:a 1 -serial_offset 1 tone.ogg
tone 'sine=frequency=440:sample_rate=16000:duration=1.6' \
    -c:a flac -metadata_header_padding 0 tone.flac
for file in tone.mp3 tone.aac tone.ogg tone.flac; do
    test "$(wc -c < "$file")" -le 20000
done
