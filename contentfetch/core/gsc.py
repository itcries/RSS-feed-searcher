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
    """Access token from a service-account key or a saved Google sign-in (authorized_user)."""
    import json

    path = Path(credentials_file).expanduser()
    if not path.is_file():
        raise GscError(f"Key file not found: {path}")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import credentials as user_creds
        from google.oauth2 import service_account

        kind = json.loads(path.read_text()).get("type")
        if kind == "authorized_user":
            creds: Any = user_creds.Credentials.from_authorized_user_file(str(path), [SCOPE])
        else:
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


# --------------------------------------------------------------------------- Google sign-in
# For when Search Console won't accept the service account: the user signs in with their own
# Google account once and allows read-only access. Only the refresh token is kept (in a file
# with access for the user only, path in .env); the password never passes through the app.

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"


def read_client(client_file: str) -> dict[str, str]:
    """client_id / client_secret from the OAuth client JSON downloaded from Google Cloud."""
    import json

    try:
        data = json.loads(Path(client_file).expanduser().read_text())
    except Exception:
        raise GscError("Couldn't read the OAuth client file.") from None
    c = data.get("web") or data.get("installed") or {}
    if not c.get("client_id") or not c.get("client_secret"):
        raise GscError("This isn't an OAuth client file (Credentials → OAuth client ID → JSON).")
    return {"client_id": c["client_id"], "client_secret": c["client_secret"]}


def sign_in_url(client: dict[str, str], redirect_uri: str, state: str) -> str:
    from urllib.parse import urlencode

    return AUTH_URL + "?" + urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect_uri,
        "response_type": "code", "scope": SCOPE, "access_type": "offline",
        "prompt": "consent", "state": state, "include_granted_scopes": "true",
    })  # fmt: skip


def finish_sign_in(client: dict[str, str], code: str, redirect_uri: str, dest: Path,
                   http: httpx.Client | None = None) -> None:  # fmt: skip
    """Exchange the code from Google's redirect for a refresh token and save it to ``dest``."""
    import json

    http = http or httpx.Client(timeout=30)
    r = http.post(TOKEN_URL, data={
        "code": code, "client_id": client["client_id"], "client_secret": client["client_secret"],
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    })  # fmt: skip
    if r.status_code != 200:
        try:
            msg = r.json().get("error_description") or r.json().get("error") or ""
        except ValueError:
            msg = ""
        raise GscError(f"Google sign-in failed: {msg[:200]}")
    refresh = r.json().get("refresh_token")
    if not refresh:
        raise GscError("Google didn't return a long-term token. Sign in again.")
    dest.write_text(json.dumps({
        "type": "authorized_user", "client_id": client["client_id"],
        "client_secret": client["client_secret"], "refresh_token": refresh,
    }))  # fmt: skip
    dest.chmod(0o600)
