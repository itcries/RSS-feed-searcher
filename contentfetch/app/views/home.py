"""Home: what to do next, the workflow, key numbers and system health."""

from __future__ import annotations

import streamlit as st
from sqlmodel import Session, col, func, select

from contentfetch.app.state import engine
from contentfetch.app.ui import STATUS_LABEL, service_health
from contentfetch.config import get_config
from contentfetch.db.models import (
    Article,
    Draft,
    KeywordResearch,
    PlanItem,
    RankCheck,
    Search,
    TrackedKeyword,
)

cfg = get_config()
eng = engine()


def _count(model: type, *where: object) -> int:
    with Session(eng) as s:
        q = select(func.count()).select_from(model)
        for w in where:
            q = q.where(w)  # type: ignore[arg-type]
        return int(s.exec(q).one())


n_research = _count(KeywordResearch)
n_searches = _count(Search)
n_articles = _count(Article, col(Article.duplicate_of).is_(None))
n_drafts = _count(Draft)
n_published = _count(Draft, Draft.status == "published")
n_planned = _count(PlanItem, PlanItem.status == "planned")
n_plan = _count(PlanItem)
n_tracked = _count(TrackedKeyword, TrackedKeyword.active == True)  # noqa: E712
with Session(eng) as s:
    latest_pos: dict[int, int | None] = {}
    for c in s.exec(select(RankCheck).order_by(col(RankCheck.checked_at))).all():
        latest_pos[c.keyword_id] = c.position
n_top10 = sum(1 for p in latest_pos.values() if p is not None and p <= 10)

site = cfg.site.url.replace("https://", "").rstrip("/") or "your site"
st.title("ContentFetch")
st.caption(f"Research, write and grow content for {site}.")

# --------------------------------------------------------------------------- next step
if n_research == 0:
    nxt = (
        "Start with keyword research: find what people search for.",
        "views/keywords.py",
        "🔑 Keyword Research",
    )
elif n_plan == 0:
    nxt = ("Turn your keyword clusters into a content plan.", "views/plan.py", "📅 Content Plan")
elif n_planned and n_drafts == 0:
    nxt = ("Write your first article from the plan.", "views/plan.py", "📅 Content Plan")
elif _count(Draft, Draft.status == "draft"):
    nxt = (
        "Review your drafts: SEO checklist, corrections, Word download.",
        "views/drafts.py",
        "📝 Drafts",
    )
elif n_tracked == 0:
    nxt = (
        "Track positions of the keywords you've published for.",
        "views/ranks.py",
        "📈 Rank Tracking",
    )
else:
    nxt = ("Pick the next articles from the plan.", "views/plan.py", "📅 Content Plan")
with st.container(border=True):
    c1, c2 = st.columns([4, 1])
    c1.markdown(f"**👉 Next step:** {nxt[0]}")
    c2.page_link(nxt[1], label=nxt[2])

# --------------------------------------------------------------------------- workflow
st.subheader("Workflow")
cols = st.columns(3)
steps = [
    ("1 · Research", "Find the queries people type, check difficulty, then collect the best "
     "articles on the topic.",
     [("views/keywords.py", "🔑 Keyword Research"), ("views/new_search.py", "🔎 Find Sources"),
      ("views/results.py", "📊 Results")]),
    ("2 · Write", "Plan articles by cluster, write them with Claude chat or the API, review and "
     "download as Word.",
     [("views/plan.py", "📅 Content Plan"), ("views/write.py", "✍️ Write Article"),
      ("views/drafts.py", "📝 Drafts")]),
    ("3 · Grow", "Track positions weekly, find topics your competitors cover and you don't.",
     [("views/ranks.py", "📈 Rank Tracking"), ("views/competitors.py", "🥊 Site & Competitors")]),
]  # fmt: skip
for col_, (title, text, links) in zip(cols, steps, strict=True):
    with col_.container(border=True):
        st.markdown(f"#### {title}")
        st.caption(text)
        for page, label in links:
            st.page_link(page, label=label)

# --------------------------------------------------------------------------- numbers
st.subheader("At a glance")
m = st.columns(6)
m[0].metric("Keyword researches", n_research)
m[1].metric("Source searches", n_searches, help=f"{n_articles} articles extracted")
m[2].metric("Planned articles", n_planned, help=f"{n_plan} in the plan in total")
m[3].metric("Drafts", n_drafts, help=f"{n_published} marked published")
m[4].metric("Tracked keywords", n_tracked)
m[5].metric("In top 10", n_top10)

# --------------------------------------------------------------------------- health + recent
left, right = st.columns([1, 2])
with left.container(border=True):
    st.markdown("**System**")
    for name, (ok, note) in service_health().items():
        st.markdown(f"{'🟢' if ok else '🟠'} **{name}** · {note}")
    if not service_health()["Search engine"][0]:
        st.caption("Start Docker Desktop, then reload this page.")
with right.container(border=True):
    st.markdown("**Recent**")
    with Session(eng) as s:
        drafts = s.exec(select(Draft).order_by(col(Draft.id).desc()).limit(4)).all()
        searches = s.exec(select(Search).order_by(col(Search.id).desc()).limit(4)).all()
    for d in drafts:
        st.markdown(f"📝 #{d.id} · {d.title or d.keyword} · {d.status} · "
                    f"{d.created_at.astimezone():%d.%m %H:%M}")  # fmt: skip
    for sr in searches:
        st.markdown(f"🔎 #{sr.id} · {sr.primary_keyword} · "
                    f"{STATUS_LABEL.get(sr.status, sr.status)}")  # fmt: skip
    if not drafts and not searches:
        st.caption("Nothing yet.")
