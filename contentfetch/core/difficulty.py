"""Keyword difficulty (0–100), estimated from the current top 10 results (no paid data).

Paid tools count backlinks. Without them we look at who ranks now:

* **Site strength** — official sites (laws, courts, ministries), Wikipedia and big national
  media are very hard to outrank; legal portals hard; ordinary sites medium; forums, social
  networks and Q&A easy (Google shows them when nothing better exists).
* **Targeting** — the share of top results whose title has most (≥ 75 %) of the keyword's words.
  Many exact titles = competitors already optimised for it.

difficulty = 100 × (0.65 × average site strength + 0.35 × targeting).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from contentfetch.core.rank.text import tokenize
from contentfetch.core.urls import domain_matches, domain_of

OFFICIAL = [
    "gov.ua", "zakon.rada.gov.ua", "rada.gov.ua", "court.gov.ua", "reyestr.court.gov.ua",
    "supreme.court.gov.ua", "mil.gov.ua", "mod.gov.ua", "kmu.gov.ua", "diia.gov.ua",
    "wikipedia.org",
]  # fmt: skip
BIG_MEDIA = [
    "tsn.ua", "unian.ua", "unian.net", "liga.net", "pravda.com.ua", "epravda.com.ua",
    "rbc.ua", "obozrevatel.com", "censor.net", "nv.ua", "24tv.ua", "segodnya.ua",
    "suspilne.media", "hromadske.ua", "zn.ua", "lb.ua", "focus.ua", "glavcom.ua",
    "unn.com.ua", "ukrinform.ua", "radiosvoboda.org", "bbc.com", "kp.ua", "fakty.ua",
    "korrespondent.net", "ua.korrespondent.net", "slovoidilo.ua", "minfin.com.ua",
]  # fmt: skip
LEGAL_PORTALS = [
    "ligazakon.net", "ligazakon.ua", "sud.ua", "protocol.ua", "yur-gazeta.com", "uba.ua",
    "zakon.help", "pravo.ua", "jurliga.ligazakon.net", "everlegal.ua", "uteka.ua",
    "buhgalter911.com", "ips.ligazakon.net", "kodeksy.com.ua", "zakononline.com.ua",
    "opendatabot.ua", "dovidka.biz.ua", "ukrlegal.com.ua",
]  # fmt: skip
WEAK = [
    "facebook.com", "t.me", "telegram.me", "instagram.com", "youtube.com", "tiktok.com",
    "reddit.com", "quora.com", "x.com", "twitter.com", "pinterest.com", "forum",
]  # fmt: skip

STRENGTH = {
    "official": 1.0,
    "big media": 0.85,
    "legal portal": 0.7,
    "site": 0.4,
    "forum/social": 0.15,
}


def site_tier(url: str) -> str:
    host = domain_of(url)
    if domain_matches(url, OFFICIAL) or host.endswith(".gov.ua"):
        return "official"
    if domain_matches(url, BIG_MEDIA):
        return "big media"
    if domain_matches(url, LEGAL_PORTALS):
        return "legal portal"
    if domain_matches(url, [w for w in WEAK if "." in w]) or "forum" in host or "/forum" in url:
        return "forum/social"
    return "site"


@dataclass
class Difficulty:
    keyword: str
    score: float  # 0–100
    label: str  # easy / medium / hard / very hard
    strength: float  # 0–1 average site strength of the top results
    targeting: float  # 0–1 share of titles containing every keyword word
    results: int
    top: list[dict[str, str]] = field(default_factory=list)  # [{"domain", "tier", "title"}]
    error: str = ""


def label_for(score: float) -> str:
    if score < 30:
        return "easy"
    if score < 50:
        return "medium"
    if score < 70:
        return "hard"
    return "very hard"


def estimate(keyword: str, results: list[dict[str, str]]) -> Difficulty:
    """Difficulty from search results (``{"url", "title"}``, best first)."""
    top = results[:10]
    if not top:
        return Difficulty(keyword, 0.0, "unknown", 0.0, 0.0, 0, error="no results")
    words = {w for w in tokenize(keyword, drop_stopwords=True) if len(w) > 1}
    tiers = [site_tier(r["url"]) for r in top]
    strength = sum(STRENGTH[t] for t in tiers) / len(top)
    # A title "targets" the keyword when it has at least 75 % of its words.
    targeted = sum(
        1
        for r in top
        if words and len(words & set(tokenize(r.get("title", "")))) >= 0.75 * len(words)
    )
    targeting = targeted / len(top)
    # Fewer than 10 results means a thin topic: easier.
    fill = len(top) / 10
    score = round(100 * (0.65 * strength + 0.35 * targeting) * (0.6 + 0.4 * fill), 1)
    return Difficulty(
        keyword=keyword,
        score=score,
        label=label_for(score),
        strength=round(strength, 2),
        targeting=round(targeting, 2),
        results=len(top),
        top=[
            {"domain": domain_of(r["url"]), "tier": t, "title": r.get("title", "")}
            for r, t in zip(top, tiers, strict=True)
        ],
    )


async def check(
    keywords: list[tuple[str, str]],
    base_url: str,
    *,
    concurrency: int = 2,
    delay: float = 1.0,
    client: httpx.AsyncClient | None = None,
    progress: Callable[[int, int], Any] | None = None,
) -> list[Difficulty]:
    """Difficulty for ``[(keyword, language)]`` via SearXNG (one search each, polite pace)."""
    own = client is None
    client = client or httpx.AsyncClient()
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def one(kw: str, lang: str) -> Difficulty:
        nonlocal done
        async with sem:
            try:
                r = await client.get(
                    base_url.rstrip("/") + "/search",
                    params={"q": kw, "format": "json", "language": f"{lang}-UA", "pageno": 1},
                    timeout=30,
                )
                r.raise_for_status()
                data = r.json()
                results = [
                    {"url": x["url"], "title": x.get("title") or ""}
                    for x in data.get("results", [])
                    if x.get("url")
                ]
                if not results and data.get("unresponsive_engines"):
                    d = Difficulty(kw, 0.0, "unknown", 0.0, 0.0, 0,
                                   error="search engines are rate-limiting; try again later")  # fmt: skip
                else:
                    d = estimate(kw, results)
            except (httpx.HTTPError, ValueError) as e:
                d = Difficulty(kw, 0.0, "unknown", 0.0, 0.0, 0, error=type(e).__name__)
            finally:
                await asyncio.sleep(delay)
        done += 1
        if progress:
            progress(done, len(keywords))
        return d

    try:
        return list(await asyncio.gather(*(one(k, lang) for k, lang in keywords)))
    finally:
        if own:
            await client.aclose()


def opportunity(popularity: float, difficulty: float) -> float:
    """High when people search for it a lot and the competition is weak (0–100)."""
    return round(popularity * (100 - difficulty) / 100, 1)


# --------------------------------------------------------------------------- background check
# The Keyword Research page starts this so difficulty fills in by itself while the user works.
# One thread per research run; results are saved to the run after every chunk, so the table
# fills in gradually and nothing is lost if the app stops.

_bg: dict[int, dict[str, Any]] = {}
_bg_lock = threading.Lock()


def background_status(run_id: int) -> dict[str, Any] | None:
    """{"done", "total", "running", "error"} for this run, or None if never started here."""
    with _bg_lock:
        st = _bg.get(run_id)
        return dict(st) if st else None


def apply_results(rows: list[dict[str, Any]], results: list[Difficulty]) -> list[dict[str, Any]]:
    """Keyword rows with the difficulty of the checked ones filled in (errors are skipped)."""
    by_kw = {d.keyword: d for d in results if not d.error}
    out = []
    for r in rows:
        d = by_kw.get(r["keyword"])
        if d is not None:
            r = {**r, "difficulty": d.score, "kd_label": d.label,
                 "opportunity": opportunity(r.get("popularity") or 0, d.score),
                 "kd_strength": d.strength, "kd_targeting": d.targeting, "kd_top": d.top}  # fmt: skip
        out.append(r)
    return out


# One check at a time for the whole app: parallel runs make search engines block us sooner.
_one_at_a_time = threading.Lock()
BACKOFF = (30.0, 90.0, 180.0)  # seconds to wait when the search engines rate-limit us
RETRY_AFTER = 120.0  # the page restarts an interrupted check after this many seconds


def should_restart(run_id: int) -> bool:
    """True when an earlier check of this run stopped (e.g. rate limit) long enough ago."""
    st = background_status(run_id)
    return bool(st and not st["running"] and st["error"] and st["error"] != "no results"
                and time.monotonic() - st.get("finished", 0.0) >= RETRY_AFTER)  # fmt: skip


def start_background(engine: Any, run_id: int, keywords: list[tuple[str, str]], base_url: str,
                     chunk: int = 10, backoff: tuple[float, ...] = BACKOFF) -> bool:  # fmt: skip
    """Check ``[(keyword, language)]`` in a background thread. False if one is running.

    When a whole chunk fails (the engines rate-limit us) it waits and retries the chunk,
    longer each time; after the last wait it stops, and the page restarts it later.
    """
    from sqlmodel import Session

    from contentfetch.db.models import KeywordResearch

    with _bg_lock:
        if _bg.get(run_id, {}).get("running") or not keywords:
            return False
        _bg[run_id] = {"done": 0, "total": len(keywords), "running": True, "error": "",
                       "waiting": "", "finished": 0.0}  # fmt: skip

    def status(**kw: Any) -> None:
        with _bg_lock:
            _bg[run_id].update(kw)

    def save(results: list[Difficulty]) -> bool:
        with Session(engine) as s:
            run = s.get(KeywordResearch, run_id)
            if run is None:
                return False
            run.keywords = apply_results(list(run.keywords), results)
            s.add(run)
            s.commit()
        return True

    def work() -> None:
        try:
            if not _one_at_a_time.acquire(blocking=False):
                status(waiting="another check is running")
                _one_at_a_time.acquire()
            status(waiting="", error="")
            try:
                for i in range(0, len(keywords), chunk):
                    part = keywords[i : i + chunk]
                    for wait in (*backoff, None):
                        results = asyncio.run(check(part, base_url))
                        if not save(results):
                            return
                        failed = [(d.keyword, lang) for d, (_, lang) in zip(results, part,
                                                                           strict=True) if d.error]  # fmt: skip
                        if len(failed) < len(part):  # at least some worked: go on
                            if failed:
                                status(error=next(d.error for d in results if d.error))
                            break
                        if wait is None:  # still blocked after the last wait: stop for now
                            status(error=next(d.error for d in results if d.error))
                            return
                        status(
                            waiting=f"search engines are rate-limiting; retrying in {wait:.0f} s"
                        )
                        time.sleep(wait)
                        status(waiting="")
                        part = failed
                    status(done=_bg[run_id]["done"] + len(keywords[i : i + chunk]))
            finally:
                _one_at_a_time.release()
        except Exception as e:  # never let a background error break the page
            status(error=type(e).__name__)
        finally:
            status(running=False, waiting="", finished=time.monotonic())

    threading.Thread(target=work, name=f"difficulty-{run_id}", daemon=True).start()
    return True
