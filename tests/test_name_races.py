"""Adding or renaming a name loses a race cleanly: two requests with the same name give one saved and one refused.

The OWASP ZAP scan in CI found this: its spider submits forms with the same value ("ZAP") from several requests at
once, and a rename that had checked the name was free then hit the unique index, which showed as a 500.
"""
import pytest

from garagebooks import db

pytestmark = pytest.mark.usefixtures("admin")


class Rival:
    """A connection that lets another session save a row just before this one's first write, as a concurrent
    request would between the function's check and its write. (Wrapping the write, not the check, so the test
    holds however the function checks.)"""

    def __init__(self, conn, rival_sql):
        self.conn, self.rival_sql, self.fired = conn, rival_sql, False

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, query, params=None):
        if not self.fired and str(query).lstrip().upper().startswith(("UPDATE", "INSERT")):
            self.fired = True
            self.rival_sql()
        return self.conn.execute(query, params)


def test_renaming_a_fuel_type_to_a_name_saved_meanwhile_is_refused_not_a_crash(pg, admin):
    admin.execute("INSERT INTO garagebooks.fuel_type (name, sort_order) VALUES ('Race A', 100)")
    type_id = admin.execute("SELECT id FROM garagebooks.fuel_type WHERE name = 'Race A'").fetchone()["id"]
    with pg.admin() as conn:
        racing = Rival(conn, lambda: admin.execute(
            "INSERT INTO garagebooks.fuel_type (name, sort_order) VALUES ('Zap', 100)"))
        assert db.rename_fuel_type(racing, type_id, "ZAP") is False
    assert admin.execute("SELECT name FROM garagebooks.fuel_type WHERE id = %s", (type_id,)).fetchone()["name"] == "Race A"


def test_adding_a_category_another_request_just_added_is_refused_not_a_crash(pg, admin):
    with pg.admin() as conn:
        racing = Rival(conn, lambda: admin.execute(
            "INSERT INTO garagebooks.category (name, kind, sort_order) VALUES ('Zap category', 'running', 100)"))
        assert db.add_category(racing, "Zap category") is None
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.category WHERE name = 'Zap category'").fetchone()["n"] == 1
