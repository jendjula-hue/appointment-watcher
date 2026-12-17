#!/usr/bin/env python3
"""
Cancellation watcher for Croatian consular appointments (kalendar.mvep.hr).

READ-ONLY: it only asks the site which days are open, the same way the public
booking page does before you fill in any form. It never books, changes or
cancels anything, and never touches your existing booking.

When it finds an open slot before the deadline, it sends a push notification
to your phone through ntfy (free app: https://ntfy.sh).

Usage:
  python3 watch_slots.py --topic YOUR-SECRET-TOPIC            # runs forever
  python3 watch_slots.py --topic YOUR-SECRET-TOPIC --once     # one check (for cron / GitHub Actions)
  python3 watch_slots.py --topic YOUR-SECRET-TOPIC --test-alert
"""
import argparse, calendar, datetime as dt, http.cookiejar, json, os, random, sys, time
import urllib.request
from zoneinfo import ZoneInfo

BASE = "https://kalendar.mvep.hr"
SERVICE_ID = 11            # Application for the Acquisition or Establishment of Croatian Citizenship
LOCATION_TERM = "Sydney"   # AUSTRALIA, Sydney, consulate general
SITE_TZ = ZoneInfo("Australia/Sydney")
BOOK_URL = f"{BASE}/reservations/?serviceid={SERVICE_ID}&languageId=en"
UA = "Mozilla/5.0 (personal appointment-availability checker; low frequency)"


class Site:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _req(self, path, payload=None):
        data = None
        headers = {"User-Agent": UA, "Accept": "application/json, text/html"}
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["X-Requested-With"] = "XMLHttpRequest"
            headers["Referer"] = BOOK_URL
        req = urllib.request.Request(BASE + path, data=data, headers=headers)
        with self.opener.open(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
        return json.loads(body) if payload is not None else body

    def start_session(self):
        # Opening the booking page selects the service for this session.
        self._req(f"/reservations/?serviceid={SERVICE_ID}&languageId=en")

    def location_id(self, term):
        recs = self._req("/api/locations/lookup", {"languageId": "en", "term": term}).get("records", [])
        if not recs:
            raise RuntimeError(f"No location matched {term!r}")
        for r in recs:
            if "sydney" in r["name"].lower():
                return r["id"], r["name"]
        return recs[0]["id"], recs[0]["name"]

    def unavailable_days(self, loc, year, month):
        recs = self._req("/api/reservations/unavailabledates",
                         {"locationId": loc, "year": year, "month": month}).get("records") or []
        return {dt.date(x["year"], x["month"], x["day"]) for x in recs}

    def slots(self, loc, day):
        recs = self._req("/api/reservations/availableslots",
                         {"locationId": loc, "reservationDate": day.isoformat()}).get("records") or []
        return [f'{s.get("startTimeString")} - {s.get("endTimeString")}' for s in recs]


def months_between(a, b):
    y, m = a.year, a.month
    while (y, m) <= (b.year, b.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def check(deadline):
    """Return list of (date, [slots]) open before the deadline."""
    s = Site()
    s.start_session()
    loc, name = s.location_id(LOCATION_TERM)
    today = dt.datetime.now(SITE_TZ).date()
    first = today + dt.timedelta(days=1)              # site allows booking from tomorrow
    last = min(deadline - dt.timedelta(days=1), today + dt.timedelta(days=180))
    found = []
    for y, m in months_between(first, last):
        blocked = s.unavailable_days(loc, y, m)
        time.sleep(1.5)                                # be gentle
        for d in range(1, calendar.monthrange(y, m)[1] + 1):
            day = dt.date(y, m, d)
            if first <= day <= last and day not in blocked:
                sl = s.slots(loc, day)
                time.sleep(1.5)
                if sl:
                    found.append((day, sl))
    return name, found


def notify(topic, title, msg, priority="urgent"):
    headers = {"Title": title, "Priority": priority, "Tags": "rotating_light",
               "Click": BOOK_URL, "User-Agent": UA}
    email = os.environ.get("ALERT_EMAIL")
    if email and priority == "urgent":
        headers["Email"] = email          # ntfy also sends a copy by email
        msg += f"\nBook here: {BOOK_URL}"
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=msg.encode(), headers=headers)
    urllib.request.urlopen(req, timeout=30).read()


def load_state(path):
    try:
        with open(path) as f:
            return set(json.load(f))
    except Exception:
        return set()


def save_state(path, seen):
    with open(path, "w") as f:
        json.dump(sorted(seen), f)


def run_once(a):
    name, found = check(a.deadline)
    stamp = dt.datetime.now(SITE_TZ).strftime("%a %d %b %H:%M %Z")
    if not found:
        print(f"[{stamp}] {name}: nothing before {a.deadline}")
        return
    seen = load_state(a.state)
    keys = {f"{d}|{s}" for d, sl in found for s in sl}
    new = keys - seen
    print(f"[{stamp}] {name}: OPEN -> " + "; ".join(f"{d}: {', '.join(sl)}" for d, sl in found))
    if new and a.topic:
        lines = [f"{d.strftime('%a %d %b %Y')}: {', '.join(sl)}" for d, sl in found]
        notify(a.topic, "Earlier appointment open! Book now",
               f"{name}\n" + "\n".join(lines) + "\nTap to open the booking page. Keep your May booking until the new one is confirmed.")
    if a.topic:
        save_state(a.state, seen | keys)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--topic", default=os.environ.get("NTFY_TOPIC"), help="your secret ntfy topic name")
    p.add_argument("--deadline", default="2027-02-10", type=dt.date.fromisoformat,
                   help="alert only for dates before this (YYYY-MM-DD)")
    p.add_argument("--every", type=float, default=10, help="minutes between checks (default 10, minimum 5)")
    p.add_argument("--once", action="store_true")
    p.add_argument("--test-alert", action="store_true")
    p.add_argument("--for-minutes", type=float, default=0,
                   help="with --once: keep checking every --every minutes for this long, then exit")
    p.add_argument("--state", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen_slots.json"))
    a = p.parse_args()
    if not a.topic:
        print("WARNING: no NTFY_TOPIC set, so no phone alerts will be sent. Add it under Settings > Secrets and variables > Actions.")
    if a.test_alert:
        notify(a.topic, "TEST - Earlier appointment open! Book now",
               "This is only a test. A real alert looks and sounds exactly like this.", "urgent")
        print("Test alert sent."); return
    if a.once:
        end = time.time() + a.for_minutes * 60
        while True:
            try:
                if os.path.exists(a.state):
                    os.remove(a.state)        # forget past alerts so an open slot re-alerts each check
                run_once(a)
            except Exception as e:
                print(f"check failed: {e}", file=sys.stderr)
            if time.time() + a.every * 60 > end:
                return
            time.sleep(a.every * 60)
    every = max(a.every, 5)
    errors = 0
    while True:
        try:
            run_once(a); errors = 0
        except Exception as e:
            errors += 1
            print(f"check failed ({errors}): {e}", file=sys.stderr)
            if errors == 6:
                try: notify(a.topic, "Watcher having trouble", f"Last error: {e}", "default")
                except Exception: pass
        time.sleep(every * 60 * random.uniform(0.85, 1.15))


if __name__ == "__main__":
    main()
