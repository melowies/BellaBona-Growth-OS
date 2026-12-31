"""Fingerprints of a text: exact hash, SimHash for almost equal pages, and the numbers in it."""

from __future__ import annotations

import hashlib
import re
from collections import Counter

NEAR_MIN_CHARS = 500  # shorter texts are too alike by chance
NEAR_DISTANCE = 3
_WORD = re.compile(r"\w+")
_NUMBER = re.compile(r"\d+")


def content_hash(text: str, structured_data: str | None = None) -> str:
    """SHA-256 of the normalised text and the stored markup excerpt."""
    return hashlib.sha256(f"{text}\0{structured_data or ''}".encode("utf-8")).hexdigest()


def simhash(text: str) -> int:
    """64-bit SimHash over word triples."""
    words = _WORD.findall(text.lower())
    triples = Counter(" ".join(words[i:i + 3]) for i in range(max(1, len(words) - 2)))
    weights = [0] * 64
    for triple, count in triples.items():
        value = int.from_bytes(hashlib.blake2b(triple.encode("utf-8"), digest_size=8).digest(), "big")
        for bit in range(64):
            weights[bit] += count if value >> bit & 1 else -count
    return sum(1 << bit for bit, weight in enumerate(weights) if weight > 0)


def is_near_duplicate(a: int, b: int) -> bool:
    return (a ^ b).bit_count() <= NEAR_DISTANCE


def numbers_in(text: str) -> Counter[str]:
    return Counter(_NUMBER.findall(text))
