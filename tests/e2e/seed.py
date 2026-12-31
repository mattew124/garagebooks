"""Deterministic demo data for the browser tests and the documentation screenshots.

Everything here is invented (CLAUDE.md: test data is invented) and dated with fixed calendar dates, never
"N days ago", so a run on any day draws the same pages. The same function fills the database for the
workflow tests and for tests/e2e/test_screenshots.py, which writes docs/images/.

It only writes the `garagebooks` schema, so it works with TeslaMate's tables present or absent.
"""

from datetime import date

CARS = [
    # (name, kind, make, model)
    ("Demo Model 3", "BEV", "Example", "Model 3"),
    ("Demo Hatchback", "ICE", "Example", "Hatch"),
]

# (car index, category, date, time, amount, odometer km, vendor, notes)
EXPENSES = [
    (0, "Initial purchase", "2023-02-10", "10:00", "64990.00", "14", "Example EV Sales", "Delivery"),
    (0, "Initial purchase", "2023-02-20", "10:00", "-3000.00", None, "Example State EV Rebate", "A rebate lowers the total"),
    (0, "Insurance", "2023-02-12", "14:00", "1512.40", None, "Sample Mutual Insurance", None),
    (0, "Registration", "2023-02-14", "11:00", "790.10", None, "Example Transport Department", None),
    (0, "Insurance", "2024-02-12", "09:00", "1588.20", None, "Sample Mutual Insurance", None),
    (0, "Registration", "2024-02-14", "15:00", "812.45", None, "Example Transport Department", None),
    (0, "Tyres", "2024-06-03", "10:00", "1246.50", "31200", "Example Coastal Tyre, Brakes & Auto Pty Ltd", "Four new tyres"),
    (0, "Service", "2024-09-18", "13:00", "139.00", "36800", "Sample Tyre Centre", "Wheel alignment"),
    (0, "Insurance", "2025-02-12", "09:00", "1642.80", None, "Sample Mutual Insurance", None),
    (0, "Registration", "2025-02-14", "16:00", "834.90", None, "Example Transport Department", None),
    (0, "Service", "2025-08-05", "11:00", "95.50", "52100", "Sample Tyre Centre", "Tyre rotation"),
    (0, "Charging", "2025-10-21", "18:30", "24.60", "55400", "Example Charging Network", None),
    (0, "Charging", "2025-11-02", "19:10", "31.15", "56250", "Example Charging Network", None),
    (1, "Initial purchase", "2022-05-06", "10:30", "28500.00", "8", "Example Motors", "Bought used"),
    (1, "Fuel", "2025-10-30", "08:15", "92.40", "81020", "Sample Fuel Stop", None),
    (1, "Insurance", "2025-05-09", "09:30", "1120.00", None, "Sample Mutual Insurance", None),
]

READINGS = [  # car index, date, km
    (0, "2023-02-10", "14"), (0, "2024-02-10", "21500"), (0, "2025-02-10", "44800"), (0, "2025-11-02", "56250"),
    (1, "2022-05-06", "8"), (1, "2025-10-30", "81020"),
]

# Far in the future, so no reminder is "due soon" and the pages look the same whatever day they are drawn.
REMINDERS = [  # car index, title, due date, due km, every months
    (0, "Renew registration", date(2030, 2, 14), None, 12),
    (0, "Tyre rotation", None, "90000", None),
    (1, "Logbook service", date(2030, 12, 20), "120000", None),
]

FIRST_EXPENSE_NOTE = "Delivery"      # a note the workflow tests look for


def clear(conn):
    """Back to the state the `admin` fixture starts every test from: the first car only, nothing entered."""
    conn.execute("TRUNCATE garagebooks.expense, garagebooks.odometer_reading, garagebooks.reminder RESTART IDENTITY CASCADE")
    conn.execute("TRUNCATE garagebooks.declaration, garagebooks.declaration_part, garagebooks.declaration_car, garagebooks.declaration_file, garagebooks.car_charging_method RESTART IDENTITY CASCADE")
    conn.execute("DELETE FROM garagebooks.declaration_setting")
    conn.execute("INSERT INTO garagebooks.declaration_setting (id) VALUES (true)")
    conn.execute("DELETE FROM garagebooks.car WHERE id <> 1")


def load(conn):
    """Put the demo data in an empty database (run `clear` first if it may not be). -> the car ids, in CARS order."""
    first_name, first_kind, make, model = CARS[0]
    # Car 1 exists in the test database but not in a fresh one (the ZAP scan in CI), so make it if it is missing.
    conn.execute("INSERT INTO garagebooks.car (id, name, kind, make, model) VALUES (1, %s, %s, %s, %s) "
                 "ON CONFLICT (id) DO UPDATE SET name = excluded.name, kind = excluded.kind, make = excluded.make, "
                 "model = excluded.model, name_from_teslamate = false",
                 (first_name, first_kind, make, model))
    ids = [1]
    for name, kind, make, model in CARS[1:]:
        ids.append(conn.execute("INSERT INTO garagebooks.car (name, kind, make, model) VALUES (%s, %s, %s, %s) RETURNING id",
                                (name, kind, make, model)).fetchone()["id"])
    for idx, category, day, at, amount, km, vendor, notes in EXPENSES:
        conn.execute(
            "INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km, vendor, notes) "
            "SELECT %s, id, (%s::date + %s::time) AT TIME ZONE 'Australia/Brisbane', %s, %s, %s, %s "
            "FROM garagebooks.category WHERE name = %s",
            (ids[idx], day, at, amount, km, vendor, notes, category))
    for idx, day, km in READINGS:
        conn.execute("INSERT INTO garagebooks.odometer_reading (car_id, read_at, km) VALUES (%s, (%s::date + time '12:00') AT TIME ZONE 'Australia/Brisbane', %s)",
                     (ids[idx], day, km))
    for idx, title, due, due_km, months in REMINDERS:
        conn.execute("INSERT INTO garagebooks.reminder (car_id, title, due_date, due_km, every_months) VALUES (%s, %s, %s, %s, %s)",
                     (ids[idx], title, due, due_km, months))
    return ids


if __name__ == "__main__":      # python -m tests.e2e.seed: fill the database DATABASE_URL names (the ZAP scan in CI)
    from garagebooks import db

    with db.connect() as connection:
        clear(connection)
        load(connection)
    print(f"seeded {len(EXPENSES)} expenses on {len(CARS)} cars")
