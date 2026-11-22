"""URL normalization, tracking-parameter removal and domain helpers."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

_TRACKING_EXACT = {
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "igshid", "mc_cid",
    "mc_eid", "_hsenc", "_hsmi", "mkt_tok", "ref_src", "ref_url", "spm", "scid", "vero_id",
    "oly_anon_id", "oly_enc_id", "rb_clickid", "s_cid", "cmpid", "share", "ncid", "sr_share",
    "_ga", "_gl", "trk", "trkCampaign", "si", "feature",
}  # fmt: skip
_TRACKING_PREFIXES = ("utm_", "pk_", "mtm_", "hsa_", "itm_", "at_")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_INDEX_RE = re.compile(r"/(index|default)\.(html?|php|aspx?)$", re.I)


def is_tracking_param(name: str) -> bool:
    n = name.lower()
    return n in _TRACKING_EXACT or n.startswith(_TRACKING_PREFIXES)


def clean_url(url: str) -> str:
    """Return a fetchable URL with tracking params and fragment removed.

    Keeps ``www.`` and the scheme so the request goes where the link pointed.
    """
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        host = host.encode("idna").decode("ascii") if host else host
    except UnicodeError:
        pass
    port = parts.port
    netloc = host if port is None or port == _DEFAULT_PORTS.get(scheme) else f"{host}:{port}"
    path = quote(unquote(parts.path or "/"), safe="/%:@!$&'()*+,;=-._~")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not is_tracking_param(k)
    ]
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


def normalize_url(url: str) -> str:
    """Dedupe key: scheme-less, ``www.``-less, sorted query, no trailing slash/index file.

    Two URLs with the same key are treated as the same page.
    """
    parts = urlsplit(clean_url(url))
    host = parts.netloc
    if host.startswith("www."):
        host = host[4:]
    path = _INDEX_RE.sub("/", parts.path)
    if len(path) > 1:
        path = path.rstrip("/")
    query = sorted(parse_qsl(parts.query, keep_blank_values=True))
    q = urlencode(query)
    return f"{host}{path}" + (f"?{q}" if q else "")


def domain_of(url: str) -> str:
    """Registrable-ish host without ``www.`` (e.g. ``blog.example.com``)."""
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def domain_matches(url_or_host: str, domains: list[str]) -> bool:
    """True if the URL's host equals or is a subdomain of any domain in ``domains``."""
    host = (
        domain_of(url_or_host) if "/" in url_or_host else url_or_host.lower().removeprefix("www.")
    )
    for d in domains:
        d = d.strip().lower().removeprefix("www.")
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


def parse_domain_list(text: str) -> list[str]:
    """Parse a user-entered list of domains (commas/newlines/spaces; URLs allowed)."""
    out: list[str] = []
    for raw in re.split(r"[\s,;]+", text or ""):
        raw = raw.strip()
        if not raw:
            continue
        host = domain_of(raw if "//" in raw else f"https://{raw}")
        if host and host not in out:
            out.append(host)
    return out
