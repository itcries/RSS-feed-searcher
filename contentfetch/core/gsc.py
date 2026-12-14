"""Google Search Console: real clicks, impressions, positions and queries (read-only).

Access is a Google service account: its JSON key file stays on disk (path in .env as
GSC_CREDENTIALS_FILE) and its e-mail is added as a user of the Search Console property.
Nothing from the key is stored in the database or logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
API = "https://www.googleapis.com/webmasters/v3"
# Search Console data arrives with a delay of about 2–3 days.
LAG_DAYS = 3


class GscError(Exception):
    """Search Console isn't set up or answered with an error (message is safe to show)."""


@dataclass
class Totals:
    clicks: int = 0
    impressions: int = 0
    ctr: float = 0.0  # 0–1
    position: float = 0.0  # average; 0 = no data


def _token(credentials_file: str) -> str:
    path = Path(credentials_file).expanduser()
    if not path.is_file():
        raise GscError(f"Key file not found: {path}")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_file(str(path), scopes=[SCOPE])
        creds.refresh(Request())
    except Exception as e:  # don't echo the key or its contents
        raise GscError(f"Couldn't sign in with the key file ({type(e).__name__}).") from None
    return str(creds.token)


def service_email(credentials_file: str) -> str:
    """The service account's e-mail (to add as a user in Search Console)."""
    import json

    try:
        return str(json.loads(Path(credentials_file).expanduser().read_text())["client_email"])
    except Exception:
        return ""


class Gsc:
    def __init__(self, credentials_file: str, prop: str, client: httpx.Client | None = None):
        if not credentials_file:
            raise GscError("Search Console isn't connected (no key file in .env).")
        if not prop:
            raise GscError("Search Console property isn't set (Settings → Search Console).")
        self.prop = prop
        self._file = credentials_file
        self._client = client or httpx.Client(timeout=30)
        self._tok = ""

    def _headers(self) -> dict[str, str]:
        if not self._tok:
            self._tok = _token(self._file)
        return {"Authorization": f"Bearer {self._tok}"}

    def _check(self, r: httpx.Response) -> Any:
        if r.status_code == 403:
            raise GscError(
                "No access to this property: add the service account's e-mail as a user in "
                "Search Console (Settings → Users and permissions)."
            )
        if r.status_code >= 400:
            msg = ""
            try:
                msg = r.json().get("error", {}).get("message", "")
            except ValueError:
                pass
            raise GscError(f"Search Console error {r.status_code}: {msg[:200]}")
        return r.json()

    def sites(self) -> list[str]:
        """Properties this key can read."""
        r = self._client.get(f"{API}/sites", headers=self._headers())
        return [s["siteUrl"] for s in self._check(r).get("siteEntry", [])]

    def query(self, start: date, end: date, dimensions: list[str] | None = None,
              page: str = "", row_limit: int = 1000) -> list[dict[str, Any]]:  # fmt: skip
        body: dict[str, Any] = {
            "startDate": start.isoformat(), "endDate": end.isoformat(),
            "dimensions": dimensions or [], "rowLimit": row_limit, "dataState": "all",
        }  # fmt: skip
        if page:
            body["dimensionFilterGroups"] = [
                {"filters": [{"dimension": "page", "operator": "equals", "expression": page}]}
            ]
        r = self._client.post(
            f"{API}/sites/{quote(self.prop, safe='')}/searchAnalytics/query",
            headers=self._headers(), json=body,
        )  # fmt: skip
        return list(self._check(r).get("rows", []))

    def totals(self, start: date, end: date, page: str = "") -> Totals:
        rows = self.query(start, end, page=page)
        if not rows:
            return Totals()
        r = rows[0]
        return Totals(int(r["clicks"]), int(r["impressions"]), float(r["ctr"]),
                      round(float(r["position"]), 1))  # fmt: skip

    def page_queries(self, page: str, days: int = 90, limit: int = 30) -> list[dict[str, Any]]:
        """Queries a page already shows for: [{"query", "clicks", "impressions", "position"}]."""
        end = date.today() - timedelta(days=LAG_DAYS)
        rows = self.query(end - timedelta(days=days), end, ["query"], page=page, row_limit=limit)
        return [{"query": r["keys"][0], "clicks": int(r["clicks"]),
                 "impressions": int(r["impressions"]), "position": round(r["position"], 1)}
                for r in rows]  # fmt: skip

    def pages_change(self, days: int = 28, limit: int = 500) -> list[dict[str, Any]]:
        """Each page: clicks/impressions/position now vs the previous period (to find drops)."""
        end = date.today() - timedelta(days=LAG_DAYS)
        mid = end - timedelta(days=days)
        now = {r["keys"][0]: r for r in self.query(mid + timedelta(days=1), end, ["page"],
                                                    row_limit=limit)}  # fmt: skip
        before = {r["keys"][0]: r for r in self.query(mid - timedelta(days=days - 1), mid,
                                                       ["page"], row_limit=limit)}  # fmt: skip
        out = []
        for url in set(now) | set(before):
            a, b = now.get(url, {}), before.get(url, {})
            out.append({
                "page": url, "clicks": int(a.get("clicks", 0)),
                "clicks_before": int(b.get("clicks", 0)),
                "impressions": int(a.get("impressions", 0)),
                "position": round(a.get("position", 0.0), 1),
                "position_before": round(b.get("position", 0.0), 1),
            })  # fmt: skip
        return sorted(out, key=lambda r: r["clicks"] - r["clicks_before"])


def performance_since(g: Gsc, page: str, published: date) -> Totals:
    """A published article's totals from its publication date until the latest data."""
    end = date.today() - timedelta(days=LAG_DAYS)
    if end < published:
        return Totals()
    return g.totals(published, end, page=page)
