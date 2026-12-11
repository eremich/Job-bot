"""Plan B: regular jobs in Berlin — warehouse & logistics, Jobcenter / public service,
office & legal support, driver (licence B). Same seen-store and Telegram as design,
cards are labelled 🟧. Scoring is a transparent keyword formula (no AI needed).
"""
from __future__ import annotations

import re

import feedparser

from .common import Job, http, make_id, strip_html
from .sources import arbeitsagentur
from .xing import xing

BUND_RSS = "https://www.service.bund.de/Content/Globals/Functions/RSSFeed/RSSGenerator_Stellen.xml"

NEAR = r"lichtenberg|friedrichshain|marzahn|hohenschönhausen|karlshorst|rummelsburg|treptow|pankow|weißensee|prenzlauer"
BONUSES = [
    (r"berlin", 10, "Берлин"),
    (NEAR, 8, "рядом с Лихтенбергом"),
    (r"quereinst|ohne (berufs)?erfahrung|keine (berufs)?erfahrung|einarbeitung", 10, "берут без опыта"),
    (r"jobcenter|bundesagentur|bezirksamt|senatsverwaltung|öffentlichen dienst|tvöd|tv-l|tv-ba|beamt", 6, "госслужба/тариф"),
    (r"unbefristet", 6, "бессрочный"),
    (r"vollzeit", 4, "полная занятость"),
    (r"jura\b|rechtswissenschaft|juristisch|studium der rechts|rechtliche(n)? (kenntnisse|grundlagen)", 10, "ценят диплом юриста"),
    # ZAB-recognised Master = German Hochschulabschluss → qualifies for "gehobener Dienst" (E 9b–E 11) and degree-only roles
    (r"(abgeschlossene|abgeschlossenes)[^.]{0,30}(hochschul|studium|bachelor|master|diplom)|e ?9b|e ?10\b|e ?11\b|gehobene\w* (dienst|verwaltungsdienst)", 8, "нужен вуз — у тебя есть"),
    (r"bank|kredit|forderung|inkasso|mahn|gericht|vollstreck", 6, "опыт банка/судов в тему"),
    (r"kyc|aml|compliance|datenschutz|dsgvo|gdpr", 6, "право/комплаенс"),
    (r"russisch|ukrainisch", 8, "нужен рус/укр"),
    (r"englisch", 2, "английский"),
    (r"führerschein klasse b|führerschein b\b|fahrerlaubnis klasse b", 4, "права B"),
]
PENALTIES = [
    (r"(deutsch|deutschkenntnisse)[^.]{0,40}(c1|c2|muttersprach|verhandlungssicher)|muttersprachliche deutsch|deutsch auf muttersprach", -20, "нужен немецкий C1+"),
    (r"abgeschlossene (berufs)?ausbildung als|ausbildung zum (verwaltungsfachangestellten|kaufmann|rechtsanwaltsfach|notarfach)", -15, "нужна профильная Ausbildung"),
    (r"klasse c\b|klasse ce|c1e|ce-führerschein|lkw-führerschein", -40, "нужны права C/CE"),
    (r"staplerschein (erforderlich|zwingend)|gabelstaplerschein zwingend", -10, "нужен Staplerschein"),
    (r"minijob|520|556|603 ?€|geringfügig", -25, "мини-джоб"),
    (r"teilzeit(?!.*vollzeit)", -8, "частичная занятость"),
    (r"zeitarbeit|arbeitnehmerüberlassung|personaldienstleist", -6, "через агентство (Zeitarbeit)"),
    (r"zweites staatsexamen|volljurist|befähigung zum richteramt", -40, "нужен немецкий госэкзамен по праву"),
]


def _employer(text: str) -> str:
    m = re.search(r"(Arbeitgeber|Behörde|Dienststelle)[:\s]+([^·|\n]{3,70})", text)
    name = m.group(2).strip() if m else ""
    # drop sentence fragments the feed sometimes puts there
    return name if name[:1].isupper() and not re.search(r"[!?]|finden sie|weiterbildung", name, re.I) else ""


def bund_rss(cfg: dict) -> list[Job]:
    """Federal public-service vacancies (incl. Bundesagentur / some Jobcenter roles)."""
    r = http().get(BUND_RSS, timeout=30)
    r.raise_for_status()
    feed = feedparser.parse(r.content)
    out = []
    for e in feed.entries:
        text = strip_html(e.get("summary", ""))
        out.append(
            Job(
                id=make_id("bund", e.get("id") or e.get("link", "")),
                source="service.bund.de",
                title=strip_html(e.get("title", "")),
                company=_employer(text),
                url=e.get("link", ""),
                location="Berlin" if re.search(r"\bberlin\b", text + e.get("title", ""), re.I) else "",
                description=text[:2500],
                posted=e.get("published", ""),
            )
        )
    print(f"::notice title=bund::entries={len(out)} berlin={sum(1 for j in out if j.location)}")
    return [j for j in out if j.location]  # Berlin only


def fetch(cfg: dict) -> tuple[list[Job], dict[str, str]]:
    pb = cfg["plan_b"]
    jobs, status = [], {}
    for name, fn in (
        ("arbeitsagentur", lambda: arbeitsagentur(cfg, queries=pb["queries"], radius=pb["radius_km"])),
        ("xing", lambda: xing(cfg, queries=pb["xing_queries"], germany_wide=False)),
    ):
        try:
            got = fn()
            jobs += got
            status[name] = f"ok ({len(got)})"
        except Exception as exc:  # noqa: BLE001
            status[name] = f"error: {type(exc).__name__}: {str(exc)[:100]}"
    return jobs, status


def prefilter(jobs: list[Job], cfg: dict) -> list[Job]:
    from .common import norm_key

    pb = cfg["plan_b"]
    must = [re.compile(p, re.I) for p in pb["title_must_match"]]
    excl = [re.compile(p, re.I) for p in pb["title_exclude"]]
    out, seen = [], set()
    for j in jobs:
        if not j.title or not j.url:
            continue
        if not any(p.search(j.title) for p in must) or any(p.search(j.title) for p in excl):
            continue
        loc = j.location.lower()
        if loc and not any(w in loc for w in pb["location_ok"]):
            continue
        k = norm_key(j.title, j.company)
        if k in seen:
            continue
        seen.add(k)
        out.append(j)
    return out


def score(job: Job) -> None:
    text = f"{job.title} {job.company} {job.location} {job.description}".lower()
    s, plus, minus = 50, [], []
    for rx, pts, why in BONUSES:
        if re.search(rx, text):
            s += pts
            plus.append(why)
    for rx, pts, why in PENALTIES:
        if re.search(rx, text):
            s += pts
            minus.append(why)
    job.score = max(0, min(100, s))
    job.why = (("+ " + ", ".join(plus[:4])) if plus else "") + (("; − " + ", ".join(minus)) if minus else "")
    job.why = job.why.strip("; ") or "по ключевым словам"
    job.lang = "de"


MANUAL = re.compile(r"lager|kommission|logistik|umzug|möbel|fahrer|kurier|auslieferung|zusteller", re.I)


def pick(cands: list[Job], limit: int) -> list[Job]:
    """Best jobs, but alternating 'office / public service / legal' with 'warehouse / driver'
    so one group never crowds out the other."""
    office = sorted((j for j in cands if not MANUAL.search(j.title)), key=lambda j: -(j.score or 0))
    manual = sorted((j for j in cands if MANUAL.search(j.title)), key=lambda j: -(j.score or 0))
    out = []
    while (office or manual) and len(out) < limit:
        if office:
            out.append(office.pop(0))
        if manual and len(out) < limit:
            out.append(manual.pop(0))
    return out
