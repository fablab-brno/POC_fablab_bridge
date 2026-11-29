"""
Weekly FabLab report - numbers only, sent to a few people through Ecomail.

First acquisition: people checked in on a Tour and on První projekty (Reenio) and trainings completed (Fabman).
Then usage: every Monday morning it reads last week's machine sessions (Monday to Sunday, Prague time) from Fabman and sends
one email: hours and sessions per machine category and per machine, and how many people used them, split by
Fabman packages into paying members, lecturers, the team and everybody else (partners, academies). The email never carries a name, an e-mail
address or a member id - it goes to people outside Fabman and sits in their mailboxes.

Lecturers (REPORT_LECTOR_MEMBERS, member ids) log in for the members they teach, so their time counts as member
usage and is shown as its own line. Paying members hold one of REPORT_MEMBER_PACKAGES, the team one of
REPORT_INTERNAL_PACKAGES; a team member who also pays is counted as the team.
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
# A session longer than this was left logged in (power cut, forgotten logout) - counted, but not in the hours.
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

GROUPS = ("member", "lector", "internal", "other")
GROUP_LABELS = {"member": "Platící členové", "lector": "Lektoři *", "internal": "Tým",
                "other": "Partneři, akademie a ostatní"}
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
        return "lector"

    held = {g for g, start, until in groups.get(member_id, []) if start <= day and (until is None or until >= day)}

    return "internal" if "internal" in held else "member" if "member" in held else "other"


def empty_stats() -> Dict:
    return {"sessions": 0, "hours": 0.0, "active": 0.0, "people": set(),
            **{f'{g}_hours': 0.0 for g in GROUPS}, **{f'{g}_people': set() for g in GROUPS}}


def collect(start: datetime, end: datetime, groups: Dict, names: Dict[int, str]) -> Dict:
    logs = fabman_get_all("/resource-logs", {
        "type": "allowed", "status": "complete", "order": "asc",
        "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": end.strftime("%Y-%m-%dT%H:%M:%SZ")
    })

    total, by_cat, by_machine = empty_stats(), defaultdict(empty_stats), defaultdict(empty_stats)
    by_day = defaultdict(float)
    left_on = 0

    for lg in logs:
        rid, member = lg.get("resource"), lg.get("member")

        if rid not in MACHINES or rid in NEVER_ASK or not member or not lg.get("stoppedAt"):
            continue

        started, stopped = parse_dt(lg["createdAt"]), parse_dt(lg["stoppedAt"])
        lasted = (stopped - started).total_seconds()

        if lasted > MAX_SESSION_HOURS * 3600:
            left_on += 1
            continue

        hours = lasted / 3600
        active = max(lasted - (lg.get("idleDurationSeconds") or 0), 0) / 3600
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


def reenio_checked_in(start: datetime, end: datetime) -> Tuple[Dict[int, int], Dict[int, int]]:
    """
    (checked in, left without a state) - service id -> people (reservation capacity) on the watched services, for
    reservations starting in [start, end). Reenio pages with a nextPage URL.
    """
    services = {**TOUR_SERVICES, **FIRST_PROJECT_SERVICES}
    out, open_ = defaultdict(int), defaultdict(int)

    if not services or not REENIO_API_KEY:
        return out, open_

    url = f'{REENIO_API_URL}/reservation'
    params = {"start": start.astimezone(PRAGUE).date().isoformat(),
              "end": (end.astimezone(PRAGUE) + timedelta(days=1)).date().isoformat(), "limit": 500}

    while url:
        res = requests.get(url, params=params, headers={"Authorization": f'Bearer {REENIO_API_KEY}'})

        if res.status_code != 200:
            raise CustomError("Error during Reenio fetching", f'{res.status_code}')

        body = res.json()

        for r in body.get("list") or []:
            if r.get("serviceId") not in services or not start <= parse_dt(r["start"]) < end:
                continue

            if r.get("state") == REENIO_DONE_STATE:
                out[r["serviceId"]] += r.get("capacity") or 1
            elif r.get("state") == REENIO_NEW_STATE:
                open_[r["serviceId"]] += r.get("capacity") or 1

        url = body.get("nextPage") if body.get("hasNextPage") else None
        params = None

    return out, open_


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


def acquisition(members: List[Dict], courses: Dict[int, str], start: datetime, end: datetime) -> Dict:
    reenio, unchecked = reenio_checked_in(start, end)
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


def change(now: float, before: float) -> str:
    if not before:
        return ""

    pct = round((now - before) / before * 100)

    return f' <span style="color:#666">({"+" if pct >= 0 else ""}{pct} % proti předchozímu týdnu)</span>'


TD = 'style="padding:6px 8px;border-bottom:1px solid #e4e4e4"'
TDR = 'style="padding:6px 8px;border-bottom:1px solid #e4e4e4;text-align:right"'
TH = 'style="padding:6px 8px;border-bottom:2px solid #999;text-align:left;font-size:12px;color:#555"'
THR = 'style="padding:6px 8px;border-bottom:2px solid #999;text-align:right;font-size:12px;color:#555"'


def table(head: List[str], rows: List[List[str]]) -> str:
    th = "".join(f'<th {TH if i == 0 else THR}>{c}</th>' for i, c in enumerate(head))
    trs = "".join("<tr>" + "".join(f'<td {TD if i == 0 else TDR}>{c}</td>' for i, c in enumerate(r)) + "</tr>"
                  for r in rows)

    return f'<table style="border-collapse:collapse;width:100%;font-size:14px;margin:8px 0 24px">' \
           f'<tr>{th}</tr>{trs}</table>'


def render(start: datetime, end: datetime, data: Dict, previous: Dict, acq: Dict, acq_prev: Dict) -> Tuple[str, str]:
    t, p = data["total"], previous["total"]
    first, last = start.astimezone(PRAGUE), (end - timedelta(seconds=1)).astimezone(PRAGUE)
    span = f'{first.day}. {first.month}. – {last.day}. {last.month}. {last.year}'
    tours, tours_prev = sum(n for _, n in acq["tours"]), sum(n for _, n in acq_prev["tours"])
    machine_trainings = sum(n for _, n in acq["machine_trainings"])
    subject = f'FabLab týden {span}: {tours} lidí na Tour, {h(t["hours"])} na strojích'

    acq_rows = [[f'Tour - {html.escape(label)}', str(n)] for label, n in acq["tours"]]
    acq_rows.append(["<b>Tour celkem</b>", f'<b>{tours}</b>'])
    acq_rows.append(["Úvodní školení (Fabman)", str(acq["intro"])])
    acq_rows.append(["Školení na stroje (Fabman)", str(machine_trainings)])
    acq_rows += [[f'První projekty - {html.escape(label)}', str(n)] for label, n in acq["first_projects"]]
    trained = " · ".join(f'{html.escape(name.split(" (")[0])} {n}' for name, n in acq["machine_trainings"])

    groups = table(["", "Lidí", "Přihlášeno"], [
        [GROUP_LABELS[g], str(len(t[f'{g}_people'])), h(t[f'{g}_hours'])] for g in GROUPS
    ])

    cats = sorted(data["by_cat"].items(), key=lambda kv: -kv[1]["hours"])
    cat_rows = [[html.escape(CATEGORY_LABELS.get(c, c)), str(s["sessions"]), str(len(s["people"])), h(s["hours"]),
                 h(s["member_hours"] + s["lector_hours"]), h(s["internal_hours"]), h(s["other_hours"])] for c, s in cats]

    machines = sorted(data["by_machine"].items(), key=lambda kv: -kv[1]["hours"])
    machine_rows = [[html.escape(data["names"].get(r, str(r))), str(s["sessions"]), str(len(s["people"])),
                     h(s["hours"]), h(s["active"])] for r, s in machines]

    days = " · ".join(f'{WEEKDAYS[d]} {h(data["by_day"].get(d, 0.0))}' for d in range(7))

    notes = ['Tour a První projekty: rezervace ve stavu „proběhla“ v Reeniu. Školení: datum absolvování ve Fabmanu.']

    if acq["unchecked"]:
        notes.append("V Reeniu zůstalo ve stavu „nová“ (nikdo neodbavil): " + ", ".join(
            f'{html.escape(label)} {n}' for label, n in acq["unchecked"]) + " - v číslech výše to není.")

    notes += [
             '* Lektoři (např. První projekty CNC) se do Fabmanu přihlašují za projekty členů, proto se jejich čas '
             'počítá jako využití členy.',
             '„Přihlášeno“ je doba od přihlášení po odhlášení stroje. „Řezalo/tisklo“ je doba, kdy stroj podle '
             'Fabmanu pracoval. Lasery Speedy 300 a 400 a 3D skener práci Fabmanu nehlásí, mají tam 0.']

    if data["left_on"]:
        notes.append(f'{data["left_on"]}× zůstal stroj přihlášený přes {MAX_SESSION_HOURS:g} h (zapomenuté '
                     f'odhlášení, výpadek proudu) - v hodinách to není.')

    body = f'''<div style="font-family:Segoe UI,Arial,sans-serif;color:#1a1a1a;max-width:680px">
<h2 style="margin:0 0 4px">FabLab týden</h2>
<p style="margin:0 0 20px;color:#666">{span}</p>
<h3 style="margin:0 0 6px">Akvizice</h3>
<p style="font-size:16px;margin:0 0 6px"><b>{tours} lidí</b> prošlo Tour{change(tours, tours_prev)}</p>
{table(["", "Lidí"], acq_rows)}
<p style="margin:-16px 0 24px;color:#666;font-size:13px">{trained}</p>
<h3 style="margin:0 0 6px">Využití strojů</h3>
<p style="font-size:16px;margin:0 0 6px"><b>{h(t["hours"])}</b> na strojích{change(t["hours"], p["hours"])}</p>
<p style="margin:0 0 6px">{t["sessions"]} sezení, {len(t["people"])} lidí{change(len(t["people"]), len(p["people"]))}</p>
<p style="margin:0 0 20px;color:#666;font-size:13px">{days}</p>
<h3 style="margin:0">Kdo</h3>
{groups}
<h3 style="margin:0">Podle typu stroje</h3>
{table(["", "Sezení", "Lidí", "Přihlášeno", "Členové a lektoři", "Tým", "Ostatní"], cat_rows)}
<h3 style="margin:0">Podle stroje</h3>
{table(["", "Sezení", "Lidí", "Přihlášeno", "Řezalo/tisklo"], machine_rows)}
<p style="font-size:12px;color:#666;line-height:1.5">{"<br>".join(notes)}</p>
</div>'''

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
    acq = acquisition(members, courses, start, end)
    acq_prev = acquisition(members, courses, *report_week(now, 2))
    subject, body = render(start, end, data, previous, acq, acq_prev)

    print(f'Usage report: {subject} | {len(MEMBER_PACKAGES)} paid packages, {len(INTERNAL_PACKAGES)} team packages, '
          f'{len(LECTOR_MEMBERS)} lecturers | left on {data["left_on"]}')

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
