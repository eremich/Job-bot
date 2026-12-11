"""Entry point #1 — runs twice a day.

fetch all boards -> prefilter -> skip already seen -> score with Claude ->
send the best ones to Telegram -> remember everything in data/jobs.json

Flags:
  --dry-run          print to console instead of sending to Telegram
  --fixture FILE     use jobs from a JSON file instead of the real boards (testing)
  --no-llm           skip Claude scoring (testing)
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from . import planb
from . import telegram as tg
from .common import Job, load_config, load_facts
from .filters import prefilter
from .scoring import score_jobs
from .sources import fetch_all
from .store import Store


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--fixture")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args(argv)

    cfg, facts = load_config(), load_facts()
    store = Store(cfg["storage"]["keep_days"])
    if not args.dry_run:
        tg.setup_topics()  # creates 🎨/🟧 topics once (if threaded mode is on), then reuses them

    if args.fixture:
        raw = [Job.from_dict(d) for d in json.load(open(args.fixture, encoding="utf-8"))]
        status = {"fixture": f"ok ({len(raw)})"}
    else:
        raw, status = fetch_all(cfg)

    candidates = prefilter(raw, cfg)
    fresh = [j for j in candidates if store.is_new(j)]
    print(f"raw={len(raw)} prefiltered={len(candidates)} new={len(fresh)}")
    for k, v in status.items():
        print(f"  {k}: {v}")
    print("::notice title=sources::" + " | ".join(f"{k}: {v[:60]}" for k, v in status.items()))

    if fresh and not args.no_llm:
        score_jobs(fresh, facts, cfg)

    sc = cfg["scoring"]
    good = sorted(
        (j for j in fresh if j.score is not None and j.score >= sc["min_score"]),
        key=lambda j: j.score,
        reverse=True,
    )[: sc["max_per_run"]]
    if args.no_llm:
        good = fresh[: sc["max_per_run"]]

    for j in fresh:
        store.add(j)

    # Backlog: good jobs from the last 3 days that were never sent (e.g. cut by an old limit)
    from datetime import timedelta, timezone

    cutoff = datetime.now(timezone.utc) - timedelta(days=3)
    sent_ids = {j.id for j in good}
    backlog = [
        j for j in prefilter(list(store.jobs.values()), cfg)
        if not j.sent and j.id not in sent_ids and (j.score or 0) >= sc["min_score"]
        and datetime.fromisoformat(j.found_at) >= cutoff
    ]
    good = sorted(good + backlog, key=lambda j: j.score or 0, reverse=True)[: sc["max_per_run"]]

    # ── План Б: обычная работа в Берлине ──
    good_b: list[Job] = []
    pb = cfg.get("plan_b") or {}
    if pb.get("enabled") and not args.fixture:
        raw_b, status_b = planb.fetch(cfg)
        # design boards (Arbeitnow, XING…) also carry plan-B jobs — reuse what we already downloaded
        cand_b = planb.prefilter(raw_b + [j for j in raw if j.source != "freehire"], cfg)
        fresh_b = [j for j in cand_b if store.is_new(j)]
        for j in fresh_b:
            j.track = "planb"
            planb.score(j)
            store.add(j)
        # new good ones + good ones from the last 3 days that were never sent
        from datetime import timedelta as _td, timezone as _tz

        cut = datetime.now(_tz.utc) - _td(days=3)
        pool = {j.id: j for j in store.jobs.values()
                if j.track == "planb" and not j.sent and (j.score or 0) >= pb["min_score"]
                and datetime.fromisoformat(j.found_at) >= cut}
        good_b = planb.pick(planb.prefilter(list(pool.values()), cfg), pb["max_per_run"])  # re-check with current rules
        print(f"plan B: raw={len(raw_b)} prefiltered={len(cand_b)} new={len(fresh_b)} good={len(good_b)}")
        print("::notice title=planb::" + f"new={len(fresh_b)} good={len(good_b)} | "
              + " | ".join(f"{k}: {v[:50]}" for k, v in status_b.items()))
        status.update({f"план Б · {k}": v for k, v in status_b.items()})

    # ── Telegram ──
    berlin = datetime.now(ZoneInfo("Europe/Berlin"))
    # Hourly scheduled runs are quiet: only new matching jobs, broken sources once a day (07:xx run).
    # Night hours are excluded by the cron schedule itself.
    # Only a manual run (button / /run) sends a summary; schedule and code pushes stay quiet.
    scheduled = (
        os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch") != "workflow_dispatch"
        or os.environ.get("QUIET", "").lower() == "true"
    )
    ok = sum(1 for v in status.values() if v.startswith("ok"))
    when = berlin.strftime("%d.%m %H:%M")
    header = (
        f"🔎 <b>Подборка {when}</b>\n"
        f"Новых: {len(fresh)} · подходят: {len(good)} · источники: {ok}/{len(status)}"
        + (f"\n🟧 План Б: подходят {len(good_b)}" if pb.get("enabled") else "")
    )
    broken = [f"• {k}: {tg.esc(v)}" for k, v in status.items() if not v.startswith("ok")]
    if broken:
        header += "\n\n⚠️ Не ответили:\n" + "\n".join(broken)

    if args.dry_run:
        print("\n" + header + "\n")
        for j in good + good_b:
            print(tg.job_card(j), "\n   ", j.url, "\n")
    else:
        if not scheduled:
            if not good and not good_b:
                header += "\n\nПодходящих новых вакансий нет — проверю в следующий раз."
            tg.send_text(header, track="design")  # manual run: always report
        elif broken and berlin.hour == 7:
            tg.send_text("🛠 Утренняя проверка источников\n" + "\n".join(broken))
        for j in good + good_b:
            tg.send_job(j)
            j.sent = True

    store.save()


if __name__ == "__main__":
    import sys
    import traceback

    try:
        main()
    except BaseException as exc:  # surface the reason as a GitHub annotation
        if isinstance(exc, SystemExit) and exc.code in (0, None):
            raise
        msg = str(exc) if isinstance(exc, SystemExit) else traceback.format_exc()[-900:]
        print("::error title=job-bot::" + msg.replace("\n", "%0A"))
        sys.exit(1)
