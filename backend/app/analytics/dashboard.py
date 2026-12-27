"""Pilot dashboard: one plain-language page built from the metric views.

    python -m app.analytics.dashboard                 # serve on http://127.0.0.1:8050
    python -m app.analytics.dashboard --out page.html # write a file instead

Shows counts and percentages only: no names or phone numbers.
"""
import argparse
import asyncio
import os
from datetime import datetime
from html import escape
from pathlib import Path

from sqlalchemy import select, text

from app.analytics.service import IST
from app.database import AsyncSessionFactory, engine
from app.models.analytics import AnalyticsPilot

VIEWS = ("quality", "retention", "churn", "unprompted", "referral")

CHECKS = {
    "route_rides_not_hardware": "Rides on the route not started by a real dock (left out)",
    "riders_on_route_not_enrolled": "Riders on the route who never answered the signup question",
    "riders_awaiting_verification": "Riders still waiting for their college ID check",
    "signups_not_enrolled": "New accounts that never answered the signup question",
    "source_captured_after_first_ride": "Riders who answered only after their first ride",
    "route_rides_still_active": "Rides still open or stuck",
    "past_days_without_prompt_attestation": "Past days where the reminder log is not confirmed",
}

CSS = """
:root{color-scheme:light;--page:#f4f4f1;--card:#fcfcfb;--ink:#0b0b0b;--soft:#52514e;--line:#e1e0d9;
--blue:#2a78d6;--aqua:#1baf7a;--gold:#eda100;--grey:#c9c8c0;--good:#006300;--bad:#a82323}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0d0d0d;--card:#1a1a19;--ink:#fff;
--soft:#c3c2b7;--line:#2c2c2a;--blue:#3987e5;--aqua:#199e70;--gold:#c98500;--grey:#4a4945;
--good:#3fc23f;--bad:#ff8080}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:auto;padding:24px 16px}header{background:#10233d;color:#fff;border-radius:16px;
padding:22px 24px;margin-bottom:14px}header small{opacity:.8}h1{margin:2px 0 8px;font-size:27px;line-height:1.25}
header ul{margin:0;padding-left:18px}h2{margin:0 0 2px;font-size:20px;line-height:1.3}p{margin:4px 0 12px}
.soft,summary{color:var(--soft)}.tiles{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));
margin-bottom:12px}.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;
margin-bottom:12px}.tiles .card{margin:0}.big{font-size:38px;font-weight:700;line-height:1.15;margin:4px 0}
.chip{display:inline-block;border:1.5px solid currentColor;border-radius:99px;padding:1px 10px;font-size:13px;
font-weight:650;margin-bottom:6px}.good{color:var(--good)}.bad{color:var(--bad)}.none{color:var(--soft)}
.cols{display:flex;gap:14px;align-items:flex-end;height:230px;margin:14px 0 8px;position:relative;
border-bottom:1px solid var(--line)}.col{flex:1;height:100%;display:flex;flex-direction:column;
justify-content:flex-end;align-items:center;font-weight:650;font-size:14px;min-width:0}
.stack{width:100%;max-width:64px;display:flex;flex-direction:column;gap:2px;justify-content:flex-end;
border-radius:4px 4px 0 0;overflow:hidden}.stack span{display:block;width:100%}
.goal{position:absolute;left:0;right:0;border-top:2px dashed var(--soft);z-index:1}
.goal b{position:absolute;right:0;bottom:2px;font-size:12px;color:var(--soft);background:var(--card);padding:0 4px}
.labels{display:flex;gap:14px}.labels span{flex:1;text-align:center;font-size:13px;color:var(--soft);min-width:0}
.dots{display:flex;gap:5px;margin:6px 0}.dots i{width:13px;height:13px;border-radius:50%;background:var(--grey)}
.dots i.on{background:var(--blue)}.row{display:grid;grid-template-columns:88px 1fr 40px;gap:10px;
align-items:center;margin:6px 0}.bar{display:block;height:18px;border-radius:0 4px 4px 0;background:var(--blue)}
.split{display:flex;gap:2px;height:30px;margin:10px 0;border-radius:6px;overflow:hidden}.split span{display:block}
.key{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px}
.legend{display:flex;flex-wrap:wrap;gap:16px;margin-top:8px}.banner{border:2px solid var(--gold);border-radius:10px;
padding:10px 14px;margin-bottom:12px;font-weight:600}summary{cursor:pointer;margin-top:10px}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
td,th{border-bottom:1px solid var(--line);padding:4px 10px;text-align:left}
"""

# The demo pilot shows example goals. A real pilot has none until you set them:
#   VELO_TARGETS="retention=40,unprompted=50,organic=40"
EXAMPLE_TARGETS = {"retention": 40.0, "unprompted": 50.0, "organic": 40.0}


def targets_for(name: str) -> dict[str, float]:
    raw = os.environ.get("VELO_TARGETS", "")
    if not raw:
        return EXAMPLE_TARGETS if name == "DEMO" else {}
    found = {}
    for part in raw.split(","):
        key, _, value = part.partition("=")
        if key.strip() not in EXAMPLE_TARGETS:
            raise SystemExit(f"VELO_TARGETS: unknown goal {key.strip()!r}")
        found[key.strip()] = float(value)
    return found


def chip(value, target: float | None) -> str:
    if value is None:
        return '<span class="chip none">Too early to say</span>'
    if target is None:
        return '<span class="chip none">No target set</span>'
    if float(value) >= target:
        return f'<span class="chip good">\u2713 On target ({target:g}%+)</span>'
    return f'<span class="chip bad">\u2717 Below target ({target:g}%)</span>'


def dots(value: int, total: int) -> str:
    """One dot per person, for small groups only."""
    if not 0 < total <= 20:
        return ""
    return '<div class="dots">' + "".join(
        f'<i class="{"on" if n < value else ""}"></i>' for n in range(total)) + "</div>"


def columns(items: list[tuple[str, str, list[tuple[float, str]]]], top: float, goal: float | None = None) -> str:
    """Column chart. Each item: (x label, value label, [(size, colour), ...] bottom first)."""
    cols = []
    for _, shown, parts in items:
        segments = "".join(
            f'<span style="height:{190 * size / top:.0f}px;background:var(--{colour})"></span>'
            for size, colour in reversed(parts) if size and top)
        cols.append(f'<div class="col"><span>{shown}</span><div class="stack">{segments}</div></div>')
    line = "" if goal is None else (
        f'<div class="goal" style="bottom:{190 * goal / top:.0f}px"><b>Target {goal:g}%</b></div>')
    labels = "".join(f"<span>{x}</span>" for x, _, _ in items)
    return f'<div class="cols">{line}{"".join(cols)}</div><div class="labels">{labels}</div>'


def pct(value) -> str:
    return "Not yet" if value is None else f"{float(value):g}%"


def table(headers: list[str], rows: list[list]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{'-' if c is None else escape(str(c))}</td>" for c in r) + "</tr>"
        for r in rows
    )
    return f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>'


def bar(label: str, value, top: float, shown: str) -> str:
    width = 0 if value is None or not top else 100 * float(value) / top
    mark = f'<span class="bar" style="width:{width:.1f}%"></span>' if width else "<span></span>"
    return f'<div class="row" title="{label}: {shown}"><span>{label}</span>{mark}<span>{shown}</span></div>'


def split(parts: list[tuple[str, int, str]]) -> str:
    """One bar cut into labelled parts: (name, count, colour variable)."""
    bars = "".join(
        f'<span style="flex:{n};background:var(--{c})" title="{name}: {n}"></span>'
        for name, n, c in parts if n
    )
    keys = "".join(
        f'<span><span class="key" style="background:var(--{c})"></span>{name}: <b>{n}</b></span>'
        for name, n, c in parts
    )
    return f'<div class="split">{bars}</div><div class="legend">{keys}</div>'


def tile(title: str, value: str, meaning: str, badge: str = "", extra: str = "") -> str:
    return (f'<div class="card"><div class="soft">{title}</div><div class="big">{value}</div>{badge}'
            f"{extra}<div>{meaning}</div></div>")


def section(title: str, question: str, chart: str, formula: str, detail: str) -> str:
    return (
        f'<div class="card"><h2>{title}</h2><p class="soft">{question}</p>{chart}'
        f"<details><summary>How this is calculated, and the numbers</summary><p>{formula}</p>{detail}</details></div>"
    )


def render(name: str | None, data: dict[str, list[dict]], now: datetime) -> str:
    top = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Velo pilot dashboard</title><style>{CSS}</style><main><h1>Velo pilot dashboard</h1>"
    )
    if name is None:
        return top + "<p>No pilot has been created yet.</p></main></html>"
    quality = {r["check_name"]: r["value"] for r in data["quality"]}
    retention = data["retention"]
    measured = [r for r in retention if r["week_no"] > 1 and r["retention_pct"] is not None]
    last_ret = measured[-1] if measured else None
    churn = data["churn"]
    done = [r for r in churn if r["status"] == "OK"]
    last_churn = done[-1] if done else None
    repeat = next((r for r in data["unprompted"]
                   if r["repeat_rule"] == "LATER_DAY" and r["week_no"] is None), None)
    referral = next((r for r in data["referral"] if r["week_no"] is None), None)
    goals = targets_for(name)
    organic = referral["via_referral_code"] + referral["via_dock_observed"] if referral else 0
    share = repeat["unprompted_ride_pct"] if repeat else None

    said = []
    if last_ret:
        headline = (f"{last_ret['retained']} of {last_ret['cohort_size']} first-week riders "
                    f"were still riding in week {last_ret['week_no']}")
    else:
        headline = "Too early to say whether riders come back"
    if last_churn:
        change = last_churn["net_new_riders"]
        churn_value = (f"{abs(change)} {'more' if change > 0 else 'fewer'} "
                       f"rider{'' if abs(change) == 1 else 's'}") if change else "No change"
        churn_text = (f"Week {last_churn['week_no']}: {last_churn['new_riders']} new, "
                      f"{last_churn['lapsed']} stopped")
        said.append(f"Week {last_churn['week_no']}: riders who stopped: {last_churn['lapsed']}, "
                    f"new riders: {last_churn['new_riders']}.")
    else:
        churn_value, churn_text = "Not yet", "Needs two finished weeks"
    if share is not None:
        said.append(f"{repeat['unprompted']} of {repeat['repeat_rides']} repeat rides happened "
                    "without a reminder.")
    if referral:
        said.append(f"{organic} of {referral['verified_signups']} new BMSCE students "
                    "came through a classmate or the dock itself.")

    out = [top]
    if name == "DEMO":
        out.append('<div class="banner">\u26a0 Made-up demo data and example targets. '
                   'These are not real riders or results.</div>')
    out.append(f"<header><small>{escape(name)} · updated {now:%d %b %Y, %H:%M} IST · reload to refresh</small>"
               f"<h1>{headline}</h1><ul>{''.join(f'<li>{x}</li>' for x in said)}</ul></header>")
    if last_ret and last_ret["cohort_size"] < 30:
        out.append(f'<p class="soft">Small group: one rider moves retention by about '
                   f'{100 / last_ret["cohort_size"]:.0f} points, so read counts before percentages.</p>')

    change = last_churn["net_new_riders"] if last_churn else None
    movement = ('<span class="chip none">Too early to say</span>' if change is None else
                '<span class="chip good">\u25b2 Growing</span>' if change > 0 else
                '<span class="chip bad">\u25bc Shrinking</span>' if change < 0 else
                '<span class="chip none">Holding steady</span>')
    out.append('<div class="tiles">')
    out.append(tile(
        "Do riders come back?", pct(last_ret and last_ret["retention_pct"]),
        f"{last_ret['retained']} of {last_ret['cohort_size']} first-week riders rode in week {last_ret['week_no']}"
        if last_ret else "Needs a second finished week",
        chip(last_ret and last_ret["retention_pct"], goals.get("retention")),
        dots(last_ret["retained"], last_ret["cohort_size"]) if last_ret else "",
    ))
    out.append(tile("Are we gaining or losing?", churn_value, churn_text, movement))
    out.append(tile(
        "Do they return unasked?", pct(share),
        f"{repeat['unprompted']} of {repeat['repeat_rides']} repeat rides had no reminder before them"
        if share is not None else "Needs repeat rides and a confirmed reminder log",
        chip(share, goals.get("unprompted")),
    ))
    out.append(tile(
        "Do students spread it?", pct(referral and referral["organic_peer_pct"]),
        f"{organic} of {referral['verified_signups']} new BMSCE signups came from a classmate or seeing the dock"
        if referral else "Needs verified BMSCE signups",
        chip(referral and referral["organic_peer_pct"], goals.get("organic")),
        dots(organic, referral["verified_signups"]) if referral else "",
    ))
    out.append("</div>")

    out.append(section(
        "Riders who come back", "Of the riders in week 1, how many rode again in each later week?",
        columns([(f"Wk {r['week_no']}", pct(r["retention_pct"]),
                  [(float(r["retention_pct"] or 0), "blue")]) for r in retention], 100, goals.get("retention")),
        "Week 1 riders who rode in week N, divided by all week 1 riders. A week counts only after it ends.",
        table(["Week", "First-week riders", "Came back", "Retention %", "Status"],
              [[r["week_no"], r["cohort_size"], r["retained"], r["retention_pct"], r["status"]] for r in retention]),
    ))
    busiest = max((r["current_active"] for r in churn), default=0)
    weekly = columns(
        [(f"Wk {r['week_no']}<br>{r['lapsed']} left", str(r["current_active"]),
          [(r["continuing"], "blue"), (r["new_riders"], "aqua"), (r["reactivated"], "gold")]) for r in churn],
        busiest,
    ) + '<div class="legend">' + "".join(f'<span><span class="key" style="background:var(--{c})"></span>{n}</span>'
                for n, c in (("Stayed from last week", "blue"), ("New", "aqua"), ("Came back after a break", "gold"))) + "</div>"
    out.append(section(
        "Who is riding each week", "Different people who rode. 'Left' means they rode the week before but not this one.",
        weekly if churn else "<p>No pilot week has started yet.</p>",
        "Net churn % = (stopped - new) / last week's riders. Above 0 means more stopped than joined.",
        table(["Week", "Stayed", "New", "Came back", "Stopped", "Net churn %", "Status"],
              [[r["week_no"], r["continuing"], r["new_riders"], r["reactivated"], r["lapsed"],
                r["net_churn_pct"], r["status"]] for r in churn]),
    ))
    out.append(section(
        "Repeat rides: habit or reminder?", "Rides taken on a later day than the rider's first ride.",
        split([("No reminder", repeat["unprompted"], "blue"), ("After a reminder", repeat["prompted"], "aqua"),
               ("Unknown", repeat["unknown"], "grey")]) if repeat else "<p>No repeat rides yet.</p>",
        "A ride is 'after a reminder' if a logged message was sent in the lookback window before it. "
        "If any ride is unknown, no percentage is shown.",
        table(["Week", "Repeat rides", "Reminded", "Not reminded", "Unknown", "Not reminded %"],
              [[r["week_no"] or "All", r["repeat_rides"], r["prompted"], r["unprompted"], r["unknown"],
                r["unprompted_ride_pct"]] for r in data["unprompted"] if r["repeat_rule"] == "LATER_DAY"]),
    ))
    signups = referral["verified_signups"] if referral else 0
    out.append(section(
        "Where new students came from", "New, verified BMSCE signups by how they heard about Velo.",
        "".join(bar(label, referral[key], signups, str(referral[key])) for label, key in (
            ("Classmate", "via_referral_code"), ("Saw dock", "via_dock_observed"),
            ("Paid ad", "via_paid_ad"), ("Other", "via_other"))) if referral else "<p>No signups yet.</p>",
        "Organic % = (classmate code + saw the dock) / all new verified BMSCE signups. "
        "'Saw the dock' is what the rider told us.",
        table(["Week (0 = before start)", "Signups", "Classmate", "Saw dock", "Paid ad", "Other", "Organic %"],
              [["All" if r["week_no"] is None else r["week_no"], r["verified_signups"], r["via_referral_code"],
                r["via_dock_observed"], r["via_paid_ad"], r["via_other"], r["organic_peer_pct"]]
               for r in data["referral"]]),
    ))

    issues = [f"<li>{label}: <b>{quality.get(key, 0)}</b></li>" for key, label in CHECKS.items() if quality.get(key)]
    out.append(
        f'<div class="card"><h2>Can you trust these numbers?</h2><p>Rides counted: <b>{quality.get("eligible_rides", 0)}</b></p>'
        + (f"<p>⚠ Look into these first:</p><ul>{''.join(issues)}</ul>" if issues else "<p>✓ No data problems found.</p>")
        + "</div></main></html>"
    )
    return "".join(out)


async def build() -> str:
    """Read the active pilot (or the latest one) and render the page."""
    engine.echo = False
    async with AsyncSessionFactory() as s:
        pilot = (await s.execute(select(AnalyticsPilot).order_by(
            AnalyticsPilot.is_active.desc(), AnalyticsPilot.created_at.desc()).limit(1))).scalar_one_or_none()
        data: dict[str, list[dict]] = {}
        if pilot:
            for view in VIEWS:
                found = await s.execute(
                    text(f"SELECT * FROM v_analytics_{view} WHERE pilot_id = :p"), {"p": pilot.id})
                data[view] = [dict(r) for r in found.mappings()]
            # Views do not promise an order.
            for view in ("retention", "churn"):
                data[view].sort(key=lambda r: r["week_no"])
            for view in ("unprompted", "referral"):
                data[view].sort(key=lambda r: (r["week_no"] is None, r["week_no"] or 0))
        return render(pilot.name if pilot else None, data, datetime.now(IST))


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.analytics.dashboard")
    p.add_argument("--out", type=Path, help="write the page to a file and exit")
    p.add_argument("--port", type=int, default=8050)
    args = p.parse_args()
    if args.out:
        args.out.write_text(asyncio.run(build()), encoding="utf-8")
        print(f"wrote {args.out}")
        return

    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return await build()

    # Loopback only: the page has no login of its own.
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
