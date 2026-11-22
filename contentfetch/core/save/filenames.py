"""macOS-safe file and folder names, with Ukrainian (KMU 2010) transliteration."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

# Official Ukrainian transliteration (Cabinet of Ministers resolution No. 55, 2010).
# Tuple = (word-initial form, other positions).
_UK: dict[str, tuple[str, str]] = {
    "а": ("a", "a"), "б": ("b", "b"), "в": ("v", "v"), "г": ("h", "h"), "ґ": ("g", "g"),
    "д": ("d", "d"), "е": ("e", "e"), "є": ("ye", "ie"), "ж": ("zh", "zh"), "з": ("z", "z"),
    "и": ("y", "y"), "і": ("i", "i"), "ї": ("yi", "i"), "й": ("y", "i"), "к": ("k", "k"),
    "л": ("l", "l"), "м": ("m", "m"), "н": ("n", "n"), "о": ("o", "o"), "п": ("p", "p"),
    "р": ("r", "r"), "с": ("s", "s"), "т": ("t", "t"), "у": ("u", "u"), "ф": ("f", "f"),
    "х": ("kh", "kh"), "ц": ("ts", "ts"), "ч": ("ch", "ch"), "ш": ("sh", "sh"),
    "щ": ("shch", "shch"), "ь": ("", ""), "ю": ("yu", "iu"), "я": ("ya", "ia"),
    # Russian / Belarusian letters that also appear in titles
    "ы": ("y", "y"), "э": ("e", "e"), "ё": ("yo", "io"), "ъ": ("", ""), "ў": ("u", "u"),
}  # fmt: skip
_APOSTROPHES = "'’ʼ`"


def transliterate(text: str) -> str:
    """Latin transliteration of Cyrillic text (other characters pass through)."""
    out: list[str] = []
    prev = ""
    for ch in text:
        low = ch.lower()
        if ch in _APOSTROPHES and prev and prev.lower() in _UK:
            continue  # "п'ять" -> "piat"
        if low in _UK:
            initial = not prev or not prev.isalpha()
            if low == "г" and prev.lower() == "з":
                rep = "gh"  # "зг" -> "zgh" per the standard
            else:
                rep = _UK[low][0 if initial else 1]
            out.append(rep.capitalize() if ch.isupper() and rep else rep)
        else:
            out.append(ch)
        prev = ch
    return "".join(out)


def slugify(text: str, max_length: int = 80, transliterate_cyrillic: bool = False) -> str:
    """Lowercase, hyphenated, filesystem-safe slug. Never empty, never contains ``/`` or ``:``.

    Cyrillic is kept by default (``як-заварити-каву``); with ``transliterate_cyrillic`` it
    becomes Latin (``yak-zavaryty-kavu``).
    """
    text = unicodedata.normalize("NFC", text or "")
    text = re.sub(r"(?<=\w)[" + _APOSTROPHES + r"](?=\w)", "", text)  # здоров'я → здоровя
    if transliterate_cyrillic:
        text = transliterate(text)
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
        text = re.sub(r"[^a-zA-Z0-9]+", "-", text)
    else:
        text = re.sub(r"[^\w]+", "-", text, flags=re.UNICODE).replace("_", "-")
    slug = re.sub(r"-{2,}", "-", text).strip("-").lower()
    if len(slug) > max_length:
        cut = slug[:max_length]
        slug = cut.rsplit("-", 1)[0] if "-" in cut[max_length // 2 :] else cut
        slug = slug.strip("-")
    # APFS limit is 255 UTF-8 bytes; keep well below it even for Cyrillic.
    while len(slug.encode("utf-8")) > 200:
        slug = slug[:-1]
    return slug or "untitled"


def unique_path(path: Path, on_conflict: str = "suffix") -> Path | None:
    """``path`` if free; else ``name-2.ext``, ``name-3.ext``... (``suffix``) or ``None`` (``skip``)."""
    if not path.exists():
        return path
    if on_conflict == "skip":
        return None
    stem, suffix = path.stem, path.suffix
    for i in range(2, 10_000):
        candidate = path.with_name(f"{stem}-{i}{suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"no free name for {path}")
