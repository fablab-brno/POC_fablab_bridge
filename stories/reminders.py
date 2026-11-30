"""
Reminder emails for people who came close to FabLab but did not become members. Two series, sent once a day:

* Tour - N days after someone's first Tour (Reenio, reservation checked in), if they hold no paid membership since.
* Registration - N days after a Fabman account was created, if the account never held a paid membership. People
  who were on a Tour lately get the Tour series instead, never both.

The emails are Ecomail transactional templates (texts are edited in Ecomail), sent to one person at a time - no
Ecomail lists or automations. A step is sent on its day only, so the scheduler keeps no record of what it sent and a
second run on the same day sends nothing new. Before every email it checks again that the person has not paid.

Nobody is emailed who opted out through the link in an email (Postgres table reminder_opt_outs, written by the
bridge, keyed by a SHA-256 of the address), who is unsubscribed or bounced in the main Ecomail list, who belongs to
the team or lecturers, or who has no e-mail. The log carries counts only, never an address or a name.
"""
import hashlib
import hmac
import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

import requests

from project_stories import PRAGUE, CustomError, env_ids, fabman_get_all, parse_dt

ECOMAIL_API_URL = "https://api2.ecomailapp.cz"
ECOMAIL_API_KEY = os.getenv("ECOMAIL_API_KEY")
REENIO_API_URL = os.getenv("REENIO_API_URL", "https://reenio.cz/cs/api/v1/admin")
REENIO_API_KEY = os.getenv("REENIO_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
# The bridge's SECRET_KEY - signs the opt-out link the bridge checks
LINK_SECRET = os.getenv("REMINDERS_LINK_SECRET")
OPT_OUT_BASE = os.getenv("REMINDERS_OPT_OUT_URL", "https://pocfablabbridge-production.up.railway.app/reminders/opt-out")

FROM_EMAIL = os.getenv("REMINDERS_FROM_EMAIL", "info@fablabbrno.cz")
FROM_NAME = os.getenv("REMINDERS_FROM_NAME", "FabLab Brno")
REPLY_TO = os.getenv("REMINDERS_REPLY_TO", "info@fablabbrno.cz")

# "service id:label" pairs, same as REPORT_TOUR_SERVICES on the weekly report
TOUR_SERVICES = dict(
    (int(i), label) for i, label in
    (x.split(":", 1) for x in os.getenv("REMINDERS_TOUR_SERVICES", os.getenv("REPORT_TOUR_SERVICES", "")).split(",")
     if ":" in x)
)
REENIO_DONE_STATE = int(os.getenv("REPORT_REENIO_DONE_STATE", "4"))
PAID_PACKAGES = set(env_ids("REPORT_MEMBER_PACKAGES"))
TEAM_PACKAGES = set(env_ids("REPORT_INTERNAL_PACKAGES"))
LECTORS = set(env_ids("REPORT_LECTOR_MEMBERS"))
# Unsubscribed or bounced in this Ecomail list (the newsletter) - no reminders either
NEWSLETTER_LIST = os.getenv("REMINDERS_NEWSLETTER_LIST_ID", "9")


def steps(series: str, default_days: str) -> List[Tuple[int, str, str]]:
    """
    (days after, Ecomail template id, subject) per step. REMINDERS_<SERIES>_DAYS="3,10,30",
    REMINDERS_<SERIES>_TEMPLATES="123,124,125", REMINDERS_<SERIES>_SUBJECTS="a|b|c". A step without a template id
    is skipped (and logged), so the series can go live one email at a time.
    """
    days = [int(d) for d in os.getenv(f'REMINDERS_{series}_DAYS', default_days).split(",") if d.strip()]
    templates = [t.strip() for t in os.getenv(f'REMINDERS_{series}_TEMPLATES', "").split(",")]
    subjects = [s.strip() for s in os.getenv(f'REMINDERS_{series}_SUBJECTS', "").split("|")]

    return [(d, templates[i] if i < len(templates) else "", subjects[i] if i < len(subjects) else "")
            for i, d in enumerate(days)]


TOUR_STEPS = steps("TOUR", "3,10,30")
REGISTRATION_STEPS = steps("REGISTRATION", "3,10")
# A Tour this many days before a registration puts the person in the Tour series instead
TOUR_WINS_DAYS = max([d for d, _, _ in TOUR_STEPS] or [0]) + 15

SEND_HOUR = os.getenv("REMINDERS_SEND_HOUR", "10")
DRY_RUN = str(os.getenv("REMINDERS_DRY_RUN", "true")).lower() in ["1", "true"]
# Test mode: one email per step goes to this address instead (with a real person's merge tags), nobody else gets one
TEST_EMAIL = os.getenv("REMINDERS_TEST_EMAIL")


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def opt_out_url(email: str) -> str:
    hashed = email_hash(email)
    sig = hmac.new(LINK_SECRET.encode(), f'reminders-opt-out:{hashed}'.encode(), hashlib.sha256).hexdigest()[:32]

    return f'{OPT_OUT_BASE}?h={hashed}&sig={sig}'


def opted_out() -> Set[str]:
    if not DATABASE_URL:
        if DRY_RUN:
            print("Reminders: no DATABASE_URL, dry run goes on without opt-outs")
            return set()

        raise CustomError("Reminders need DATABASE_URL (the opt-outs)")

    import psycopg2

    with psycopg2.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute("""CREATE TABLE IF NOT EXISTS reminder_opt_outs (
            email_hash TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
        cur.execute("SELECT email_hash FROM reminder_opt_outs")

        return {row[0] for row in cur.fetchall()}


def newsletter_blocked(email: str) -> bool:
    """
    Unsubscribed, complained or hard-bounced in the newsletter list. An address Ecomail does not know is fine.
    """
    res = requests.get(f'{ECOMAIL_API_URL}/subscribers/{email}', headers={"key": ECOMAIL_API_KEY})

    if res.status_code == 404:
        return False

    if res.status_code != 200:
        raise CustomError("Error during Ecomail subscriber lookup", f'{res.status_code}')

    sub = res.json().get("subscriber") or {}
    in_list = (sub.get("lists") or {}).get(NEWSLETTER_LIST) or {}

    return bool(sub.get("bounced_hard")) or in_list.get("status") in (2, 4, 5) or bool(in_list.get("unsubscribed_at"))


def reenio_get(url: str, params: Dict = None) -> Dict:
    res = requests.get(url, params=params, headers={"Authorization": f'Bearer {REENIO_API_KEY}'})

    if res.status_code != 200:
        raise CustomError("Error during Reenio fetching", f'{res.status_code}')

    return res.json()


def first_tours(since: date, until: date) -> Dict[int, Tuple[str, str]]:
    """
    Reenio customer id -> (day of their first checked-in Tour, Tour label), for Tours in [since, until].
    Reenio refuses long ranges, so it is read a month at a time.
    """
    out = {}
    start = since

    while start <= until:
        end = min(start + timedelta(days=31), until + timedelta(days=1))
        url, params = f'{REENIO_API_URL}/reservation', {"start": start.isoformat(), "end": end.isoformat(), "limit": 500}

        while url:
            body = reenio_get(url, params)

            for r in body.get("list") or []:
                customer = (r.get("customer") or {}).get("id")

                if r.get("serviceId") not in TOUR_SERVICES or r.get("state") != REENIO_DONE_STATE or not customer:
                    continue

                day = parse_dt(r["start"]).astimezone(PRAGUE).date().isoformat()

                if customer not in out or day < out[customer][0]:
                    out[customer] = (day, TOUR_SERVICES[r["serviceId"]])

            url, params = (body.get("nextPage") if body.get("hasNextPage") else None), None

        start = end

    return out


def customer(customer_id: int) -> Dict:
    return reenio_get(f'{REENIO_API_URL}/customer/{customer_id}').get("detail") or {}


def packages(member: Dict) -> List[Dict]:
    return (member.get("_embedded") or {}).get("memberPackages") or []


def is_team(member: Dict) -> bool:
    return member["id"] in LECTORS or any(mp["package"] in TEAM_PACKAGES for mp in packages(member))


def paid_since(member: Dict, day: str) -> bool:
    """
    Holds or held a paid package (day passes too) on or after `day`.
    """
    return any(mp["package"] in PAID_PACKAGES and (mp.get("untilDate") is None or mp["untilDate"] >= day)
               for mp in packages(member))


def send(email: str, template: str, subject: str, merge: Dict[str, str]) -> None:
    message = {
        "template_id": int(template), "from_name": FROM_NAME, "from_email": FROM_EMAIL, "reply_to": REPLY_TO,
        "to": [{"email": email}],
        "global_merge_vars": [{"name": k, "content": v} for k, v in merge.items()],
    }

    if subject:
        message["subject"] = subject

    res = requests.post(f'{ECOMAIL_API_URL}/transactional/send-template', json={"message": message},
                        headers={"key": ECOMAIL_API_KEY, "Content-Type": "application/json"})

    if res.status_code != 200:
        raise CustomError("Error during sending a reminder", f'{res.status_code}, {res.text[:300]}')


def reminders(now: datetime = None) -> None:
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(PRAGUE)

    if SEND_HOUR != "any" and local.hour != int(SEND_HOUR):
        print(f'Reminders: not the sending run ({local:%a %H:%M} Prague)')
        return

    if not DRY_RUN and not (ECOMAIL_API_KEY and LINK_SECRET):
        raise CustomError("Reminders need ECOMAIL_API_KEY and REMINDERS_LINK_SECRET")

    today = local.date()
    members = fabman_get_all("/members", {"embed": ["memberPackages"]})
    by_email = {m["emailAddress"].strip().lower(): m for m in members if m.get("emailAddress")}
    blocked = opted_out()
    stats = defaultdict(int)
    planned = []  # (series, step number, email, template, subject, merge tags)

    # ---- Tour series
    tour_days = [d for d, _, _ in TOUR_STEPS]
    tours = first_tours(today - timedelta(days=max(tour_days + [0]) + TOUR_WINS_DAYS), today - timedelta(days=1))
    recent_tour_emails = set()

    for cid, (day, label) in tours.items():
        age = (today - date.fromisoformat(day)).days
        step = next((i for i, (d, _, _) in enumerate(TOUR_STEPS) if d == age), None)

        if step is None and age > TOUR_WINS_DAYS:
            continue

        detail = customer(cid)
        email = (detail.get("email") or "").strip().lower()

        if not email:
            stats["tour: no e-mail"] += step is not None
            continue

        recent_tour_emails.add(email)

        if step is None:
            continue

        member = by_email.get(email)

        if member and (is_team(member) or paid_since(member, day)):
            stats[f'tour {step + 1}: member already'] += 1
            continue

        _, template, subject = TOUR_STEPS[step]
        tour_day = date.fromisoformat(day)
        planned.append(("tour", step + 1, email, template, subject, {
            "FIRST_NAME": detail.get("firstName") or "",
            "TOUR_DATE": f'{tour_day.day}. {tour_day.month}.',
            "TOUR_PLACE": label,
            "HAS_ACCOUNT": "ano" if member else "",
        }))

    # ---- Registration series
    for m in members:
        email = (m.get("emailAddress") or "").strip().lower()
        created = (m.get("createdAt") or "")[:10]

        if not email or not created:
            continue

        age = (today - parse_dt(m["createdAt"]).astimezone(PRAGUE).date()).days
        step = next((i for i, (d, _, _) in enumerate(REGISTRATION_STEPS) if d == age), None)

        if step is None:
            continue

        if is_team(m) or any(mp["package"] in PAID_PACKAGES for mp in packages(m)):
            stats[f'registration {step + 1}: member already'] += 1
            continue

        if email in recent_tour_emails:
            stats[f'registration {step + 1}: in the Tour series'] += 1
            continue

        _, template, subject = REGISTRATION_STEPS[step]
        planned.append(("registration", step + 1, email, template, subject, {"FIRST_NAME": m.get("firstName") or ""}))

    # ---- Opt-outs and the newsletter list, then send
    for series, number, email, template, subject, merge in planned:
        key = f'{series} {number}'

        if email_hash(email) in blocked:
            stats[f'{key}: opted out'] += 1
            continue

        if ECOMAIL_API_KEY and newsletter_blocked(email):
            stats[f'{key}: unsubscribed in Ecomail'] += 1
            continue

        if not template:
            stats[f'{key}: no template yet'] += 1
            continue

        if DRY_RUN:
            stats[f'{key}: would send'] += 1
            continue

        if TEST_EMAIL:
            # One email per step to the test address; its opt-out link switches off the test address, not the person
            if stats[f'{key}: sent to test address']:
                continue

            send(TEST_EMAIL, template, subject, {**merge, "OPT_OUT_URL": opt_out_url(TEST_EMAIL)})
            stats[f'{key}: sent to test address'] += 1
            continue

        send(email, template, subject, {**merge, "OPT_OUT_URL": opt_out_url(email)})
        stats[f'{key}: sent'] += 1

    print(f'Reminders {today}{" DRY RUN" if DRY_RUN else ""}{" TEST" if TEST_EMAIL else ""}: '
          + (", ".join(f'{k} {v}' for k, v in sorted(stats.items())) or "nobody today"))
