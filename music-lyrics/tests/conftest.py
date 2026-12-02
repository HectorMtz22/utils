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
