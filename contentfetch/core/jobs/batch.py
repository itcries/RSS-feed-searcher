"""Batch mode: parse an uploaded keyword list and turn it into queued search jobs."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.core.jobs.queue import enqueue, set_job_status
from contentfetch.core.pipeline import create_search, set_status
from contentfetch.core.urls import parse_domain_list
from contentfetch.db.models import Batch, Job, JobStatus, Search, SearchStatus

DATE_FILTERS = {"any", "year", "month", "week"}
_YES = {"1", "yes", "true", "так", "да", "y"}


@dataclass
class BatchItem:
    primary: str
    secondary: list[str] = field(default_factory=list)
    overrides: dict[str, Any] = field(default_factory=dict)


def _split_list(value: str) -> list[str]:
    sep = ";" if ";" in value else ","
    return [v.strip() for v in value.split(sep) if v.strip()]


def parse_batch_file(filename: str, data: bytes) -> tuple[list[BatchItem], list[str]]:
    """Parse a TXT or CSV keyword list. Returns (items, line errors).

    TXT: one search per line, ``primary keyword | secondary 1, secondary 2``; ``#`` comments.
    CSV: header with ``primary`` (required) and optional ``secondary``, ``languages``
    (e.g. ``uk ru``), ``keyword_ru`` / ``keyword_uk`` / … (the keyword in that language),
    ``ukrainian_only``, ``region``, ``max_articles``, ``date_filter``, ``min_words``,
    ``include_domains``, ``blocked_domains``, ``queries`` (own search queries separated by
    ``;``) and ``only_queries``. A row with queries but no keyword uses only its queries.
    """
    text = data.decode("utf-8-sig", errors="replace")
    items: list[BatchItem] = []
    errors: list[str] = []
    if filename.lower().endswith(".csv"):
        try:
            dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        fields = {(f or "").strip().lower() for f in reader.fieldnames or []}
        if not fields & {"primary", "keyword", "queries"}:
            return [], ["CSV needs a 'primary' (or 'keyword') or a 'queries' column."]
        for n, raw in enumerate(reader, start=2):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            primary = row.get("primary") or row.get("keyword") or ""
            own = [q.strip() for q in re.split(r"[;\n]", row.get("queries", "")) if q.strip()]
            if not primary and own:
                primary = re.sub(r"^[a-z]{2}\s*:\s*", "", own[0], flags=re.I)
                row["only_queries"] = "yes"
            if not primary:
                if any(row.values()):
                    errors.append(f"line {n}: empty primary keyword, skipped")
                continue
            ov: dict[str, Any] = {}
            try:
                if row.get("languages"):
                    langs = [x.lower() for x in _split_list(row["languages"].replace(" ", ","))]
                    ov["languages"], ov["language"] = langs, langs[0]
                elif row.get("language"):
                    ov["language"] = row["language"].lower()
                    ov["languages"] = [ov["language"]]
                variants = {
                    k.removeprefix("keyword_"): v
                    for k, v in row.items()
                    if k.startswith("keyword_") and v
                }
                if variants:
                    ov["keyword_variants"] = variants
                if own:
                    ov["custom_queries"] = own
                    ov["only_custom_queries"] = row.get("only_queries", "").lower() in _YES
                if row.get("ukrainian_only"):
                    ov["ukrainian_only"] = row["ukrainian_only"].lower() in _YES
                if row.get("region"):
                    ov["region"] = row["region"].upper()
                if row.get("max_articles"):
                    ov["max_articles"] = max(1, int(row["max_articles"]))
                if row.get("min_words"):
                    ov["min_words"] = max(0, int(row["min_words"]))
                if row.get("date_filter"):
                    df = row["date_filter"].lower()
                    if df not in DATE_FILTERS:
                        raise ValueError(f"date_filter must be one of {sorted(DATE_FILTERS)}")
                    ov["date_filter"] = df
                if row.get("include_domains"):
                    ov["include_domains"] = parse_domain_list(row["include_domains"])
                if row.get("blocked_domains"):
                    ov["blocked_domains"] = parse_domain_list(row["blocked_domains"])
            except ValueError as e:
                errors.append(f"line {n}: {e}")
                continue
            items.append(BatchItem(primary, _split_list(row.get("secondary", "")), ov))
    else:
        for n, line in enumerate(text.splitlines(), start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            primary, _, rest = line.partition("|")
            primary = " ".join(primary.split())
            if not primary:
                errors.append(f"line {n}: empty primary keyword, skipped")
                continue
            items.append(BatchItem(primary, _split_list(rest)))
    return items, errors


def create_batch(
    engine: Engine, name: str, items: list[BatchItem], defaults: dict[str, Any]
) -> int:
    """Create a batch with one search + one queued job per item. Returns the batch id."""
    with Session(engine, expire_on_commit=False) as s:
        batch = Batch(name=name)
        s.add(batch)
        s.commit()
        s.refresh(batch)
    assert batch.id is not None
    for it in items:
        fields = {**defaults, **it.overrides}
        search = create_search(
            engine,
            primary_keyword=it.primary,
            secondary_keywords=it.secondary,
            batch_id=batch.id,
            **fields,
        )
        assert search.id is not None
        enqueue(engine, search.id, batch_id=batch.id)
    return batch.id


def batch_jobs(engine: Engine, batch_id: int) -> list[tuple[Job, Search]]:
    with Session(engine) as s:
        rows = s.exec(
            select(Job, Search)
            .join(Search, col(Search.id) == col(Job.search_id))
            .where(Job.batch_id == batch_id)
            .order_by(col(Job.id))
        ).all()
        return [(j, se) for j, se in rows]


def bulk_set(engine: Engine, batch_id: int, from_statuses: tuple[str, ...], to: str) -> int:
    """Move every job of the batch in ``from_statuses`` to ``to`` (pause / resume / retry)."""
    n = 0
    for job, _ in batch_jobs(engine, batch_id):
        if job.status in from_statuses and job.id is not None:
            if to == JobStatus.QUEUED:
                retry_job(engine, job.id)
            else:
                set_job_status(engine, job.id, to)
            n += 1
    return n


def retry_job(engine: Engine, job_id: int) -> None:
    """Put a failed/cancelled job back in the queue (its search resumes from stored progress)."""
    with Session(engine) as s:
        job = s.get(Job, job_id)
        if job is None:
            return
        search = s.get(Search, job.search_id)
    set_job_status(engine, job_id, JobStatus.QUEUED)
    if search is not None and search.id and search.status == SearchStatus.FAILED:
        set_status(
            engine, search.id, SearchStatus.FETCHING if search.n_found else SearchStatus.QUEUED
        )


def list_batches(engine: Engine) -> list[Batch]:
    with Session(engine) as s:
        return list(s.exec(select(Batch).order_by(col(Batch.id).desc())).all())
