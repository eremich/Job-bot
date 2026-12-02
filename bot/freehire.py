"""Source: freehire.me — open, free aggregator of jobs from company ATS boards
(Greenhouse, Ashby, Workable, Lever, …). Public JSON API, no key needed.
Kept to 2 small requests per run to respect a free, independent project.
"""
from __future__ import annotations

import json

from .common import Job, http, make_id, strip_html

BASE = "https://freehire.me/api/v1/jobs/search"  # light endpoint: more rows per page, no full text


def _jobs(data: dict) -> list[Job]:
    out = []
    for it in data.get("results") or data.get("jobs") or data.get("data") or data.get("hits") or []:
        cities = it.get("cities") or []
        loc = it.get("location") or ", ".join(cities) or ", ".join(it.get("countries") or [])
        regions = it.get("regions") or []
        if any("remote" in str(r).lower() for r in regions) and "remote" not in loc.lower():
            loc = f"{loc} (remote: {', '.join(map(str, regions))})".strip()
        url = it.get("url") or ""
        if not url or not it.get("title"):
            continue
        out.append(
            Job(
                id=make_id("freehire", str(it.get("id") or url)),
                source="freehire",
                title=it.get("title", ""),
                company=it.get("company", "") or "",
                url=url,
                location=loc,
                description=strip_html(it.get("description") or "")[:3000],
                posted=it.get("date") or "",
            )
        )
    return out


def freehire(cfg: dict) -> list[Job]:
    s = http()
    found: dict[str, Job] = {}
    diag = []
    for label, extra in (
        ("germany", {"countries": "de"}),
        ("eu-remote", {"regions": "eu", "work_mode": "remote"}),
    ):
        # category=design + our own title prefilter later; open_within_days = new to freehire
        params = {"category": "design", "open_within_days": 3, "limit": 100,
                  "description_format": "text", "sort": "created_at", **extra}
        r = s.get(BASE, params=params, timeout=40)
        if not r.ok:
            diag.append(f"{label}:HTTP{r.status_code} {r.text[:150]}")
            continue
        data = r.json()
        got = _jobs(data)
        print(f"::notice title=freehire-meta::{label} returned={len(data.get('data') or [])} meta={json.dumps(data.get('meta'))[:400]}")
        if not got:
            import json as _json
            print("::notice title=freehire-shape::" + label + " keys=" + str(list(data)[:10]) + " "
                  + _json.dumps(data)[:1200])
        diag.append(f"{label}:{len(got)}/{(data.get('meta') or {}).get('total')} ign={(data.get('meta') or {}).get('ignored_params')}")
        for j in got:
            found[j.id] = j
    print("::notice title=freehire::" + " | ".join(diag)[:900])
    if not found and any("HTTP" in d for d in diag):
        raise RuntimeError("freehire API error: " + " | ".join(diag)[:300])
    return list(found.values())
