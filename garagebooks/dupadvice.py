"""What to do with a possible duplicate met on the import page: skip the file, attach it, or import it on its own.

The import finds saved expenses with the same amount near the same day (db.find_duplicates). That says "possible"; this
says what is the same and what differs, and which action follows, so the owner isn't left to compare by eye."""

import re
from zoneinfo import ZoneInfo

SKIP, ATTACH, MERGE, DIFFERENT = "skip", "attach", "merge", "different"


def _name(vendor):
    return re.sub(r"[^a-z0-9]", "", (vendor or "").lower())


def _same_vendor(a, b):
    """A blank vendor matches any; else one name equals or starts the other ('Example Garage' and 'Example Garage Pty Ltd')."""
    a, b = _name(a), _name(b)
    return not a or not b or a.startswith(b) or b.startswith(a)


def _day(when):
    return f"{when.day} {when:%b %Y}"


def advise(found, saved, tz):
    """-> {verdict, action, detail} for a file that says `found` ({date, amount, category, vendor, odometer_km}, any may
    be None) beside the saved expense `saved` (a db row). Attaching a file puts it on the expense (as its invoice when
    it has none, else as an extra document) and fills a blank odometer and vendor, nothing else, so those are the only
    things a file can add to an expense that has an invoice.
      skip       nothing differs and the file adds nothing: safe to skip
      attach     the expense has no invoice: attach the file to it
      merge      the expense has an invoice but the file adds an odometer or vendor: attach it
      different  something differs, or the file couldn't be read in full: open it and decide"""
    differs = []
    if found["date"] and found["date"] != saved["occurred_at"].astimezone(ZoneInfo(tz)).date():
        differs.append(f"date ({_day(found['date'])} here, {_day(saved['occurred_at'].astimezone(ZoneInfo(tz)))} saved)")
    if found["amount"] is not None and found["amount"] != saved["amount"]:
        differs.append(f"amount ({found['amount']:.2f} here, {saved['amount']:.2f} saved)")
    if found["category"] and found["category"] != saved["category"]:
        differs.append(f"category ({found['category']} here, {saved['category']} saved)")
    if not _same_vendor(found["vendor"], saved["vendor"]):
        differs.append(f"vendor ({found['vendor']} here, {saved['vendor']} saved)")
    unread = [f for f in ("date", "amount", "category") if found[f] is None]
    shows = f"Differs in {', '.join(differs)}." if differs else ""
    if unread and not differs:
        shows = f"Couldn't read the {', '.join(unread)} from the file, so it can't be called an exact match."
    if not (saved["invoice_url"] or saved["invoice_path"]):
        return {"verdict": ATTACH, "action": "Attach this file to it: the saved expense has no invoice yet.", "detail": shows}
    if differs or unread:
        return {"verdict": DIFFERENT, "detail": shows, "action":
                "Open it to compare. If it is the same bill, attach this file to it; if not, import this file on its own."}
    adds = []
    if found["odometer_km"] and saved["odometer_km"] is None:
        adds.append("odometer")
    if found["vendor"] and not (saved["vendor"] or "").strip():
        adds.append("vendor")
    if adds:
        return {"verdict": MERGE, "detail": "",
                "action": f"Attach this file to it as an extra document: it also fills in the blank {' and '.join(adds)}."}
    return {"verdict": SKIP, "detail": "",
            "action": "Exact match, so safe to skip: same date, amount, category and vendor, and it already has an invoice."}
