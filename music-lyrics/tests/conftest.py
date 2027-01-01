import struct

from mutagen.flac import FLAC


def make_flac(path, vendor="reference libFLAC 1.4.2 20221022", seconds=1, **tags):
    # Minimal FLAC: marker + STREAMINFO + empty VORBIS_COMMENT, no audio frames.
    rate = 44100
    packed = (rate << 44) | (1 << 41) | (15 << 36) | (seconds * rate)
    streaminfo = struct.pack(">HH", 4096, 4096) + bytes(6)  # block sizes, frame sizes
    streaminfo += struct.pack(">Q", packed) + bytes(16)  # rate/channels/bits/samples, md5
    comment = struct.pack("<II", 0, 0)
    data = b"fLaC"
    data += bytes([0]) + len(streaminfo).to_bytes(3, "big") + streaminfo
    data += bytes([0x84]) + len(comment).to_bytes(3, "big") + comment
    with open(path, "wb") as f:
        f.write(data)
    audio = FLAC(path)
    audio.tags.vendor = vendor
    for key, value in tags.items():
        audio[key] = value
    audio.save()
    return str(path)


EVIL = "x\x1b[31m\nFORGED"  # an escape sequence and a newline, for an untrusted name or tag


def assert_clean(out):
    """No control code reached the output, and no newline in a name started a line of its own."""
    assert "\x1b" not in out and "\x9b" not in out
    assert not [line for line in out.splitlines() if line.lstrip(" -").startswith("FORGED")]
