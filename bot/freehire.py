"""Source: freehire.me — open, free aggregator of jobs from company ATS boards
(Greenhouse, Ashby, Workable, Lever, …). Public JSON API, no key needed.
Kept to 2 small requests per run to respect a free, independent project.
"""
from __future__ import annotations

import json

from .common import Job, http, make_id, strip_html

BASE = "https://freehire.me/api/v1/jobs/search"  # light endpoint: more rows per page, no full text


def _str(v) -> str:
    if isinstance(v, dict):
        return str(v.get("name") or v.get("title") or v.get("slug") or "")
    if isinstance(v, list):
        return ", ".join(_str(x) for x in v if x)
    return str(v or "")


def _jobs(data: dict) -> list[Job]:
    out = []
    for it in data.get("data") or data.get("results") or []:
        title = _str(it.get("title"))
        slug = it.get("public_slug") or it.get("id") or it.get("external_id")
        url = _str(it.get("url")) or _str(it.get("apply_url")) or (f"https://freehire.me/jobs/{slug}" if slug else "")
        if not title or not url:
            continue
        loc = _str(it.get("location")) or _str(it.get("cities")) or _str(it.get("countries")).upper()
        modes = _str(it.get("work_mode")).lower()
        regions = _str(it.get("regions"))
        # Only fully-remote roles get the "remote" tag; hybrid/onsite keep their city.
        if modes.strip() == "remote" and "remote" not in loc.lower():
            loc = f"{loc} (remote{': ' + regions if regions else ''})".strip()
        enr = it.get("enrichment") or {}
        bits = [_str(it.get("experience_level")), _str(it.get("skills"))[:300],
                _str(enr.get("summary")) if isinstance(enr, dict) else ""]
        out.append(
            Job(
                id=make_id("freehire", str(slug or url)),
                source="freehire",
                title=title,
                company=_str(it.get("company")),
                url=url,
                location=loc,
                description=strip_html(_str(it.get("description")) or " · ".join(x for x in bits if x))[:3000],
                posted=_str(it.get("posted_at") or it.get("created_at")),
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
                  "sort": "created_at", **extra}
        r = s.get(BASE, params=params, timeout=40)
        if not r.ok:
            diag.append(f"{label}:HTTP{r.status_code} {r.text[:150]}")
            continue
        data = r.json()
        got = _jobs(data)
        if len(got) < len(data.get("data") or []) // 2:  # format drift → show one raw item
            print("::notice title=freehire-item::" + json.dumps((data.get("data") or [{}])[0])[:900])
        diag.append(f"{label}:{len(got)}/{(data.get('meta') or {}).get('total')} ign={(data.get('meta') or {}).get('ignored_params')}")
        for j in got:
            found[j.id] = j
    print("::notice title=freehire::" + " | ".join(diag)[:900])
    if not found and any("HTTP" in d for d in diag):
        raise RuntimeError("freehire API error: " + " | ".join(diag)[:300])
    return list(found.values())
