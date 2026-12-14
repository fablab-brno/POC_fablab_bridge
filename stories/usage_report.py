"""
Weekly FabLab report - numbers only, sent to a few people through Ecomail.

First acquisition: a funnel over the last REPORT_FUNNEL_WEEKS weeks - people checked in on a Tour (Reenio), how many
of them have a Fabman account and how many bought a paid package since the Tour. The Tour visitor's e-mail is read from
Reenio only to find them in Fabman, in memory; the email carries the three counts. Then last week's people checked in
on a Tour and on První projekty (Reenio) and machine trainings completed (Fabman), and paid memberships: members
holding each kind of paid package (Učedník, Mistr, Tovaryš) at the end of the week, how many joined and left during
it, and day passes sold.
Then usage: every Monday morning it reads last week's machine sessions (Monday to Sunday, Prague time) from Fabman and sends
one email: hours and sessions per machine category and per machine, and how many people used them, split by
Fabman packages into paying members, the team with lecturers and everybody else (partners, academies). The email never
carries a name, an e-mail address or a member id - it goes to people outside Fabman and sits in their mailboxes.

Paying members hold one of REPORT_MEMBER_PACKAGES, the team one of REPORT_INTERNAL_PACKAGES; a team member who also
pays is counted as the team, and so are lecturers (REPORT_LECTOR_MEMBERS, member ids).
"""
import html
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Set, Tuple

import requests

from machines import CATEGORIES, MACHINES, NEVER_ASK
from project_stories import PRAGUE, CustomError, env_ids, fabman_get_all, parse_dt


ECOMAIL_API_KEY = os.getenv("ECOMAIL_API_KEY")
RECIPIENTS = [e.strip() for e in os.getenv("REPORT_RECIPIENTS", "").split(",") if e.strip()]
FROM_EMAIL = os.getenv("REPORT_FROM_EMAIL")
FROM_NAME = os.getenv("REPORT_FROM_NAME", "FabLab Robot")
MEMBER_PACKAGES = set(env_ids("REPORT_MEMBER_PACKAGES"))
INTERNAL_PACKAGES = set(env_ids("REPORT_INTERNAL_PACKAGES"))
LECTOR_MEMBERS = set(env_ids("REPORT_LECTOR_MEMBERS"))
# A session longer than this in which the machine worked less than half the time was left logged in (power cut,
# forgotten logout) - counted, but not in the hours. A long session the machine worked through (a 25 h print on the
# XL) is a real job and counts in full. Machines that report no work (Speedy lasers) show all of it as idle.
MAX_SESSION_HOURS = float(os.getenv("REPORT_MAX_SESSION_HOURS", "12"))
# Monday at this hour (Prague); the cron runs at 6:00 and 7:00 UTC and only the run on this hour sends.
# "any" sends on every run (tests).
SEND_HOUR = os.getenv("REPORT_SEND_HOUR", "8")
DRY_RUN = str(os.getenv("REPORT_DRY_RUN", "true")).lower() in ["1", "true"]
# Local test: write the email to this file instead of sending it.
HTML_OUT = os.getenv("REPORT_HTML_OUT")

# Acquisition: people checked in on a Tour and on První projekty in Reenio, trainings completed in Fabman
# (ClassMarker writes them there through the bridge). Reenio is read only through /reservation, counted by
# service and state - nobody's name or contact is read out of the response.
REENIO_API_URL = os.getenv("REENIO_API_URL", "https://reenio.cz/cs/api/v1/admin")
REENIO_API_KEY = os.getenv("REENIO_API_KEY")
# Reenio reservation states (manual.reenio.cz, API): 0 nová, 1 potvrzená, 2 stornovaná, 3 neproběhla, 4 proběhla,
# 5 nedorazil, 6 schválená, 100-109 user defined. Checking a visitor in sets "proběhla".
REENIO_DONE_STATE = int(os.getenv("REPORT_REENIO_DONE_STATE", "4"))
# "nová" - a reservation nobody marked after the event (neither checked in nor no-show)
REENIO_NEW_STATE = 0
# "service id:label" pairs, e.g. 38280:Tour JIC,50516:Tour KUMST,43587:Tour EN
TOUR_SERVICES = dict(
    (int(i), label) for i, label in
    (x.split(":", 1) for x in os.getenv("REPORT_TOUR_SERVICES", "").split(",") if ":" in x)
)
FIRST_PROJECT_SERVICES = dict(
    (int(i), label) for i, label in
    (x.split(":", 1) for x in os.getenv("REPORT_FIRST_PROJECT_SERVICES", "").split(",") if ":" in x)
)
# Fabman training courses counted as the introduction (the rest are machine trainings)
INTRO_COURSES = set(env_ids("REPORT_INTRO_COURSES"))
# The funnel follows people checked in on a Tour in this many weeks before the report week's end
FUNNEL_WEEKS = int(os.getenv("REPORT_FUNNEL_WEEKS", "8"))

# Email colours and font from the FabLab Brno brand manual (brand.fablabbrno.cz): red E4032E, dark grey 3C3C3B,
# Arial for e-mail. Inline styles - email clients drop <style> blocks and never run scripts.
INK, MUTED, LINE, TRACK = "#3c3c3b", "#6f6f6e", "#e4e4e4", "#f2f2f2"
ACCENT, ACCENT_SOFT = "#e4032e", "#ee9aab"
UP, DOWN = "#1a7f37", "#e4032e"
FONT = "Arial,Helvetica,sans-serif"

GROUPS = ("member", "internal", "other")
GROUP_LABELS = {"member": "Platící členové", "internal": "Tým a lektoři", "other": "Partneři, akademie a ostatní"}
# Paid packages are grouped by the first word of their Fabman name ("Mistr FabLab KUMST" -> Mistr), except Učedník,
# which keeps its place ("Učedník FabLab JIC" -> Učedník JIC). Shown in this order, anything else after it.
MEMBERSHIP_ORDER = ["Učedník JIC", "Učedník KUMST", "Učedník JIC & KUMST", "Mistr", "Tovaryš"]
DAY_PASS = "Jednodenní"


def membership_kind(name: str) -> str:
    if name.startswith("Učedník"):
        return " ".join(name.replace("FabLab", "").split())

    return (name.split() or ["?"])[0]
CATEGORY_LABELS = {
    "3d_scanner": "3D skener", "3d_printer": "3D tiskárny", "laser": "Lasery", "cnc_mill": "CNC frézky",
    "cnc_lathe": "CNC soustruh", "vinyl_cutter": "Řezací plotry", "sewing_machine": "Šicí stroje",
    "heat_press": "Termolisy", "vacuum_former": "Vakuová formovačka", "plastic_bender": "Ohýbačka plastů",
    "saw": "Pily", "planer": "Hoblovky", "drill": "Vrtačky", "mortiser": "Dlabačka",
}
WEEKDAYS = ["po", "út", "st", "čt", "pá", "so", "ne"]


def report_week(now: datetime, weeks_back: int = 1) -> Tuple[datetime, datetime]:
    """
    Monday 0:00 to Monday 0:00 in Prague, as UTC, `weeks_back` weeks before the current week.
    """
    local = now.astimezone(PRAGUE)
    monday = (local - timedelta(days=local.weekday() + 7 * weeks_back)).date()
    next_monday = monday + timedelta(days=7)

    start = datetime(monday.year, monday.month, monday.day, tzinfo=PRAGUE)
    end = datetime(next_monday.year, next_monday.month, next_monday.day, tzinfo=PRAGUE)

    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def member_groups(members: List[Dict]) -> Dict[int, List[Tuple[str, str, str]]]:
    """
    Member id -> [(group, fromDate, untilDate)] for every team or paid package they ever held.
    """
    out = defaultdict(list)

    for m in members:
        for mp in (m.get("_embedded") or {}).get("memberPackages") or []:
            if mp["package"] in INTERNAL_PACKAGES:
                out[m["id"]].append(("internal", mp["fromDate"], mp.get("untilDate")))
            elif mp["package"] in MEMBER_PACKAGES:
                out[m["id"]].append(("member", mp["fromDate"], mp.get("untilDate")))

    return out


def group_on(groups: Dict[int, List[Tuple[str, str, str]]], member_id: int, day: str) -> str:
    if member_id in LECTOR_MEMBERS:
        return "internal"

    held = {g for g, start, until in groups.get(member_id, []) if start <= day and (until is None or until >= day)}

    return "internal" if "internal" in held else "member" if "member" in held else "other"


def empty_stats() -> Dict:
    return {"sessions": 0, "hours": 0.0, "active": 0.0, "people": set(),
            **{f'{g}_hours': 0.0 for g in GROUPS}, **{f'{g}_people': set() for g in GROUPS}}


def collect(start: datetime, end: datetime, groups: Dict, names: Dict[int, str]) -> Dict:
    # Fabman matches the window on when a session ended; reading two days past the week catches a print started on
    # Sunday that finished on Monday, and sessions that started before the week are dropped below
    logs = fabman_get_all("/resource-logs", {
        "type": "allowed", "status": "complete", "order": "asc",
        "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": (end + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    })

    total, by_cat, by_machine = empty_stats(), defaultdict(empty_stats), defaultdict(empty_stats)
    by_day = defaultdict(float)
    left_on = 0

    for lg in logs:
        rid, member = lg.get("resource"), lg.get("member")

        if rid not in MACHINES or rid in NEVER_ASK or not member or not lg.get("stoppedAt"):
            continue

        started, stopped = parse_dt(lg["createdAt"]), parse_dt(lg["stoppedAt"])

        # A session belongs to the week it started in
        if not start <= started < end:
            continue

        lasted = (stopped - started).total_seconds()
        busy = max(lasted - (lg.get("idleDurationSeconds") or 0), 0)

        if lasted > MAX_SESSION_HOURS * 3600 and busy < lasted / 2:
            left_on += 1
            continue

        hours = lasted / 3600
        active = busy / 3600
        local_start = started.astimezone(PRAGUE)
        group = group_on(groups, member, local_start.date().isoformat())
        by_day[local_start.weekday()] += hours

        for s in (total, by_cat[MACHINES[rid]], by_machine[rid]):
            s["sessions"] += 1
            s["hours"] += hours
            s["active"] += active
            s["people"].add(member)
            s[f'{group}_hours'] += hours
            s[f'{group}_people'].add(member)

    return {"total": total, "by_cat": by_cat, "by_machine": by_machine, "by_day": by_day, "left_on": left_on,
            "names": names}


def reenio_get(url: str, params: Dict = None) -> Dict:
    res = requests.get(url, params=params, headers={"Authorization": f'Bearer {REENIO_API_KEY}'})

    if res.status_code != 200:
        raise CustomError("Error during Reenio fetching", f'{res.status_code}')

    return res.json()


def reenio_reservations(start: datetime, end: datetime) -> List[Dict]:
    """
    Reservations on the watched services (Tours, První projekty) starting in [start, end). Reenio pages with a
    nextPage URL.
    """
    services = {**TOUR_SERVICES, **FIRST_PROJECT_SERVICES}

    if not services or not REENIO_API_KEY:
        return []

    url = f'{REENIO_API_URL}/reservation'
    params = {"start": start.astimezone(PRAGUE).date().isoformat(),
              "end": (end.astimezone(PRAGUE) + timedelta(days=1)).date().isoformat(), "limit": 500}
    out = []

    while url:
        body = reenio_get(url, params)
        out += [r for r in body.get("list") or []
                if r.get("serviceId") in services and start <= parse_dt(r["start"]) < end]
        url = body.get("nextPage") if body.get("hasNextPage") else None
        params = None

    return out


def reenio_checked_in(reservations: List[Dict], start: datetime, end: datetime) -> Tuple[Dict[int, int], Dict[int, int]]:
    """
    (checked in, left without a state) - service id -> people (reservation capacity), for reservations starting in
    [start, end).
    """
    out, open_ = defaultdict(int), defaultdict(int)

    for r in reservations:
        if not start <= parse_dt(r["start"]) < end:
            continue

        if r.get("state") == REENIO_DONE_STATE:
            out[r["serviceId"]] += r.get("capacity") or 1
        elif r.get("state") == REENIO_NEW_STATE:
            open_[r["serviceId"]] += r.get("capacity") or 1

    return out, open_


def tour_funnel(members: List[Dict], reservations: List[Dict]) -> Dict:
    """
    People checked in on a Tour in the reservations -> of them with a Fabman account -> of them who started a paid
    package on or after the day of their first Tour. A person is the Reenio customer who booked; the e-mail from
    their Reenio record is matched to Fabman (case-insensitive) and never leaves this function. Extra people on a
    group reservation have no record of their own and are only counted.
    """
    first_tour, companions = {}, 0

    for r in reservations:
        customer = (r.get("customer") or {}).get("id")

        if r.get("serviceId") not in TOUR_SERVICES or r.get("state") != REENIO_DONE_STATE or not customer:
            continue

        day = parse_dt(r["start"]).astimezone(PRAGUE).date().isoformat()
        first_tour[customer] = min(day, first_tour.get(customer, day))
        companions += max((r.get("capacity") or 1) - 1, 0)

    by_email = {(m.get("emailAddress") or "").strip().lower(): m for m in members if m.get("emailAddress")}
    registered = paid = no_email = 0

    for customer, day in first_tour.items():
        detail = reenio_get(f'{REENIO_API_URL}/customer/{customer}').get("detail") or {}
        email = (detail.get("email") or "").strip().lower()

        if not email:
            no_email += 1
            continue

        member = by_email.get(email)

        if not member:
            continue

        registered += 1
        packages = (member.get("_embedded") or {}).get("memberPackages") or []

        if any(mp["package"] in MEMBER_PACKAGES and mp["fromDate"] >= day for mp in packages):
            paid += 1

    return {"tour": len(first_tour), "registered": registered, "paid": paid, "companions": companions,
            "no_email": no_email}


def trainings(members: List[Dict], courses: Dict[int, str], start: datetime, end: datetime) -> Dict[int, int]:
    """
    Course id -> trainings completed in the week (Fabman training date, a plain day).
    """
    first, last = start.astimezone(PRAGUE).date().isoformat(), (end - timedelta(seconds=1)).astimezone(PRAGUE).date().isoformat()
    out = defaultdict(int)

    for m in members:
        for t in (m.get("_embedded") or {}).get("trainings") or []:
            if first <= (t.get("date") or "") <= last and t.get("trainingCourse") in courses:
                out[t["trainingCourse"]] += 1

    return out


def memberships(members: List[Dict], packages: Dict[int, str], start: datetime, end: datetime) -> Dict:
    """
    Per kind of paid membership: packages held on the week's last day, of them new (not held the day before the
    week) and packages held the day before the week and no longer held. A member pays for every package they hold,
    so one holding two (Učedník JIC and Učedník KUMST, an upgrade whose old package has not run out yet) counts twice
    and the rows add up to the total of memberships; the number of people holding them is shown beside it. Day passes
    are counted as sold in the week instead. Mistr and Tovaryš are one kind across JIC and KUMST; Učedník is split by
    place.
    """
    before = (start - timedelta(days=1)).astimezone(PRAGUE).date().isoformat()
    first = start.astimezone(PRAGUE).date().isoformat()
    last = (end - timedelta(seconds=1)).astimezone(PRAGUE).date().isoformat()
    # kind -> {(member id, package id)}; a renewal of the same package is still one membership
    held_end, held_before = defaultdict(set), defaultdict(set)
    day_passes = 0

    for m in members:
        for mp in (m.get("_embedded") or {}).get("memberPackages") or []:
            if mp["package"] not in MEMBER_PACKAGES:
                continue

            kind = membership_kind(packages.get(mp["package"]) or "?")
            since, until = mp["fromDate"], mp.get("untilDate")

            if kind == DAY_PASS:
                day_passes += first <= since <= last
                continue

            if since <= last and (until is None or until >= last):
                held_end[kind].add((m["id"], mp["package"]))
            if since <= before and (until is None or until >= before):
                held_before[kind].add((m["id"], mp["package"]))

    kinds = [k for k in MEMBERSHIP_ORDER if k in held_end or k in held_before] \
        + sorted(k for k in set(held_end) | set(held_before) if k not in MEMBERSHIP_ORDER)
    all_end, all_before = set().union(*held_end.values()), set().union(*held_before.values())

    return {
        "kinds": [(k, len(held_end[k]), len(held_end[k] - held_before[k]), len(held_before[k] - held_end[k]))
                  for k in kinds],
        "total": len(all_end),
        "total_before": len(all_before),
        "people": len({member for member, _ in all_end}),
        "people_before": len({member for member, _ in all_before}),
        "day_passes": day_passes,
    }


def acquisition(members: List[Dict], courses: Dict[int, str], reservations: List[Dict], start: datetime,
                end: datetime) -> Dict:
    reenio, unchecked = reenio_checked_in(reservations, start, end)
    done = trainings(members, courses, start, end)

    return {
        "tours": [(label, reenio.get(i, 0)) for i, label in TOUR_SERVICES.items()],
        "first_projects": [(label, reenio.get(i, 0)) for i, label in FIRST_PROJECT_SERVICES.items()],
        "unchecked": [(f'Tour {label}', unchecked[i]) for i, label in TOUR_SERVICES.items() if unchecked.get(i)]
                     + [(f'První projekty {label}', unchecked[i]) for i, label in FIRST_PROJECT_SERVICES.items()
                        if unchecked.get(i)],
        "intro": sum(n for c, n in done.items() if c in INTRO_COURSES),
        "machine_trainings": sorted(((courses[c], n) for c, n in done.items() if c not in INTRO_COURSES),
                                    key=lambda x: -x[1]),
    }


def h(value: float) -> str:
    return f'{value:.1f}'.replace(".", ",") + " h"


def pct(part: float, whole: float) -> str:
    return f'{round(part / whole * 100)} %' if whole else "–"


def delta(now: float, before: float) -> str:
    """
    Week-on-week change as a small coloured line, empty when there is nothing to compare with.
    """
    if not before:
        return f'<span style="color:{MUTED}">minulý týden 0</span>' if now else ""

    change = round((now - before) / before * 100)
    colour = UP if change > 0 else DOWN if change < 0 else MUTED
    arrow = "▲" if change > 0 else "▼" if change < 0 else "●"

    return f'<span style="color:{colour}">{arrow} {"+" if change > 0 else ""}{change} %</span> ' \
           f'<span style="color:{MUTED}">proti minulému týdnu</span>'


TD = f'style="padding:6px 8px;border-bottom:1px solid {LINE}"'
TDR = f'style="padding:6px 8px;border-bottom:1px solid {LINE};text-align:right;white-space:nowrap"'
TH = 'style="padding:6px 8px;border-bottom:2px solid #999;text-align:left;font-size:12px;color:#555"'
THR = 'style="padding:6px 8px;border-bottom:2px solid #999;text-align:right;font-size:12px;color:#555"'
GRID = 'role="presentation" width="100%" cellpadding="0" cellspacing="0"'


def table(head: List[str], rows: List[List[str]]) -> str:
    th = "".join(f'<th {TH if i == 0 else THR}>{c}</th>' for i, c in enumerate(head))
    trs = "".join("<tr>" + "".join(f'<td {TD if i == 0 else TDR}>{c}</td>' for i, c in enumerate(r)) + "</tr>"
                  for r in rows)

    return f'<table {GRID} style="border-collapse:collapse;font-size:13px;margin:8px 0 24px">' \
           f'<tr>{th}</tr>{trs}</table>'


def bar(value: float, top: float, colour: str = ACCENT, height: int = 14) -> str:
    """
    A horizontal bar as nested table cells - the one kind of bar Outlook, Gmail and Apple Mail all draw alike.
    """
    width = max(round(value / top * 100), 1) if top and value else 0
    cell = f'height:{height}px;line-height:{height}px;font-size:1px'
    fill = f'<td width="{width}%" style="background:{colour};{cell}">&nbsp;</td>' if width else ""
    rest = f'<td style="background:{TRACK};{cell}">&nbsp;</td>' if width < 100 else ""

    return f'<table {GRID} style="border-collapse:collapse"><tr>{fill}{rest}</tr></table>'


def bar_rows(rows: List[Tuple[str, float, str, str]], colour: str = ACCENT) -> str:
    """
    (label, value, value as text, small note under the label) per row, bars scaled to the largest value.
    """
    top = max([v for _, v, _, _ in rows] or [0])
    trs = "".join(
        f'<tr><td style="padding:5px 10px 5px 0;width:34%;vertical-align:middle;font-size:13px">{label}'
        + (f'<div style="font-size:11px;color:{MUTED}">{note}</div>' if note else "")
        + f'</td><td style="padding:5px 0;vertical-align:middle">{bar(value, top, colour)}</td>'
          f'<td style="padding:5px 0 5px 10px;width:70px;text-align:right;vertical-align:middle;font-size:13px;'
          f'white-space:nowrap"><b>{shown}</b></td></tr>'
        for label, value, shown, note in rows)

    return f'<table {GRID} style="border-collapse:collapse;margin:6px 0 24px">{trs}</table>'


def kpi_tiles(tiles: List[Tuple[str, str, str]]) -> str:
    """
    (label, big value, change line) tiles in one row.
    """
    width = round(100 / len(tiles))
    tds = "".join(
        f'<td width="{width}%" style="padding:0 {6 if i < len(tiles) - 1 else 0}px 0 {6 if i else 0}px;'
        f'vertical-align:top"><div style="background:{TRACK};border-radius:8px;padding:12px 14px">'
        f'<div style="font-size:12px;color:{MUTED}">{label}</div>'
        f'<div style="font-size:26px;font-weight:700;color:{INK};margin:2px 0 4px">{value}</div>'
        f'<div style="font-size:11px">{line}</div></div></td>'
        for i, (label, value, line) in enumerate(tiles))

    return f'<table {GRID} style="border-collapse:collapse;margin:0 0 28px"><tr>{tds}</tr></table>'


def funnel(f: Dict) -> str:
    """
    Tour -> Fabman account -> paid package as bars narrowing to the right, each with its share of the Tour people.
    """
    steps = [("Přišli na Tour", f["tour"], "", INK),
             ("Registrovali se ve Fabmanu", f["registered"], pct(f["registered"], f["tour"]), ACCENT_SOFT),
             ("Koupili si členství", f["paid"], pct(f["paid"], f["tour"]), ACCENT)]
    trs = "".join(
        f'<tr><td style="padding:4px 10px 4px 0;width:34%;font-size:13px;vertical-align:middle">{label}</td>'
        f'<td style="padding:4px 0;vertical-align:middle">{bar(n, f["tour"], colour, 22)}</td>'
        f'<td style="padding:4px 0 4px 10px;width:90px;text-align:right;vertical-align:middle;white-space:nowrap">'
        f'<b style="font-size:16px">{n}</b>'
        + (f' <span style="font-size:12px;color:{MUTED}">{share}</span>' if share else "") + '</td></tr>'
        for label, n, share, colour in steps)

    return f'<table {GRID} style="border-collapse:collapse;margin:6px 0 24px">{trs}</table>'


def day_chart(by_day: Dict[int, float]) -> str:
    """
    Hours per weekday as columns; a column is a table cell with a height, which every email client respects.
    """
    tall = 70
    top = max(list(by_day.values()) or [0])
    cells, labels = [], []

    for d in range(7):
        value = by_day.get(d, 0.0)
        filled = round(value / top * tall) if top else 0
        column = f'<tr><td style="height:{filled}px;line-height:{filled}px;font-size:1px;' \
                 f'background:{ACCENT if d < 5 else ACCENT_SOFT}">&nbsp;</td></tr>' if filled else ""
        cells.append(
            f'<td style="width:14%;padding:0 4px;vertical-align:bottom;text-align:center">'
            f'<div style="font-size:11px;color:{MUTED};margin-bottom:2px">{h(value)[:-2]}</div>'
            f'<table {GRID} style="border-collapse:collapse">{column}'
            f'<tr><td style="height:2px;line-height:2px;font-size:1px;background:{LINE}">&nbsp;</td></tr></table></td>')
        labels.append(f'<td style="padding:4px 4px 0;text-align:center;font-size:12px;color:{MUTED}">{WEEKDAYS[d]}</td>')

    return f'<table {GRID} style="border-collapse:collapse;margin:6px 0 24px">' \
           f'<tr>{"".join(cells)}</tr><tr>{"".join(labels)}</tr></table>'


def heading(text: str, note: str = "") -> str:
    return f'<h3 style="margin:0 0 2px;font-size:16px;color:{INK}">{text}</h3>' \
           + (f'<p style="margin:0 0 6px;font-size:12px;color:{MUTED}">{note}</p>' if note else "")


def render(start: datetime, end: datetime, data: Dict, previous: Dict, acq: Dict, acq_prev: Dict,
           fun: Dict, mem: Dict, mem_prev: Dict) -> Tuple[str, str]:
    t, p = data["total"], previous["total"]
    first, last = start.astimezone(PRAGUE), (end - timedelta(seconds=1)).astimezone(PRAGUE)
    span = f'{first.day}. {first.month}. – {last.day}. {last.month}. {last.year}'
    tours, tours_prev = sum(n for _, n in acq["tours"]), sum(n for _, n in acq_prev["tours"])
    machine_trainings = sum(n for _, n in acq["machine_trainings"])
    subject = f'FabLab týden {span}: {tours} lidí na Tour, {h(t["hours"])} na strojích'

    since = (end - timedelta(weeks=FUNNEL_WEEKS)).astimezone(PRAGUE)
    funnel_note = f'Lidé odbavení na Tour za posledních {FUNNEL_WEEKS} týdnů ({since.day}. {since.month}. – ' \
                  f'{last.day}. {last.month}.) a kolik z nich už má účet ve Fabmanu a placené členství.'

    tiles = kpi_tiles([
        ("Lidí na Tour", str(tours), delta(tours, tours_prev)),
        ("Hodin na strojích", h(t["hours"])[:-2], delta(t["hours"], p["hours"])),
        ("Lidí na strojích", str(len(t["people"])), delta(len(t["people"]), len(p["people"]))),
    ])

    trained = ", ".join(f'{html.escape(name.split(" (")[0])} {n}' for name, n in acq["machine_trainings"])
    week_rows = [(f'Tour {html.escape(label)}', n, str(n), "") for label, n in acq["tours"]]
    week_rows += [(f'První projekty – {html.escape(label)}', n, str(n), "") for label, n in acq["first_projects"]]
    week_rows.append(("Školení na stroje", machine_trainings, str(machine_trainings), trained))

    member_rows = [(html.escape(kind), n, str(n),
                    f'<span style="color:{UP if joined else MUTED}">přibylo {joined}</span> · '
                    f'<span style="color:{DOWN if left else MUTED}">ubylo {left}</span>')
                   for kind, n, joined, left in mem["kinds"]]
    day_passes = f'Jednodenní přístup: <b>{mem["day_passes"]}</b> prodaných ' \
                 f'<span style="color:{MUTED}">(týden předtím {mem_prev["day_passes"]})</span>'
    member_note = f'Aktivní placená členství k {last.day}. {last.month}. – celkem {mem["total"]} členství ' \
                  f'u {mem["people"]} lidí (týden předtím {mem["total_before"]} u {mem["people_before"]} lidí).'

    group_rows = [(GROUP_LABELS[g], t[f'{g}_hours'], h(t[f'{g}_hours']), f'{len(t[f"{g}_people"])} lidí')
                  for g in GROUPS]

    cats = sorted(data["by_cat"].items(), key=lambda kv: -kv[1]["hours"])
    cat_rows = [(html.escape(CATEGORY_LABELS.get(c, c)), s["hours"], h(s["hours"]),
                 f'{s["sessions"]} sezení · {len(s["people"])} lidí · členové {h(s["member_hours"])} · '
                 f'tým a lektoři {h(s["internal_hours"])} · ostatní {h(s["other_hours"])}') for c, s in cats]

    machines = sorted(data["by_machine"].items(), key=lambda kv: -kv[1]["hours"])
    machine_rows = [[html.escape(data["names"].get(r, str(r))), str(s["sessions"]), str(len(s["people"])),
                     h(s["hours"]), h(s["active"])] for r, s in machines]

    notes = ['Tour a První projekty: rezervace ve stavu „proběhla“ v Reeniu. Školení: datum absolvování ve Fabmanu.',
             'Funnel: člověk je ten, kdo Tour rezervoval, a jeho e-mail z Reenia se dohledá ve Fabmanu. Registrace = '
             'má účet ve Fabmanu, členství = placený balíček (i jednodenní přístup) od dne Tour dál.'
             + (f' {fun["companions"]} dalších lidí přišlo s nimi ve skupině, ve funnelu nejsou.'
                if fun["companions"] else "")
             + (f' {fun["no_email"]} z nich nemá v Reeniu e-mail, ve Fabmanu je dohledat nejde.'
                if fun["no_email"] else "")]

    if acq["unchecked"]:
        notes.append("V Reeniu zůstalo ve stavu „nová“ (nikdo neodbavil): " + ", ".join(
            f'{html.escape(label)} {n}' for label, n in acq["unchecked"]) + " – v číslech výše to není.")

    notes += [
        'Členství: placené balíčky ve Fabmanu; Mistr a Tovaryš za JIC i KUMST dohromady. Kdo platí víc balíčků '
        'najednou, počítá se u každého z nich. „Přibylo“ jsou balíčky, které na začátku týdne neběžely, „ubylo“ ty, '
        'které běžely a na konci týdne už ne. Přechod mezi druhy se počítá u obou.',
        'Lektoři se do Fabmanu přihlašují i za projekty členů, jejich čas je u týmu.',
        '„Přihlášeno“ je doba od přihlášení po odhlášení stroje. „Řezalo/tisklo“ je doba, kdy stroj podle '
        'Fabmanu pracoval. Lasery Speedy 300 a 400 a 3D skener práci Fabmanu nehlásí, mají tam 0.']

    if data["left_on"]:
        notes.append(f'{data["left_on"]}× zůstal stroj přihlášený přes {MAX_SESSION_HOURS:g} h a většinu času '
                     f'nepracoval (zapomenuté odhlášení, výpadek proudu) – v hodinách to není. Dlouhé tisky, při '
                     f'kterých stroj pracoval, v hodinách jsou.')

    body = f'''<div style="background:#ffffff;padding:8px 0">
<div style="font-family:{FONT};color:{INK};max-width:680px;margin:0 auto;line-height:1.4">
<p style="margin:0;font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:{ACCENT};font-weight:700">FabLab Brno</p>
<h2 style="margin:0 0 2px;font-size:24px">Týden v dílně</h2>
<p style="margin:0 0 20px;color:{MUTED}">{span}</p>
{tiles}
{heading("Akvizice", funnel_note)}
{funnel(fun)}
{heading("Tento týden", "Odbavení v Reeniu a dokončená školení na stroje ve Fabmanu.")}
{bar_rows(week_rows)}
{heading("Placená členství", member_note)}
{bar_rows(member_rows).replace("margin:6px 0 24px", "margin:6px 0 8px")}
<p style="margin:0 0 28px;font-size:13px">{day_passes}</p>
{heading("Využití strojů podle dní", f"{t['sessions']} sezení, přihlášeno {h(t['hours'])}.")}
{day_chart(data["by_day"])}
{heading("Kdo stroje používal", "Hodiny přihlášení, pod tím počet lidí.")}
{bar_rows(group_rows)}
{heading("Podle typu stroje")}
{bar_rows(cat_rows)}
{heading("Podle stroje")}
{table(["", "Sezení", "Lidí", "Přihlášeno", "Řezalo/tisklo"], machine_rows)}
<p style="font-size:11px;color:{MUTED};line-height:1.5;border-top:1px solid {LINE};padding-top:12px">{"<br>".join(notes)}</p>
</div></div>'''

    return subject, body


def send(subject: str, body: str) -> None:
    res = requests.post(
        "https://api2.ecomailapp.cz/transactional/send-message",
        json={"message": {
            "subject": subject, "from_name": FROM_NAME, "from_email": FROM_EMAIL, "html": body,
            "to": [{"email": r} for r in RECIPIENTS]
        }},
        headers={"key": ECOMAIL_API_KEY, "Content-Type": "application/json"}
    )

    if res.status_code != 200:
        raise CustomError("Error during sending the usage report", f'{res.status_code}, {res.text[:300]}')


def usage_report(now: datetime = None) -> None:
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(PRAGUE)

    if SEND_HOUR != "any" and (local.weekday() != 0 or local.hour != int(SEND_HOUR)):
        print(f'Usage report: not the sending run ({local:%a %H:%M} Prague)')
        return

    if not DRY_RUN and not HTML_OUT and (not RECIPIENTS or not FROM_EMAIL or not ECOMAIL_API_KEY):
        raise CustomError("Usage report needs REPORT_RECIPIENTS, REPORT_FROM_EMAIL and ECOMAIL_API_KEY")

    members = fabman_get_all("/members", {"embed": ["memberPackages", "trainings"]})
    courses = {c["id"]: c["title"] for c in fabman_get_all("/training-courses", {})}
    groups = member_groups(members)
    names = {r["id"]: r["name"] for r in fabman_get_all("/resources", {})}

    start, end = report_week(now)
    data = collect(start, end, groups, names)
    previous = collect(*report_week(now, 2), groups, names)
    # One Reenio read covers the funnel window, which includes the report week and the one before it
    reservations = reenio_reservations(min(end - timedelta(weeks=FUNNEL_WEEKS), report_week(now, 2)[0]), end)
    acq = acquisition(members, courses, reservations, start, end)
    acq_prev = acquisition(members, courses, reservations, *report_week(now, 2))
    fun = tour_funnel(members, [r for r in reservations if parse_dt(r["start"]) >= end - timedelta(weeks=FUNNEL_WEEKS)])
    packages = {pk["id"]: pk.get("name") or "" for pk in fabman_get_all("/packages", {})}
    mem = memberships(members, packages, start, end)
    mem_prev = memberships(members, packages, *report_week(now, 2))
    subject, body = render(start, end, data, previous, acq, acq_prev, fun, mem, mem_prev)

    print(f'Usage report: {subject} | {len(MEMBER_PACKAGES)} paid packages, {len(INTERNAL_PACKAGES)} team packages, '
          f'{len(LECTOR_MEMBERS)} lecturers | left on {data["left_on"]} | funnel {fun["tour"]} > '
          f'{fun["registered"]} > {fun["paid"]}')

    if HTML_OUT:
        with open(HTML_OUT, "w", encoding="utf-8") as f:
            f.write(f'<!doctype html><meta charset="utf-8"><title>{html.escape(subject)}</title>{body}')
        print(f'Written to {HTML_OUT}')
        return

    if DRY_RUN:
        print(f'DRY RUN - would send to {len(RECIPIENTS)} recipients')
        return

    send(subject, body)
    print(f'Sent to {len(RECIPIENTS)} recipients')
