"""Where a car's figures come from: which cars there are, what the odometer read at some
moment, what charging cost.

TeslaMate is one optional source. Where it is installed and readable it answers for the cars
it tracks, from the three tables the app has always read (cars, positions, charging_processes),
read-only. Everything else is answered from what was entered by hand: odometer readings,
the odometer on an expense, and expenses in an 'energy' category (charging and fuel).

A feature asks here and never queries TeslaMate's tables itself, and it must cope with "no
answer": every function returns None (or an Answer with no value and the reason) when the
figure isn't known, never a zero that stands in for it.

TeslaMate is in one of four states (TeslaMate.state):
  ok           installed, readable, and a version the app was tested with
  absent       not installed in this database: nothing to configure, nothing missing
  untested     installed, but newer than the tested version: its figures are held back
  unavailable  installed, but it can't be read (permissions, a table that changed)
"""

import logging
from dataclasses import dataclass
from datetime import UTC
from decimal import Decimal

import psycopg

from . import compat

log = logging.getLogger(__name__)

OK, ABSENT, UNTESTED, UNAVAILABLE = "ok", "absent", "untested", "unavailable"


@dataclass(frozen=True)
class TeslaMate:
    state: str = ABSENT
    reason: str = ""          # why its figures are held back, for the log and the page
    charging: bool = False    # whether charging_processes can be read too (an older least-privilege role can't)
    migration: int | None = None   # TeslaMate's newest migration, when it is newer than the tested one

    @property
    def usable(self):
        return self.state == OK

    @property
    def installed(self):
        return self.state != ABSENT


@dataclass(frozen=True)
class Reading:
    km: float
    source: str               # "teslamate" or "manual"
    at: object = None         # when it was read (manual readings)


@dataclass(frozen=True)
class Answer:
    """A figure, or why there isn't one. `value` None means not known: never treat it as zero."""
    value: Decimal | None
    reason: str = ""


def _probe(conn, sql):
    """Run a query that returns nothing, in a savepoint. -> the error, or None when it ran."""
    try:
        with conn.transaction():
            conn.execute(sql)
        return None
    except psycopg.Error as exc:
        return exc


def detect(conn, allow_untested=False, confirmed=None):
    """Look at this database and say what state TeslaMate is in. Cheap: four queries that return no rows."""
    cars = _probe(conn, "SELECT id, name, vin, model FROM public.cars LIMIT 0")
    if isinstance(cars, psycopg.errors.UndefinedTable | psycopg.errors.InvalidSchemaName):
        return TeslaMate(ABSENT)
    positions = cars or _probe(conn, "SELECT car_id, date, odometer FROM public.positions LIMIT 0")
    if positions is not None:
        reason = f"TeslaMate's tables can't be read ({type(positions).__name__}: {str(positions).splitlines()[0]})"
        return TeslaMate(UNAVAILABLE, reason)
    charging = _probe(conn, "SELECT car_id, start_date, cost FROM public.charging_processes LIMIT 0") is None
    newest = compat.newest_migration(conn)
    held = compat.untested(newest)
    # Asked only when this image's own record falls short: a release can be confirmed after it is out.
    if held and confirmed and (record := confirmed()) is not None and newest <= record:
        held = None
    if held and not allow_untested:
        return TeslaMate(UNTESTED, held, charging, newest)
    return TeslaMate(OK, held or "", charging)


def sync_cars(conn, teslamate):
    """Give each TeslaMate car its row in our own car table. -> how many were added."""
    if not teslamate.usable:
        return 0
    try:
        with conn.transaction():
            return conn.execute("SELECT garagebooks.sync_teslamate_cars() AS n").fetchone()["n"]
    except psycopg.Error as exc:
        log.warning("TeslaMate's cars could not be read into the car list: %s", exc)
        return 0


_LINK = "(SELECT teslamate_car_id FROM garagebooks.car WHERE id = %(car)s)"


def odometer_at(conn, teslamate, car_id, when, manual=True):
    """The odometer (km) at `when`: TeslaMate's last position at or before it for a car it
    tracks, else (unless manual=False) the latest reading entered by hand at or before it.
    -> Reading, or None when nothing is known.

    positions.date is a naive UTC timestamp, so the aware `when` is converted to UTC first:
    comparing it as local time would be off by the UTC offset.
    """
    if teslamate.usable:
        try:
            with conn.transaction():
                row = conn.execute(
                    "SELECT odometer FROM public.positions "
                    f"WHERE car_id = {_LINK} AND odometer IS NOT NULL AND date <= (%(when)s AT TIME ZONE 'UTC') "
                    "ORDER BY date DESC LIMIT 1", {"car": car_id, "when": when}).fetchone()
            if row is not None:
                return Reading(round(row["odometer"], 1), "teslamate")
        except psycopg.Error as exc:
            log.warning("TeslaMate's odometer could not be read: %s", exc)
    if not manual:
        return None
    row = conn.execute(
        "SELECT km, at FROM ("
        " SELECT km, read_at AS at FROM garagebooks.odometer_reading WHERE car_id = %(car)s AND read_at <= %(when)s"
        " UNION ALL"
        " SELECT odometer_km, occurred_at FROM garagebooks.expense"
        "  WHERE car_id = %(car)s AND odometer_km IS NOT NULL AND occurred_at <= %(when)s"
        ") r ORDER BY at DESC, km DESC LIMIT 1", {"car": car_id, "when": when}).fetchone()
    return None if row is None else Reading(float(row["km"]), "manual", row["at"])


def position_at(conn, teslamate, car_id, when):
    """Where a car TeslaMate tracks was at `when`, a time known to the minute: its position nearest the middle of that
    minute, looking a minute before it to two after. -> (latitude, longitude), or None when TeslaMate has none then
    (or its coordinates have been blanked: 0, 0 is not a place)."""
    if not teslamate.usable:
        return None
    try:
        with conn.transaction():
            row = conn.execute(
                "SELECT latitude, longitude FROM public.positions "
                f"WHERE car_id = {_LINK} AND (latitude <> 0 OR longitude <> 0) "
                "AND date BETWEEN (%(when)s::timestamptz AT TIME ZONE 'UTC') - interval '1 minute' "
                "             AND (%(when)s::timestamptz AT TIME ZONE 'UTC') + interval '2 minutes' "
                "ORDER BY abs(extract(epoch FROM date - (%(when)s::timestamptz AT TIME ZONE 'UTC')) - 30) LIMIT 1",
                {"car": car_id, "when": when}).fetchone()
    except psycopg.Error as exc:
        log.warning("TeslaMate's position could not be read: %s", exc)
        return None
    return None if row is None else (row["latitude"], row["longitude"])


def charging_cost(conn, teslamate, car_id, start=None, end=None, include_manual=True):
    """What charging and fuel cost a car, optionally between two moments (start inclusive, end
    exclusive): 'energy' expenses, plus TeslaMate's charging costs for a car it tracks.
    With include_manual=False, only TeslaMate's part (0 for a car it doesn't track), for a caller
    that already counts the expenses entered by hand.
    -> Answer. No value, with the reason, when the car is TeslaMate's and TeslaMate can't answer."""
    args = {"car": car_id, "start": start, "end": end}
    manual = Decimal(0) if not include_manual else conn.execute(
        "SELECT COALESCE(SUM(e.amount), 0) AS total FROM garagebooks.expense e "
        "JOIN garagebooks.category c ON c.id = e.category_id "
        "WHERE e.car_id = %(car)s AND c.kind = 'energy' "
        "AND (%(start)s::timestamptz IS NULL OR e.occurred_at >= %(start)s) "
        "AND (%(end)s::timestamptz IS NULL OR e.occurred_at < %(end)s)", args).fetchone()["total"]
    linked = conn.execute(f"SELECT {_LINK} AS id", args).fetchone()["id"]
    if linked is None:
        return Answer(manual)
    if not teslamate.usable:
        return Answer(None, teslamate.reason or "TeslaMate is not installed in this database.")
    if not teslamate.charging:
        return Answer(None, "The app's database user may not read TeslaMate's charging costs.")
    try:
        with conn.transaction():
            row = conn.execute(
                "SELECT COALESCE(SUM(cost), 0) AS total FROM public.charging_processes "
                "WHERE car_id = %(linked)s "
                "AND (%(start)s::timestamptz IS NULL OR start_date >= (%(start)s::timestamptz AT TIME ZONE 'UTC')) "
                "AND (%(end)s::timestamptz IS NULL OR start_date < (%(end)s::timestamptz AT TIME ZONE 'UTC'))",
                {**args, "linked": linked}).fetchone()
    except psycopg.Error as exc:
        log.warning("TeslaMate's charging costs could not be read: %s", exc)
        return Answer(None, "TeslaMate's charging costs could not be read.")
    return Answer(manual + Decimal(str(row["total"])))


def charge_on_day(conn, teslamate, car_id, start, end):
    """The id of TeslaMate's one charge for this car that started between `start` and `end` (aware datetimes) and that
    no expense is linked to yet, or None: no TeslaMate, none that day, or several (a wrong link is worse than none)."""
    if not (teslamate.usable and teslamate.charging):
        return None
    try:
        with conn.transaction():
            found = conn.execute(
                "SELECT id FROM public.charging_processes "
                f"WHERE car_id = {_LINK} AND start_date >= (%(start)s AT TIME ZONE 'UTC') "
                "AND start_date < (%(end)s AT TIME ZONE 'UTC') "
                "AND id NOT IN (SELECT teslamate_charge_id FROM garagebooks.expense WHERE teslamate_charge_id IS NOT NULL) "
                "ORDER BY id LIMIT 2", {"car": car_id, "start": start, "end": end}).fetchall()
    except psycopg.Error as exc:
        log.warning("TeslaMate's charges could not be read: %s", exc)
        return None
    return found[0]["id"] if len(found) == 1 else None


def first_activity(conn, teslamate):
    """The earliest thing the dashboard can show: the first expense (the purchase, usually), odometer
    reading or TeslaMate position. None when there is nothing yet."""
    first = conn.execute(
        "SELECT LEAST((SELECT MIN(occurred_at) FROM garagebooks.expense),"
        " (SELECT MIN(read_at) FROM garagebooks.odometer_reading)) AS first").fetchone()["first"]
    if teslamate.usable:
        try:
            with conn.transaction():
                tm = conn.execute("SELECT MIN(date) AT TIME ZONE 'UTC' AS first FROM public.positions").fetchone()["first"]
            if tm is not None and (first is None or tm < first):
                first = tm
        except psycopg.Error as exc:
            log.warning("TeslaMate's first position could not be read: %s", exc)
    return first


def charge_facts(conn, teslamate, charge_ids):
    """What TeslaMate holds for each charge -> {id: {start, end, cost}}: when it started and ended (UTC; end None where
    it isn't known: a charge still going, or an app role that may read start_date but not end_date) and its cost
    (None when unset). Empty without TeslaMate."""
    ids = sorted({int(i) for i in charge_ids if i})
    if not ids or not teslamate.usable or not teslamate.charging:
        return {}
    for columns in ("start_date, end_date", "start_date, NULL::timestamp AS end_date"):
        try:
            with conn.transaction():
                rows = conn.execute(f"SELECT id, cost, {columns} FROM public.charging_processes WHERE id = ANY(%s)", (ids,)).fetchall()  # noqa: S608  # nosec B608 - the column list is one of the two literals above
            return {r["id"]: {"start": r["start_date"].replace(tzinfo=UTC), "cost": r["cost"],
                              "end": r["end_date"] and r["end_date"].replace(tzinfo=UTC)}
                    for r in rows if r["start_date"]}
        except psycopg.Error as exc:
            log.warning("TeslaMate's charges could not be read: %s", exc)
    return {}
