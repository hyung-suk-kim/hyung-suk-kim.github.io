#!/usr/bin/env python3
"""Sync public works and peer reviews from ORCID.

Required environment variables:
  ORCID_CLIENT_ID
  ORCID_CLIENT_SECRET
Optional:
  ORCID_ID (defaults to Hyung Suk Kim's ORCID)
  OPENALEX_API_KEY (optional secondary journal metadata provider)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT_WORKS = DATA / "publications.json"
OUT_REVIEWS = DATA / "peer_reviews.json"
FEATURED = DATA / "featured.json"
ORCID_ID = os.getenv("ORCID_ID", "0000-0002-9155-1144")
CLIENT_ID = os.getenv("ORCID_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("ORCID_CLIENT_SECRET", "")
API = "https://pub.orcid.org/v3.0"
TOKEN_URL = "https://orcid.org/oauth/token"
UA = "hsk-orcid-site/3.1 (GitHub Pages scholarly profile)"
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "")
# Verified print/electronic ISSNs; only title metadata, never review records.
VERIFIED_TITLES = {
    "2158-1606": "Journal of Information Display",
    "1598-0316": "Journal of Information Display",
    "1089-7690": "The Journal of Chemical Physics",
    "0021-9606": "The Journal of Chemical Physics",
}



def request_json(url: str, *, method: str = "GET", headers=None, data=None):
    h = {"User-Agent": UA, "Accept": "application/vnd.orcid+json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, method=method, headers=h, data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def get_token() -> str:
    if not CLIENT_ID or not CLIENT_SECRET:
        raise RuntimeError("ORCID_CLIENT_ID and ORCID_CLIENT_SECRET must be set as GitHub repository secrets.")
    payload = urllib.parse.urlencode(
        {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "client_credentials",
            "scope": "/read-public",
        }
    ).encode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=payload,
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": UA,
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.loads(r.read().decode("utf-8"))
    return body["access_token"]


def val(x: Any):
    if x is None:
        return None
    if isinstance(x, dict):
        return x.get("value")
    return x


def dig(obj: Any, *path: str):
    cur = obj
    for key in path:
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, list):
            try:
                cur = cur[int(key)]
            except Exception:
                return None
        else:
            return None
    return cur


def first_value(obj: Any, *paths: tuple[str, ...]):
    for path in paths:
        raw = dig(obj, *path)
        if raw is None:
            continue
        v = val(raw)
        if v not in (None, ""):
            return v
    return None


def to_int(v):
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ---- Works ----
def doi_from_external_ids(work):
    ids = ((work.get("external-ids") or {}).get("external-id") or [])
    for item in ids:
        if str(item.get("external-id-type", "")).lower() == "doi":
            return str(item.get("external-id-value") or "").strip().lower() or None
    return None


def url_from_work(work, doi):
    u = val(work.get("url"))
    if u:
        return u
    return f"https://doi.org/{doi}" if doi else None


def authors_from_work(work):
    contribs = ((work.get("contributors") or {}).get("contributor") or [])
    names = []
    for c in contribs:
        name = val(c.get("credit-name"))
        if name:
            names.append(name)
    return names


def year_from_work(work):
    pd = work.get("publication-date") or {}
    return to_int(val(pd.get("year")))


def title_from_work(work):
    wt = work.get("title") or work.get("work-title") or {}
    t = wt.get("title") if isinstance(wt, dict) else None
    return val(t) or "Untitled work"


def journal_from_work(work):
    return val(work.get("journal-title"))


def normalize_work(work, featured_dois):
    doi = doi_from_external_ids(work)
    return {
        "title": title_from_work(work),
        "authors": authors_from_work(work),
        "journal": journal_from_work(work),
        "year": year_from_work(work),
        "doi": doi,
        "url": url_from_work(work, doi),
        "type": work.get("type"),
        "put_code": work.get("put-code"),
        "featured": bool(doi and doi.lower() in featured_dois),
    }


def sync_works(auth):
    summary = request_json(f"{API}/{ORCID_ID}/works", headers=auth)
    groups = summary.get("group") or []
    featured_dois = set()
    if FEATURED.exists():
        featured_dois = {d.lower() for d in json.loads(FEATURED.read_text(encoding="utf-8")).get("dois", [])}

    works = []
    seen = set()
    for g in groups:
        summaries = g.get("work-summary") or []
        if not summaries:
            continue
        s = max(summaries, key=lambda x: ((x.get("last-modified-date") or {}).get("value") or 0))
        put = s.get("put-code")
        if put is None:
            continue
        try:
            detail = request_json(f"{API}/{ORCID_ID}/work/{put}", headers=auth)
        except Exception as e:
            print(f"warning: failed to fetch work put-code {put}: {e}", file=sys.stderr)
            detail = s
        item = normalize_work(detail, featured_dois)
        key = item.get("doi") or f"orcid:{put}"
        if key in seen:
            continue
        seen.add(key)
        works.append(item)

    works.sort(key=lambda p: (p.get("year") or 0, p.get("title") or ""), reverse=True)
    payload = {
        "meta": {
            "orcid": ORCID_ID,
            "last_synced": datetime.now(timezone.utc).isoformat(),
            "source": "ORCID Public API v3.0",
        },
        "publications": works,
    }
    OUT_WORKS.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Synced {len(works)} ORCID works -> {OUT_WORKS.relative_to(ROOT)}")


# ---- Peer reviews ----
def collect_put_codes(node, out: set[int]):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "put-code":
                iv = to_int(v)
                if iv is not None:
                    out.add(iv)
            else:
                collect_put_codes(v, out)
    elif isinstance(node, list):
        for item in node:
            collect_put_codes(item, out)


def issn_from_group_id(group_id):
    """Return a normalized ISSN from an ORCID peer-review group id, if present."""
    if not group_id:
        return None
    m = re.search(r"issn:\s*([0-9Xx]{4})-?([0-9Xx]{4})", str(group_id), flags=re.I)
    if not m:
        return None
    return f"{m.group(1).upper()}-{m.group(2).upper()}"


def journal_title(raw, *excluded):
    """Accept a nonempty title, not an organization name or an ISSN label."""
    if isinstance(raw, dict):
        return journal_title(raw.get("value") or raw.get("title"), *excluded)
    if isinstance(raw, list):
        return next((t for x in raw if (t := journal_title(x, *excluded))), None)
    if not isinstance(raw, str):
        return None
    title = " ".join(raw.split())
    key = lambda x: re.sub(r"[^a-z0-9]", "", str(x or "").casefold())
    blocked = ("Peer review", "Springer Nature", "AIP Publishing LLC", *excluded)
    if not title or title.startswith("Journal (ISSN ") or key(title) in {key(x) for x in blocked}:
        return None
    if re.fullmatch(r"(?:ISSN[:\s]*)?[0-9]{4}-?[0-9Xx]{4}", title, re.I):
        return None
    return title


def metadata_json(url, provider):
    # Do not log the URL or exception text: OpenAlex URLs can include a secret.
    for attempt in range(2):
        try:
            result = request_json(url, headers={"Accept": "application/json"})
            return result if isinstance(result, dict) else {}
        except urllib.error.HTTPError as e:
            retry = e.code in (408, 429, 500, 502, 503, 504)
            reason = f"HTTP {e.code}"
        except (OSError, ValueError) as e:
            retry = True
            reason = type(e).__name__
        if retry and attempt == 0:
            time.sleep(1)
            continue
        print(f"warning: {provider} metadata unavailable ({reason})", file=sys.stderr)
        return {}
    return {}


def load_journal_cache(previous):
    """Reuse successful titles across runs, never cache a failed lookup."""
    cache = {}
    for issn, title in (previous.get("meta", {}).get("journal_title_cache") or {}).items():
        if re.fullmatch(r"[0-9]{4}-[0-9X]{4}", issn) and journal_title(title):
            cache[issn] = journal_title(title)
    # Bootstrap from existing records, ignoring publisher-name fallbacks.
    candidates = {}
    for item in previous.get("peer_reviews", []):
        issn = item.get("issn") or issn_from_group_id(item.get("group_id"))
        title = journal_title(item.get("outlet"), item.get("organization"), item.get("source_name"), item.get("group_id"))
        if issn and title:
            candidates.setdefault(issn, set()).add(title)
    for issn, titles in candidates.items():
        if len(titles) == 1:
            cache.setdefault(issn, next(iter(titles)))
    cache.update(VERIFIED_TITLES)
    return cache


def resolve_journal_title_from_issn(issn, cache, attempted, *excluded):
    if not issn:
        return None
    if title := journal_title(cache.get(issn), *excluded):
        return title
    if issn in attempted:
        return None
    attempted.add(issn)
    url = f"https://api.crossref.org/journals/{urllib.parse.quote(issn)}"
    message = metadata_json(url, "Crossref journals").get("message") or {}
    title = journal_title(message.get("title"), message.get("publisher"), *excluded)
    aliases = message.get("ISSN") or []
    if aliases and issn not in aliases:
        title = None
    if title:
        for alias in aliases:
            if isinstance(alias, str) and re.fullmatch(r"[0-9]{4}-[0-9X]{4}", alias):
                cache.setdefault(alias, title)
    if not title:
        # Independent lookup path within Crossref; only exact ISSN matches.
        query = urllib.parse.urlencode({"filter": f"issn:{issn},type:journal-article", "rows": 5, "select": "ISSN,container-title,publisher"})
        message = metadata_json(f"https://api.crossref.org/works?{query}", "Crossref works").get("message") or {}
        titles = set()
        for item in message.get("items") or []:
            if issn in (item.get("ISSN") or []):
                candidate = journal_title(item.get("container-title"), item.get("publisher"), *excluded)
                if candidate:
                    titles.add(candidate)
        if len(titles) == 1:
            title = next(iter(titles))
    if not title and OPENALEX_API_KEY:
        query = urllib.parse.urlencode({"api_key": OPENALEX_API_KEY})
        source = metadata_json(f"https://api.openalex.org/sources/issn:{issn}?{query}", "OpenAlex")
        aliases = set(source.get("issn") or []) | {source.get("issn_l")}
        if issn in aliases and source.get("type") == "journal":
            title = journal_title(source.get("display_name"), source.get("host_organization_name"), *excluded)
            if title:
                for alias in aliases:
                    if isinstance(alias, str) and re.fullmatch(r"[0-9]{4}-[0-9X]{4}", alias):
                        cache.setdefault(alias, title)
    if title:
        cache[issn] = title
    return title


def normalize_peer_review(pr, journal_cache, attempted=None):
    if attempted is None:
        attempted = set()
    group_id = first_value(pr, ("review-group-id",))
    issn = issn_from_group_id(group_id)
    organization = first_value(pr, ("convening-organization", "name"), ("organization", "name"))
    source_name = first_value(pr, ("source", "source-name"),)
    explicit_outlet = journal_title(first_value(
        pr, ("subject-container-name", "title"), ("subject-container-name",),
    ), organization, source_name, group_id)
    if issn:
        # Stable known titles take priority over publisher aliases in ORCID.
        outlet = VERIFIED_TITLES.get(issn) or journal_title(journal_cache.get(issn), organization, source_name)
        if not outlet and explicit_outlet:
            outlet = explicit_outlet
            journal_cache[issn] = outlet
        if not outlet:
            outlet = resolve_journal_title_from_issn(issn, journal_cache, attempted, organization, source_name)
        if not outlet:
            outlet = f"Journal (ISSN {issn})"
            print(f"warning: unresolved journal ISSN {issn}; will retry next sync", file=sys.stderr)
    else:
        # Non-journal peer review (e.g. grant panel) may have only an organization.
        outlet = explicit_outlet or organization or group_id or "Peer review"

    url = first_value(pr, ("review-url",), ("url",))
    review_type = first_value(pr, ("review-type",), ("type",))
    role = first_value(pr, ("reviewer-role",))

    # ORCID v3.0 uses review-completion-date.
    year = to_int(first_value(pr, ("review-completion-date", "year"),))
    month = to_int(first_value(pr, ("review-completion-date", "month"),))
    day = to_int(first_value(pr, ("review-completion-date", "day"),))

    if year and month and day:
        date_label = f"{year:04d}-{month:02d}-{day:02d}"
    elif year and month:
        date_label = f"{year:04d}-{month:02d}"
    elif year:
        date_label = f"{year:04d}"
    else:
        date_label = None

    return {
        "put_code": pr.get("put-code"),
        "outlet": outlet,
        "organization": organization,
        "review_type": review_type,
        "reviewer_role": role,
        "completion_year": year,
        "completion_month": month,
        "completion_day": day,
        "date_label": date_label,
        "group_id": group_id,
        "issn": issn,
        "url": url,
        "source_name": source_name,
    }

def sync_peer_reviews(auth):
    peer_reviews = []
    previous = json.loads(OUT_REVIEWS.read_text(encoding="utf-8")) if OUT_REVIEWS.exists() else {}
    journal_cache = load_journal_cache(previous)
    attempted = set()
    # Fail closed on incomplete ORCID responses: never publish a truncated list.
    summary = request_json(f"{API}/{ORCID_ID}/peer-reviews", headers=auth)
    if not isinstance(summary, dict) or "group" not in summary:
        keys = sorted(summary) if isinstance(summary, dict) else type(summary).__name__
        raise RuntimeError(f"Unexpected ORCID peer-review response (keys/type: {keys}); existing JSON retained")
    # ORCID v3.0: group -> peer-review-group -> peer-review-summary.
    groups = summary["group"]
    if not isinstance(groups, list):
        raise RuntimeError("Unexpected ORCID peer-review groups; existing JSON retained")
    puts: set[int] = set()
    for group in groups:
        if not isinstance(group, dict):
            raise RuntimeError("Malformed ORCID peer-review group; existing JSON retained")
        group_puts: set[int] = set()
        collect_put_codes(group, group_puts)
        if not group_puts:
            raise RuntimeError("ORCID returned a group without put codes; existing JSON retained")
        puts.update(group_puts)
    for put in sorted(puts):
        detail = request_json(f"{API}/{ORCID_ID}/peer-review/{put}", headers=auth)
        if not isinstance(detail, dict) or to_int(detail.get("put-code")) != put:
            raise RuntimeError(f"Invalid ORCID peer-review detail {put}; existing JSON retained")
        if str(detail.get("visibility", "public")).lower() != "public":
            continue
        peer_reviews.append(normalize_peer_review(detail, journal_cache, attempted))
    # A valid empty list is authoritative (e.g. reviews made private/deleted).

    peer_reviews.sort(
        key=lambda x: (
            x.get("completion_year") or 0,
            x.get("completion_month") or 0,
            x.get("completion_day") or 0,
            x.get("outlet") or "",
        ),
        reverse=True,
    )
    payload = {
        "meta": {
            "orcid": ORCID_ID,
            "last_synced": datetime.now(timezone.utc).isoformat(),
            "source": "ORCID Public API v3.0",
            "journal_title_cache": dict(sorted(journal_cache.items())),
        },
        "peer_reviews": peer_reviews,
    }
    tmp = OUT_REVIEWS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT_REVIEWS)
    print(f"Synced {len(peer_reviews)} ORCID peer reviews -> {OUT_REVIEWS.relative_to(ROOT)}")


def main():
    token = get_token()
    auth = {"Authorization": f"Bearer {token}"}
    sync_works(auth)
    sync_peer_reviews(auth)


if __name__ == "__main__":
    main()
