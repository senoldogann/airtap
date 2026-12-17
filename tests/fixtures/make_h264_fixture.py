"""Writes tests/fixtures/h264_testsrc.bin: 12 synthetic H.264 frames in the `stream-h264` packet format.

The real stream would carry the screen, which must never land in the repository, so the WebKit
decode test plays ffmpeg's test pattern instead: High profile, no B-frames (as the Mac's encoder),
400x260 so that the coded size (272 rows) differs from the display size. Each packet is
`[u32 BE length][u8 kind][Annex B access unit]`, kind 1 for the keyframe. Run from the repo root:
`.venv/bin/python tests/fixtures/make_h264_fixture.py` (needs ffmpeg with libx264).
"""

from __future__ import annotations

import struct
import subprocess
from pathlib import Path

OUT = Path(__file__).with_name("h264_testsrc.bin")
AUD = b"\x00\x00\x00\x01\x09"


def nal_types(au: bytes) -> list[int]:
    types: list[int] = []
    i = 0
    while i + 3 < len(au):
        if au[i : i + 3] == b"\x00\x00\x01":
            types.append(au[i + 3] & 0x1F)
            i += 3
        else:
            i += 1
    return types


def main() -> None:
    raw = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=400x260:rate=30",
            "-frames:v",
            "12",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-bf",
            "0",
            "-g",
            "60",
            "-x264-params",
            "aud=1",
            "-f",
            "h264",
            "-",
        ],
        check=True,
        capture_output=True,
    ).stdout
    aus = [AUD + chunk for chunk in raw.split(AUD) if chunk]
    out = bytearray()
    for au in aus:
        kind = 1 if 5 in nal_types(au) else 0
        out += struct.pack(">I", len(au) + 1) + bytes([kind]) + au
    OUT.write_bytes(bytes(out))
    print(f"{OUT}: {len(aus)} access units, {len(out)} bytes")


if __name__ == "__main__":
    main()
