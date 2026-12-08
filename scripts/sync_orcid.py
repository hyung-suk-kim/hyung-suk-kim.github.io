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
