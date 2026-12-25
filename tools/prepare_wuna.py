"""Prepare the desktop edition of the local WhiteSun rig, leaving the source intact."""

import hashlib
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "assets" / "Wuna" / "Wuna.moc3"
ORIGINAL = "55b9ba549dcddf078293021449e0d1492e4e0014c31a4b2f29218e97afec014b"


def prepare(source: Path):
    if source.resolve() == DEST.resolve():
        raise ValueError("Choose the original WhiteSun model as input.")
    data = bytearray(source.read_bytes())
    if hashlib.sha256(data).hexdigest() != ORIGINAL:
        raise ValueError("Unexpected rig. The layer map belongs to WhiteSun only.")
    # Cubism 5.0. Leave mesh bindings, texture maps and draw order in place.
    slots = struct.unpack_from("<152I", data, 64)
    for index in range(164, 187):  # backplate, scattered glass, picture frame and sky
        start = struct.unpack_from("<i", data, slots[35] + 4 * index)[0]
        count = struct.unpack_from("<i", data, slots[36] + 4 * index)[0]
        pos = slots[68] + 4 * start
        data[pos : pos + 4 * count] = bytes(4 * count)
    DEST.write_bytes(data)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
