"""The demo seed on a database nobody has added a car to (the ZAP scan in CI starts from one)."""

from tests.e2e import seed


def test_seed_makes_its_own_first_car(admin):
    admin.execute("DELETE FROM garagebooks.car")
    try:
        ids = seed.load(admin)
        assert ids[0] == 1 and len(ids) == len(seed.CARS)
        assert admin.execute("SELECT name FROM garagebooks.car WHERE id = 1").fetchone()["name"] == seed.CARS[0][0]
    finally:
        seed.clear(admin)
        admin.execute("DELETE FROM garagebooks.car")
        admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (1, 'Test car', 'BEV')")
