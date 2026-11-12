"""
Fabman and Ecomail reads behind the tools. Everything here works with full member records -
only aggregates leave this module, and those still go through gate.py.
"""
import os
import threading
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Union

import requests

import gate


FABMAN_API_URL = os.getenv("FABMAN_API_URL", "https://fabman.io/api/v1")
FABMAN_API_KEY = os.getenv("FABMAN_API_KEY", "")
ECOMAIL_API_URL = os.getenv("ECOMAIL_API_URL", "https://api2.ecomailapp.cz")
ECOMAIL_API_KEY = os.getenv("ECOMAIL_API_KEY", "")
CACHE_MINUTES = int(os.getenv("MCP_CACHE_MINUTES", "15"))
LOGS_CACHE_MINUTES = int(os.getenv("MCP_LOGS_CACHE_MINUTES", "60"))
MAX_ACTIVITY_DAYS = int(os.getenv("MCP_MAX_ACTIVITY_DAYS", "92"))
# a session left running for longer than this is somebody who forgot to switch off - it would swamp the hours
STALE_SESSION_DAYS = 7
PAGE_SIZE = 1000
TIMEOUT = 60

# Fixed explanations sent with the numbers. They go into the gate's vocabulary, like package and machine names.
NOTES = {
    "members": "members is unique people; someone with two of the packages is counted once there and once per package",
    "activity": "sessions are 'allowed' logs that ended in the window, doors included unless resource_ids narrows it. "
                "hours is time switched on, active_hours leaves idle time out - machines without power metering "
                "report everything as idle, so their active_hours is 0. stale_sessions ran over a week and are "
                "left out of the hours.",
    "cohort": "a cohort is the half-year the latest package of this kind started; 'came' is any Fabman activity "
              "after the package ended, doors included; the counts after 'finished' are out of finished",
    "newsletter": "active = a Fabman package valid today, inactive = a Fabman account without one, "
                  "non_members = subscribed but not in Fabman; matched by e-mail address",
}

_lock = threading.Lock()
_cache: Dict = {}


class DataError(Exception):
    """Safe to show to the model - never put a response body or a member in the message."""


def fabman_get(path: str, params: Dict = None) -> Union[List, Dict]:
    key = FABMAN_API_KEY if FABMAN_API_KEY.startswith("Bearer") else f'Bearer {FABMAN_API_KEY}'
    res = requests.get(f'{FABMAN_API_URL}{path}', params=params, headers={"Authorization": key}, timeout=TIMEOUT)

    if res.status_code != 200:
        raise DataError(f'Fabman answered {res.status_code} on {path}')

    return res.json()


def fabman_get_all(path: str, params: Dict = None) -> List[Dict]:
    items = []
    offset = 0

    while True:
        page = fabman_get(path, {**(params or {}), "limit": PAGE_SIZE, "offset": offset})
        items.extend(page)

        if len(page) < PAGE_SIZE:
            return items

        offset += PAGE_SIZE


def cached(name: str, minutes: int, load, refresh: bool = False):
    """
    One loader at a time; a failed load keeps the previous copy out of the answer rather than serving it stale.
    """
    with _lock:
        hit = _cache.get(name)

        if hit and not refresh and time.time() - hit[0] < minutes * 60:
            return hit[1]

        value = load()
        _cache[name] = (time.time(), value)

        # keep the per-window log copies from piling up
        for old in [k for k, v in _cache.items() if time.time() - v[0] > 6 * 3600]:
            del _cache[old]

        return value


def cache_age_minutes(name: str) -> int:
    hit = _cache.get(name)

    return int((time.time() - hit[0]) // 60) if hit else 0


def _load_fabman() -> Dict:
    members = fabman_get_all("/members", {"embed": "memberPackages"})
    packages = fabman_get_all("/packages")
    resources = fabman_get_all("/resources")

    gate.set_member_names(n for m in members for n in (m.get("firstName"), m.get("lastName")))
    gate.set_vocabulary(
        [p["name"] for p in packages] + [r["name"] for r in resources]
        + [mp["_embedded"]["package"]["name"] for m in members for mp in member_packages(m)]
        + list(NOTES.values())
    )

    return {"members": members, "packages": packages, "resources": resources}


def fabman(refresh: bool = False) -> Dict:
    return cached("fabman", CACHE_MINUTES, _load_fabman, refresh)


def member_packages(member: Dict) -> List[Dict]:
    return (member.get("_embedded") or {}).get("memberPackages") or []


def valid_on(member_package: Dict, day: str) -> bool:
    return member_package["fromDate"] <= day and (member_package["untilDate"] is None or member_package["untilDate"] >= day)


def last_activity(member: Dict) -> str:
    return (member.get("lastActivity") or {}).get("at") or ""


def parse_day(value: str = None) -> str:
    try:
        return date.fromisoformat(value).isoformat() if value else date.today().isoformat()

    except ValueError:
        raise DataError("dates are YYYY-MM-DD")


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def list_packages(refresh: bool = False) -> Dict:
    data = fabman(refresh)
    today = date.today().isoformat()
    counts = Counter()
    names = {p["id"]: p["name"] for p in data["packages"]}

    for m in data["members"]:
        if m.get("state") != "active":
            continue

        for package_id in {mp["package"] for mp in member_packages(m) if valid_on(mp, today)}:
            counts[package_id] += 1

    return {
        "on_date": today,
        "cache_age_minutes": cache_age_minutes("fabman"),
        "packages": [{"package_id": i, "name": n, "members_today": counts[i]} for i, n in sorted(names.items(), key=lambda x: x[1])],
    }


def list_resources(refresh: bool = False) -> Dict:
    data = fabman(refresh)

    return {
        "cache_age_minutes": cache_age_minutes("fabman"),
        "resources": [{"resource_id": r["id"], "name": r["name"]} for r in sorted(data["resources"], key=lambda x: x["name"])],
    }


def members_with_package(package_ids: List[int], on_date: str = None, refresh: bool = False) -> Dict:
    data = fabman(refresh)
    day = parse_day(on_date)
    wanted = set(package_ids)
    names = {}
    per_package = Counter()
    total = with_email = with_phone = 0

    for m in data["members"]:
        if m.get("state") != "active":
            continue

        hits = {mp["package"]: mp["_embedded"]["package"]["name"] for mp in member_packages(m)
                if mp["package"] in wanted and valid_on(mp, day)}

        if not hits:
            continue

        names.update(hits)
        per_package.update(hits.keys())
        total += 1
        with_email += bool((m.get("emailAddress") or "").strip())
        with_phone += bool((m.get("phone") or "").strip())

    return {
        "on_date": day,
        "cache_age_minutes": cache_age_minutes("fabman"),
        "members": total,
        "with_email": with_email,
        "with_phone": with_phone,
        "packages": [{"package_id": i, "name": names[i], "members": per_package[i]} for i in sorted(names, key=lambda x: names[x])],
        "note": NOTES["members"],
    }


def activity(date_from: str, date_to: str, resource_ids: List[int] = None) -> Dict:
    start, end = parse_day(date_from), parse_day(date_to)
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days

    if days < 0 or days > MAX_ACTIVITY_DAYS:
        raise DataError(f'the window has to be 0 to {MAX_ACTIVITY_DAYS} days')

    until = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    name = f'logs {start} {until}'
    logs = cached(name, LOGS_CACHE_MINUTES, lambda: fabman_get_all("/resource-logs", {
        "type": "allowed", "status": "complete", "from": start, "until": until, "order": "asc"
    }))
    names = {r["id"]: r["name"] for r in fabman()["resources"]}
    wanted = set(resource_ids or [])

    per_resource = defaultdict(lambda: {"sessions": 0, "members": set(), "seconds": 0, "active": 0})
    per_week = defaultdict(lambda: {"sessions": 0, "members": set()})
    everyone = set()
    sessions = stale = 0
    seconds = active_seconds = 0

    for lg in logs:
        if not lg.get("member") or not lg.get("stoppedAt") or (wanted and lg["resource"] not in wanted):
            continue

        stopped = parse_dt(lg["stoppedAt"])
        lasted = (stopped - parse_dt(lg["createdAt"])).total_seconds()
        active = max(lasted - (lg.get("idleDurationSeconds") or 0), 0)
        # Fabman's from/until select by the end of the session, so the week is the week it ended
        year, week, _ = stopped.isocalendar()

        sessions += 1
        everyone.add(lg["member"])

        row = per_resource[lg["resource"]]
        row["sessions"] += 1
        row["members"].add(lg["member"])

        if lasted > STALE_SESSION_DAYS * 86400:
            stale += 1

        else:
            seconds += lasted
            active_seconds += active
            row["seconds"] += lasted
            row["active"] += active

        row = per_week[f'{year}-W{week:02d}']
        row["sessions"] += 1
        row["members"].add(lg["member"])

    return {
        "date_from": start,
        "date_to": end,
        "cache_age_minutes": cache_age_minutes(name),
        "sessions": sessions,
        "unique_members": len(everyone),
        "hours": round(seconds / 3600, 1),
        "active_hours": round(active_seconds / 3600, 1),
        "stale_sessions": stale,
        "resources": [
            {"resource_id": i, "name": names.get(i, f'resource {i}'), "sessions": r["sessions"],
             "unique_members": len(r["members"]), "hours": round(r["seconds"] / 3600, 1),
             "active_hours": round(r["active"] / 3600, 1)}
            for i, r in sorted(per_resource.items(), key=lambda x: -x[1]["sessions"])
        ],
        "weeks": [{"week": w, "sessions": r["sessions"], "unique_members": len(r["members"])} for w, r in sorted(per_week.items())],
        "note": NOTES["activity"],
    }


def package_cohort(package_id: int, exclude_started_since: str = None, exclude_member_ids: List[int] = None,
                   refresh: bool = False) -> Dict:
    data = fabman(refresh)
    today = date.today()
    cutoff = parse_day(exclude_started_since) if exclude_started_since else None
    skip = set(exclude_member_ids or [])
    year_ago = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
    quarter_ago = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    package_name = None
    excluded = 0

    def empty():
        return {"members": 0, "still_running": 0, "finished": 0, "came_after_end": 0, "came_last_year": 0,
                "came_last_3_months": 0, "active_package_today": 0}

    total = empty()
    cohorts = defaultdict(empty)

    for m in data["members"]:
        mine = [mp for mp in member_packages(m) if mp["package"] == package_id]

        if not mine:
            continue

        latest = max(mine, key=lambda mp: mp["fromDate"])
        package_name = latest["_embedded"]["package"]["name"]

        if m["id"] in skip or (cutoff and latest["fromDate"] >= cutoff):
            excluded += 1
            continue

        started = date.fromisoformat(latest["fromDate"])
        ended = latest["untilDate"]
        seen = last_activity(m)

        for row in (total, cohorts[f'{started.year} H{1 if started.month <= 6 else 2}']):
            row["members"] += 1

            if ended is None or ended >= today.isoformat():
                row["still_running"] += 1
                continue

            row["finished"] += 1
            # lastActivity is a timestamp, the package end a date - "after" means a later day
            came_after = bool(seen) and seen[:10] > ended
            row["came_after_end"] += came_after
            row["came_last_year"] += came_after and seen >= year_ago
            row["came_last_3_months"] += came_after and seen >= quarter_ago
            row["active_package_today"] += any(valid_on(mp, today.isoformat()) for mp in member_packages(m))

    if package_name is None:
        raise DataError("nobody has ever had this package")

    return {
        "on_date": today.isoformat(),
        "cache_age_minutes": cache_age_minutes("fabman"),
        "package": {"package_id": package_id, "name": package_name},
        "excluded": excluded,
        "total": total,
        "cohorts": [{"cohort": c, **r} for c, r in sorted(cohorts.items())],
        "note": NOTES["cohort"],
    }


def _load_subscribers(list_id: int) -> List[Dict]:
    subscribers = []
    page = 1

    while True:
        res = requests.get(
            f'{ECOMAIL_API_URL}/lists/{list_id}/subscribers',
            params={"page": page, "per_page": PAGE_SIZE},
            headers={"key": ECOMAIL_API_KEY},
            timeout=TIMEOUT
        )

        if res.status_code != 200:
            raise DataError(f'Ecomail answered {res.status_code} on the subscriber list')

        body = res.json()
        rows = body.get("data") or []
        subscribers.extend(rows)

        if not rows or not body.get("next_page_url"):
            return subscribers

        page += 1


def newsletter_segments(list_id: int, refresh: bool = False) -> Dict:
    data = fabman(refresh)
    name = f'ecomail list {list_id}'
    subscribers = cached(name, CACHE_MINUTES, lambda: _load_subscribers(list_id), refresh)
    subscribed = {(s.get("email") or "").strip().lower() for s in subscribers if str(s.get("status")) == "1"}
    subscribed.discard("")
    today = date.today().isoformat()
    year_ago = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()

    def has_package(m):
        return any(valid_on(mp, today) for mp in member_packages(m))

    by_email = {}

    for m in data["members"]:
        email = (m.get("emailAddress") or "").strip().lower()
        known = by_email.get(email)

        # two Fabman accounts on one address: the one with a package, then the one seen later
        if email and (not known or (has_package(m), last_activity(m)) > (has_package(known), last_activity(known))):
            by_email[email] = m

    active = {"total": 0, "visited_last_year": 0}
    inactive = {"total": 0, "visited_last_year": 0}
    non_members = 0

    for email in subscribed:
        m = by_email.get(email)

        if not m:
            non_members += 1
            continue

        row = active if has_package(m) else inactive
        row["total"] += 1
        row["visited_last_year"] += last_activity(m) >= year_ago

    return {
        "list_id": list_id,
        "on_date": today,
        "cache_age_minutes": cache_age_minutes(name),
        "subscribed": len(subscribed),
        "active_members": active,
        "inactive_members": inactive,
        "non_members": non_members,
        "members_with_package_not_subscribed": sum(1 for e, m in by_email.items() if has_package(m) and e not in subscribed),
        "note": NOTES["newsletter"],
    }
