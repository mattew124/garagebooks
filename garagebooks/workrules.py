"""The rules for an expense that is work on the car (db.takes_work_date), shared by the Add and Edit form and the
import: which wheels is compulsory, work can't be done in the future, and further times exist only while some wheels
are still to be done."""

from datetime import datetime
from zoneinfo import ZoneInfo

from . import db, validation

FUTURE = "Work on the car can't be done in the future."


def some_wheels_left(wheels):
    """Whether some, but not all, of the wheels were done: only then is there a further time to record."""
    return 0 < len(wheels or []) < len(validation.WHEELS)


def apply(category, ticked_items, item_wheels, values, errors, tz):
    """Check a parsed expense's work fields, adding to `errors`, and drop from `values` what it doesn't ask for (the
    form hides it, so whatever it holds was typed for another choice). `ticked_items` are the service items ticked and
    `item_wheels` their {item id as text: wheels}."""
    if category is None or not db.takes_work_date(category):
        values.update(service_at=None, visits=[])
        errors.pop("service_date", None)
        errors.pop("visits", None)
        return
    items = [i for i in ticked_items if i["per_wheel"]] if category["name"] == db.SERVICE_CATEGORY else []
    done = [item_wheels.get(str(i["id"])) for i in items]
    if category["per_wheel"]:
        done.append(values.get("wheels"))
        if not values.get("wheels"):
            errors["wheels"] = "Tick which wheels were done."
    missing = [i["name"] for i in items if not item_wheels.get(str(i["id"]))]
    if missing:
        errors["service_item"] = f"Tick which wheels for {', '.join(missing)}."
    if not any(some_wheels_left(wheels) for wheels in done):
        values["visits"] = []
        errors.pop("visits", None)
    elif any(not visit["wheels"] for visit in values["visits"]):
        errors["visits"] = "Tick which wheels for each further time."
    _not_in_the_future(values, errors, tz)


def _not_in_the_future(values, errors, tz):
    zone = ZoneInfo(tz)
    today = datetime.now(zone).date()

    def later(moment):
        return moment is not None and moment.astimezone(zone).date() > today

    if later(values.get("service_at")):
        errors["service_date"] = FUTURE
    elif values.get("service_at") is None and "service_date" not in errors and later(values.get("occurred_at")):
        errors["date"] = FUTURE + " Set the service date to when it was done."
    if any(later(visit["service_at"]) for visit in values["visits"]):
        errors["visits"] = FUTURE
