"""Extract a zero-tensor GGUF from an existing GGUF. Uses upstream gguf-py."""

import argparse
from pathlib import Path

from gguf import GGUFReader


def extract(source: Path, target: Path) -> None:
    reader = GGUFReader(source)
    # GGUFReader uses a read-only mmap. Only metadata bytes are read and written.
    fields = [field for field in reader.fields.values() if field.offset >= 24]
    sizes = [sum(part.nbytes for part in field.parts) for field in fields]
    end = max(field.offset + size for field, size in zip(fields, sizes, strict=True))
    if not 24 <= end <= 128 * 1024 * 1024:
        raise ValueError("GGUF metadata size is unsupported")
    with source.open("rb") as stream:
        header = bytearray(stream.read(end))
    if header[:8] != b"GGUF\x03\x00\x00\x00" or len(header) != end:
        raise ValueError("Expected a little-endian GGUF v3")
    # The exported vocabulary is a standalone GGUF, even when the source is sharded.
    kept = [(field, size) for field, size in zip(fields, sizes, strict=True) if not field.name.startswith("split.")]
    result = header[:8] + bytes(8) + len(kept).to_bytes(8, "little")
    for field, size in kept:
        result.extend(header[field.offset:field.offset + size])
    with target.open("xb") as stream:
        stream.write(result)
        stream.write(bytes(-len(result) % reader.alignment))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    extract(args.source, args.target)
