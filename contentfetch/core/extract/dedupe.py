"""Near-duplicate detection with 64-bit SimHash over word 3-grams."""

from __future__ import annotations

import hashlib
import re

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _h64(s: str) -> int:
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big")


def simhash(text: str, shingle: int = 3) -> int:
    """64-bit SimHash of ``text``. Similar texts produce hashes with small Hamming distance."""
    words = [w.lower() for w in _WORD_RE.findall(text)]
    if not words:
        return 0
    if len(words) < shingle:
        grams = [" ".join(words)]
    else:
        grams = [" ".join(words[i : i + shingle]) for i in range(len(words) - shingle + 1)]
    v = [0] * 64
    for g in grams:
        h = _h64(g)
        for bit in range(64):
            v[bit] += 1 if (h >> bit) & 1 else -1
    out = 0
    for bit in range(64):
        if v[bit] > 0:
            out |= 1 << bit
    return out


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def to_hex(h: int) -> str:
    return f"{h:016x}"


def from_hex(s: str) -> int:
    return int(s, 16) if s else 0


def find_near_duplicates(items: list[tuple[int, int, int]], max_distance: int) -> dict[int, int]:
    """Group near-duplicates; keep the longest of each group.

    ``items`` = (id, simhash, word_count). Returns ``{duplicate_id: kept_id}``.
    """
    ordered = sorted(items, key=lambda t: (-t[2], t[0]))
    kept: list[tuple[int, int]] = []
    dupes: dict[int, int] = {}
    for item_id, h, _ in ordered:
        match = next((kid for kid, kh in kept if hamming(h, kh) <= max_distance), None)
        if match is None:
            kept.append((item_id, h))
        else:
            dupes[item_id] = match
    return dupes
