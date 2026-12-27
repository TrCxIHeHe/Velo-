"""Pilot dashboard: one plain-language page built from the metric views.

    python -m app.analytics.dashboard                 # serve on http://127.0.0.1:8050
    python -m app.analytics.dashboard --out page.html # write a file instead

Shows counts and percentages only: no names or phone numbers.
"""
import argparse
import asyncio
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
:root{color-scheme:light;--page:#f9f9f7;--card:#fcfcfb;--ink:#0b0b0b;--soft:#52514e;--line:#e1e0d9;
--blue:#2a78d6;--aqua:#1baa7a;--grey:#b9b8b0;--warn:#fab219}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0d0d0d;--card:#1a1a19;--ink:#fff;
--soft:#c3c2b7;--line:#2c2c2a;--blue:#3987e5;--aqua:#199e70;--grey:#5a5954}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);
font:16px/1.5 system-ui,sans-serif}main{max-width:900px;margin:auto;padding:24px 16px}
h1{margin:0;font-size:26px}h2{margin:0 0 4px;font-size:19px}p{margin:4px 0 12px}
.soft,summary{color:var(--soft)}.tiles{display:grid;gap:12px;
grid-template-columns:repeat(auto-fit,minmax(190px,1fr));margin:20px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:12px}
.tiles .card{margin:0}.big{font-size:34px;font-weight:650;line-height:1.2}
.row{display:grid;grid-template-columns:88px 1fr 110px;gap:10px;align-items:center;margin:6px 0}
.bar{display:block;height:18px;border-radius:0 4px 4px 0;background:var(--blue)}
.split{display:flex;gap:2px;height:22px;margin:8px 0}.split span{display:block}
.key{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px}
.legend{display:flex;flex-wrap:wrap;gap:16px}.banner{border:2px solid var(--warn);border-radius:10px;
padding:10px 14px;margin:14px 0;font-weight:600}summary{cursor:pointer;margin-top:10px}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
td,th{border-bottom:1px solid var(--line);padding:4px 10px;text-align:left}
"""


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


def tile(title: str, value: str, meaning: str) -> str:
    return f'<div class="card"><div>{title}</div><div class="big">{value}</div><div class="soft">{meaning}</div></div>'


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
    out = [top, f'<p class="soft">{escape(name)} · updated {now:%d %b %Y, %H:%M} IST · reload to refresh</p>']
    if name == "DEMO":
        out.append('<div class="banner">⚠ Made-up demo data. These are not real riders or results.</div>')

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

    if last_churn:
        change = last_churn["net_new_riders"]
        churn_value = (f"{abs(change)} {'more' if change > 0 else 'fewer'} "
                       f"rider{'' if abs(change) == 1 else 's'}") if change else "No change"
        churn_text = f"Week {last_churn['week_no']}: new riders minus riders who stopped"
    else:
        churn_value, churn_text = "Not yet", "Needs two finished weeks"
    out.append('<div class="tiles">')
    out.append(tile(
        "Do riders come back?", pct(last_ret and last_ret["retention_pct"]),
        f"{last_ret['retained']} of {last_ret['cohort_size']} first-week riders rode in week {last_ret['week_no']}"
        if last_ret else "Needs a second finished week",
    ))
    out.append(tile("Are we gaining or losing?", churn_value, churn_text))
    out.append(tile(
        "Do they return unasked?", pct(repeat and repeat["unprompted_ride_pct"]),
        f"{repeat['unprompted']} of {repeat['repeat_rides']} repeat rides had no reminder before them"
        if repeat and repeat["unprompted_ride_pct"] is not None else "Needs repeat rides and a confirmed reminder log",
    ))
    out.append(tile(
        "Do students spread it?", pct(referral and referral["organic_peer_pct"]),
        f"{referral['via_referral_code'] + referral['via_dock_observed']} of {referral['verified_signups']} "
        "new BMSCE signups came from a classmate or seeing the dock"
        if referral else "Needs verified BMSCE signups",
    ))
    out.append("</div>")

    out.append(section(
        "Riders who come back", "Of the riders in week 1, how many rode again in each later week?",
        "".join(bar(f"Week {r['week_no']}", r["retention_pct"], 100,
                    "Not yet" if r["retention_pct"] is None else f"{pct(r['retention_pct'])} ({r['retained']})")
                for r in retention),
        "Week 1 riders who rode in week N, divided by all week 1 riders. A week counts only after it ends.",
        table(["Week", "First-week riders", "Came back", "Retention %", "Status"],
              [[r["week_no"], r["cohort_size"], r["retained"], r["retention_pct"], r["status"]] for r in retention]),
    ))
    busiest = max((r["current_active"] for r in churn), default=0)
    out.append(section(
        "Active riders each week", "How many different people rode that week?",
        "".join(bar(f"Week {r['week_no']}", r["current_active"], busiest, f"{r['current_active']} riders")
                for r in churn) or "<p>No pilot week has started yet.</p>",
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
