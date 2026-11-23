"""Originality check: how much of a draft repeats word-for-word phrases from its sources (no AI).

Each 8-word phrase of the draft is looked up in each source. The share of draft words
covered by matching phrases is the overlap. Ordinary short phrases never reach 8 words,
so a high overlap means copied or barely changed sentences.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_TOKEN_RE = re.compile(r"[^\W_]+(?:['’ʼ][^\W_]+)*", re.UNICODE)
N = 8


@dataclass
class SourceOverlap:
    n: int
    title: str
    url: str
    percent: float


@dataclass
class OriginalityReport:
    words: int
    max_percent: float  # highest overlap with a single source
    total_percent: float  # overlap with all sources together
    verdict: str  # "ok" | "review" | "too_close"
    per_source: list[SourceOverlap] = field(default_factory=list)
    passages: list[str] = field(default_factory=list)  # longest copied runs, draft wording

    def to_dict(self) -> dict[str, object]:
        return {
            "words": self.words,
            "max_percent": self.max_percent,
            "total_percent": self.total_percent,
            "verdict": self.verdict,
            "per_source": [vars(s) for s in self.per_source],
            "passages": self.passages,
        }


def _tokens(text: str) -> list[tuple[str, str]]:
    """(normalized, original) word pairs; markdown syntax and punctuation dropped."""
    text = re.sub(r"\]\([^)]*\)", "]", text)  # link targets
    return [(m.group(0).lower().replace("’", "'").replace("ʼ", "'"), m.group(0))
            for m in _TOKEN_RE.finditer(text)]  # fmt: skip


def _shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + N]) for i in range(len(words) - N + 1)}


def check_originality(
    draft: str, sources: list[tuple[int, str, str, str]], limit_percent: float = 8.0
) -> OriginalityReport:
    """``sources``: (n, title, url, text). ``limit_percent``: max overlap with one source."""
    toks = _tokens(draft)
    words = [t[0] for t in toks]
    total = len(words)
    covered_any = [False] * total
    per: list[SourceOverlap] = []
    for n, title, url, text in sources:
        sh = _shingles([t[0] for t in _tokens(text)])
        covered = [False] * total
        for i in range(total - N + 1):
            if tuple(words[i : i + N]) in sh:
                for j in range(i, i + N):
                    covered[j] = True
                    covered_any[j] = True
        pct = round(100 * sum(covered) / total, 1) if total else 0.0
        per.append(SourceOverlap(n=n, title=title, url=url, percent=pct))
    runs: list[tuple[int, int]] = []
    i = 0
    while i < total:
        if covered_any[i]:
            j = i
            while j < total and covered_any[j]:
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1
    runs.sort(key=lambda r: r[0] - r[1])
    passages = [" ".join(t[1] for t in toks[a:b]) for a, b in runs[:8]]
    max_pct = max((s.percent for s in per), default=0.0)
    total_pct = round(100 * sum(covered_any) / total, 1) if total else 0.0
    if max_pct <= limit_percent and total_pct <= limit_percent * 1.5:
        verdict = "ok"
    elif max_pct <= limit_percent * 2:
        verdict = "review"
    else:
        verdict = "too_close"
    per.sort(key=lambda s: -s.percent)
    return OriginalityReport(total, max_pct, total_pct, verdict, per, passages)
