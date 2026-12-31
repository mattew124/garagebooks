import re
from datetime import datetime

import psycopg
import pytest
from psycopg.rows import dict_row

from garagebooks import create_app, icons

ORIGIN = {"Origin": "http://localhost"}


@pytest.fixture()
def client(pg, admin, monkeypatch):
    monkeypatch.delenv("BASE_PATH", raising=False)
    monkeypatch.setenv("APP_TZ", "Australia/Brisbane")
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row))
    app.testing = True
    return app.test_client()


def category_id(admin, name):
    return admin.execute("SELECT id FROM garagebooks.category WHERE name=%s", (name,)).fetchone()["id"]


def form(admin, **over):
    data = {"car_id": "1", "category_id": str(category_id(admin, "Tyres")), "date": "2026-11-07",
            "time": "14:05", "amount": "1,200.50", "odometer_km": "57000", "vendor": "Tyre Shop",
            "invoice_url": "https://1drv.ms/b/abc", "notes": "", "wheels": ["FL", "FR", "RL", "RR"]}
    data.update(over)
    return data


def rows(admin):
    return admin.execute("SELECT * FROM garagebooks.expense ORDER BY id").fetchall()


def test_seeded_categories(admin):
    names = [r["name"] for r in admin.execute("SELECT name FROM garagebooks.category ORDER BY sort_order")]
    assert names == ["Initial purchase", "Insurance", "Registration", "Tyres", "Service", "Charging", "Fuel"]


def test_refund_or_rebate_is_stored_as_a_negative_amount(client, admin):
    resp = client.post("/new", data=form(admin, amount="-3,000", vendor="State rebate"), headers=ORIGIN)
    assert resp.status_code == 303
    (row,) = rows(admin)
    assert str(row["amount"]) == "-3000.00"
    assert "-$3,000.00" in client.get("/").data.decode()


def test_empty_index(client):
    resp = client.get("/")
    assert resp.status_code == 200 and b"No expenses yet" in resp.data


def test_create_stores_brisbane_time_as_utc(client, admin):
    resp = client.post("/new", data=form(admin), headers=ORIGIN)
    assert resp.status_code == 303
    (row,) = rows(admin)
    assert row["occurred_at"].strftime("%Y-%m-%d %H:%M") == "2026-11-07 04:05"  # UTC
    assert str(row["amount"]) == "1200.50" and row["odometer_km"] == 57000
    html = client.get("/").data.decode()
    assert "07 Nov 2026 14:05" in html and "$1,200.50" in html and "57,000 km" in html


def test_invoice_link_is_rendered_safely(client, admin):
    client.post("/new", data=form(admin), headers=ORIGIN)
    html = client.get("/").data.decode()
    assert 'href="https://1drv.ms/b/abc" target="_blank" rel="noopener noreferrer"' in html


@pytest.mark.parametrize("path,kind", [("/new", "form"), ("/categories", "form"), ("/settings", "form"),
                                       ("/learned/vendor/delete", "form"), ("/api/duplicates", "query"), ("/", "query")])
def test_a_nul_character_is_a_400_not_a_server_error(client, admin, path, kind):
    """Postgres text can't hold NUL: found by test_properties_routes.py, where it was a 500."""
    bad = form(admin, vendor="Tyre\x00Shop", name="a\x00b", app_url="http://x\x00", category="1\x002")
    resp = (client.post(path, data=bad, headers=ORIGIN) if kind == "form"
            else client.get(path, query_string=bad))
    assert resp.status_code == 400 and b"can" in resp.data
    assert rows(admin) == []


def test_javascript_link_is_refused(client, admin):
    resp = client.post("/new", data=form(admin, invoice_url="javascript:alert(1)"), headers=ORIGIN)
    assert resp.status_code == 400 and b"https://" in resp.data
    assert rows(admin) == []


def test_validation_error_keeps_input_and_saves_nothing(client, admin):
    resp = client.post("/new", data=form(admin, amount="abc", vendor="Keep me"), headers=ORIGIN)
    assert resp.status_code == 400
    assert b"Amount must be a number" in resp.data and b"Keep me" in resp.data
    assert rows(admin) == []


def test_edit_and_delete(client, admin):
    client.post("/new", data=form(admin), headers=ORIGIN)
    page = client.get("/1/edit").data.decode()
    assert 'value="1200.50"' in page and 'value="14:05"' in page
    resp = client.post("/1/edit", data=form(admin, amount="999", time="09:00"), headers=ORIGIN)
    assert resp.status_code == 303
    (row,) = rows(admin)
    assert str(row["amount"]) == "999.00" and row["occurred_at"].hour == 23  # 09:00 AEST = 23:00 UTC prev day
    assert client.post("/1/delete", headers=ORIGIN).status_code == 303
    assert rows(admin) == []


def test_missing_expense_is_404(client):
    assert client.get("/999/edit").status_code == 404
    assert client.post("/999/delete", headers=ORIGIN).status_code == 404
    assert client.post("/999/edit", data={}, headers=ORIGIN).status_code in (400, 404)


def test_cross_site_post_is_blocked(client, admin):
    assert client.post("/new", data=form(admin)).status_code == 403
    assert client.post("/new", data=form(admin), headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/1/delete", headers={"Referer": "https://evil.example/x"}).status_code == 403
    assert rows(admin) == []
    # a referer from our own host is fine
    assert client.post("/new", data=form(admin), headers={"Referer": "http://localhost/new"}).status_code == 303


def test_category_filter_and_totals(client, admin):
    client.post("/new", data=form(admin), headers=ORIGIN)
    client.post("/new", data=form(admin, category_id=str(category_id(admin, "Insurance")), amount="500"),
                headers=ORIGIN)
    html = client.get(f"/?category={category_id(admin, 'Insurance')}").data.decode()
    assert "$500.00" in html and "$1,200.50" not in html.split("<tbody>")[1]
    assert "1 item" in html
    assert "$1,700.50" in client.get("/").data.decode()


def three_expenses(client, admin):
    ins, tyres = category_id(admin, "Insurance"), category_id(admin, "Tyres")
    for kw in ({"amount": "300", "date": "2026-01-10", "vendor": "Bravo", "odometer_km": "20000"},
               {"amount": "100", "date": "2026-03-10", "vendor": "Alpha", "odometer_km": ""},
               {"amount": "200", "date": "2026-02-10", "vendor": "Charlie", "odometer_km": "10000",
                    "category_id": str(ins)}):
        client.post("/new", data=form(admin, **{"category_id": str(tyres), **kw}), headers=ORIGIN)


def amounts(html):
    return list(__import__("re").findall(r"data-label=\"Amount\">\$([\d,.]+)", html))


def test_sort_either_way(client, admin):
    three_expenses(client, admin)
    assert amounts(client.get("/").data.decode()) == ["100.00", "200.00", "300.00"]       # newest first
    assert amounts(client.get("/?sort=date&dir=asc").data.decode()) == ["300.00", "200.00", "100.00"]
    assert amounts(client.get("/?sort=amount&dir=asc").data.decode()) == ["100.00", "200.00", "300.00"]
    assert amounts(client.get("/?sort=amount&dir=desc").data.decode()) == ["300.00", "200.00", "100.00"]
    assert amounts(client.get("/?sort=vendor&dir=asc").data.decode()) == ["100.00", "300.00", "200.00"]
    assert amounts(client.get("/?sort=category&dir=asc").data.decode())[0] == "200.00"     # Insurance < Tyres
    # no odometer reading always sits last, whichever way round
    assert amounts(client.get("/?sort=odometer&dir=asc").data.decode()) == ["200.00", "300.00", "100.00"]
    assert amounts(client.get("/?sort=odometer&dir=desc").data.decode()) == ["300.00", "200.00", "100.00"]


def test_unknown_sort_falls_back_and_cant_inject(client, admin):
    three_expenses(client, admin)
    resp = client.get("/?sort=amount;DROP TABLE x&dir=sideways")
    assert resp.status_code == 200 and amounts(resp.data.decode()) == ["100.00", "200.00", "300.00"]


def test_sort_controls_show_the_current_order(client, admin):
    three_expenses(client, admin)
    html = client.get("/?sort=amount&dir=asc").data.decode()
    assert 'aria-sort="ascending"' in html and 'aria-sort="descending"' not in html
    assert "sort=amount&amp;dir=desc" in html            # clicking the sorted column flips it


def test_editing_returns_to_the_same_view(client, admin):
    three_expenses(client, admin)
    ins = category_id(admin, "Insurance")
    html = client.get(f"/?category={ins}&sort=amount&dir=asc").data.decode()
    assert f"/3/edit?category={ins}&amp;sort=amount&amp;dir=asc" in html
    page = client.get(f"/3/edit?category={ins}&sort=amount&dir=asc").data.decode()
    for name, value in (("category", str(ins)), ("sort", "amount"), ("dir", "asc")):
        assert f'<input type="hidden" name="{name}" value="{value}">' in page
    assert f'href="/?category={ins}&amp;sort=amount&amp;dir=asc"' in page                       # Cancel
    resp = client.post("/3/edit", data=form(admin, category=str(ins), sort="amount", dir="asc"), headers=ORIGIN)
    assert resp.status_code == 303
    assert resp.headers["Location"] == f"/?category={ins}&sort=amount&dir=asc&msg=updated"
    resp = client.post("/3/delete", data={"category": str(ins)}, headers=ORIGIN)
    assert resp.headers["Location"] == f"/?category={ins}&msg=deleted"


def test_a_failed_save_keeps_the_view_for_the_retry(client, admin):
    three_expenses(client, admin)
    resp = client.post("/1/edit", data=form(admin, amount="x", category="5", sort="vendor"), headers=ORIGIN)
    assert resp.status_code == 400
    assert '<input type="hidden" name="category" value="5">' in resp.data.decode()
    assert '<input type="hidden" name="sort" value="vendor">' in resp.data.decode()


def test_default_view_adds_nothing_to_links(client, admin):
    three_expenses(client, admin)
    html = client.get("/").data.decode()
    assert 'href="/1/edit"' in html
    resp = client.post("/1/edit", data=form(admin), headers=ORIGIN)
    assert resp.headers["Location"] == "/?msg=updated"
    assert client.post("/new", data=form(admin, amount="55"), headers=ORIGIN).headers["Location"] == "/?msg=saved"


def test_add_category(client, admin):
    assert client.post("/categories", data={"name": "Car wash"}, headers=ORIGIN).status_code == 303
    assert b"Car wash" in client.get("/new").data
    dup = client.post("/categories", data={"name": "car WASH"}, headers=ORIGIN)
    assert dup.status_code == 400 and b"already exists" in dup.data
    assert client.post("/categories", data={"name": " "}, headers=ORIGIN).status_code == 400
    admin.execute("DELETE FROM garagebooks.category WHERE name='Car wash'")  # leave seed list intact


@pytest.mark.teslamate
def test_odometer_lookup_uses_utc_positions(client, admin):
    # positions are naive UTC. 10:00 AEST on 7 Nov is 00:00 UTC on 7 Nov.
    admin.execute("""INSERT INTO positions (latitude, longitude, date, odometer, car_id) VALUES
        (0, 0, '2026-11-06 23:59:00', 1000, 1), (0, 0, '2026-11-07 00:01:00', 1010, 1),
        (0, 0, '2026-11-07 05:00:00', NULL, 1)""")
    q = lambda t: client.get(f"/api/odometer?car_id=1&date=2026-11-07&time={t}").get_json()
    assert q("10:00") == {"odometer_km": 1000}   # 00:00 UTC: before the 00:01 position
    assert q("10:02") == {"odometer_km": 1010}
    assert q("20:00") == {"odometer_km": 1010}   # NULL odometer rows are skipped
    assert client.get("/api/odometer?car_id=1&date=2020-01-01&time=10:00").get_json() == {"odometer_km": None}
    assert client.get("/api/odometer?date=2026-11-07&time=10:00").status_code == 400
    assert client.get("/api/odometer?car_id=1&date=bad&time=10:00").status_code == 400


def test_base_path(pg, admin, monkeypatch):
    monkeypatch.setenv("BASE_PATH", "/expenses")
    c = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row)).test_client()
    page = c.get("/expenses/")
    assert page.status_code == 200
    assert b'href="/expenses/new"' in page.data and b"/expenses/static/style.css" in page.data
    assert c.get("/expenses/static/app.js").status_code == 200
    assert c.get("/healthz").status_code == 200
    assert c.get("/").status_code == 404 and c.get("/expensesx/").status_code == 404


def test_security_headers(client):
    h = client.get("/").headers
    assert "script-src 'self'" in h["Content-Security-Policy"] and "unsafe-inline" not in h["Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert "camera=()" in h["Permissions-Policy"] and "geolocation=()" in h["Permissions-Policy"]


def test_site_icon(client):
    """The page names its icons, and the CSP lets the browser load them (default-src is 'none')."""
    page = client.get("/")
    assert b'rel="icon"' in page.data and b'/static/icon-32.png' in page.data
    assert b'rel="apple-touch-icon"' in page.data and b'/static/icon-180.png' in page.data
    assert "img-src 'self' data:" in page.headers["Content-Security-Policy"]
    assert client.get("/static/icon-32.png").mimetype == "image/png"

    # the header's home link carries the icon and the app's name
    import re
    brand = re.search(rb'<a class="brand"[^>]*>(.*?)</a>', page.data, re.S).group(1)
    assert b"/static/icon-64.png" in brand and b"GarageBooks" in brand
    assert client.get("/static/icon-180.png").mimetype == "image/png"


@pytest.mark.teslamate
def test_app_role_is_least_privilege(pg, admin):
    with psycopg.connect(pg.app_url, autocommit=True) as conn:
        conn.execute("SELECT * FROM public.cars")
        conn.execute("SELECT car_id, date, odometer FROM public.positions")
        for sql in ("SELECT * FROM public.charging_processes",
                    "SELECT id FROM public.positions",
                    "UPDATE public.cars SET name = 'x'",
                    "DROP TABLE garagebooks.expense",
                    "UPDATE garagebooks.category SET kind='purchase'",
                    "DELETE FROM garagebooks.category",
                    "SELECT * FROM garagebooks.ownership"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql)


def test_provision_is_idempotent(pg, admin):
    assert pg.provision().returncode == 0
    assert pg.provision().returncode == 0
    n = admin.execute("SELECT count(*) AS n FROM garagebooks.category WHERE sort_order < 100").fetchone()["n"]
    assert n == 7    # the starter categories


def test_provision_rejects_weak_or_missing_password(pg):
    import os, subprocess
    from tests.conftest import ROOT
    for pw in ("", "short", "has space in it 1234567890", "quote'inside1234567890"):
        env = {**os.environ, "DB_CONTAINER": pg.container, "GARAGEBOOKS_DB_PASS": pw}
        r = subprocess.run([str(ROOT / "scripts" / "provision-db.sh")], env=env, capture_output=True, text=True)
        assert r.returncode != 0 and "GARAGEBOOKS_DB_PASS" in r.stderr


@pytest.mark.teslamate
def test_ownership_view(admin):
    purchase = category_id(admin, "Initial purchase")
    insurance = category_id(admin, "Insurance")
    admin.execute("""INSERT INTO positions (latitude, longitude, date, odometer, car_id) VALUES
        (0, 0, '2025-01-10 00:00', 2123, 1), (0, 0, '2026-11-01 00:00', 57197, 1)""")
    admin.execute("INSERT INTO charging_processes (start_date, position_id, cost, car_id) VALUES (now(), 1, 100.25, 1), (now(), 1, NULL, 1), (now(), 1, 50, 1)")
    admin.execute("""INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km) VALUES
        (1, %s, '2024-01-01 00:00+10', 60000, 1500), (1, %s, '2025-06-01 00:00+10', 1000, 5000)""",
                  (purchase, insurance))
    r = admin.execute("SELECT * FROM garagebooks.ownership").fetchone()
    assert (r["purchase_total"], r["running_total"], r["charging_total"], r["tco"]) == (60000, 1000, 150.25, 61150.25)
    assert (r["start_km"], r["current_km"], r["distance_km"]) == (1500, 57197, 55697)   # purchase odometer wins
    assert r["owned_since"] == datetime.fromisoformat("2024-01-01T00:00:00+10:00")


@pytest.mark.teslamate
def test_ownership_view_without_purchase_or_data(admin):
    admin.execute("INSERT INTO positions (latitude, longitude, date, odometer, car_id) VALUES (0, 0, '2025-01-10 00:00', 2000, 1), (0, 0, '2025-02-10', 2600, 1)")
    r = admin.execute("SELECT * FROM garagebooks.ownership").fetchone()
    assert (r["tco"], r["start_km"], r["distance_km"]) == (0, 2000, 600)
    admin.execute("TRUNCATE positions CASCADE")   # CASCADE: real TeslaMate tables reference it
    r = admin.execute("SELECT * FROM garagebooks.ownership").fetchone()
    assert r["distance_km"] is None and r["owned_since"] is None


def test_settings_page_saves_urls_and_header_links_to_dashboards(client, admin):
    """Like TeslaMate's own Settings page: the URLs are set in this app's UI, not in compose."""
    admin.execute("UPDATE garagebooks.setting SET app_url = NULL, grafana_url = NULL")
    assert b"Dashboards" not in client.get("/").data          # nothing set, so no dead link
    assert b'name="grafana_url"' in client.get("/settings").data
    ok = client.post("/settings", data={"app_url": "https://tm.example.test/expenses/",
                                        "grafana_url": " https://tm.example.test/grafana/d/tco "},
                     headers=ORIGIN)
    assert ok.status_code == 303
    row = admin.execute("SELECT app_url, grafana_url FROM garagebooks.setting").fetchone()
    assert row == {"app_url": "https://tm.example.test/expenses/",
                   "grafana_url": "https://tm.example.test/grafana/d/tco"}
    assert b'href="https://tm.example.test/grafana/d/tco"' in client.get("/").data
    # blank clears a URL
    client.post("/settings", data={"app_url": "", "grafana_url": ""}, headers=ORIGIN)
    assert b"Dashboards" not in client.get("/").data


def test_settings_rejects_non_http_urls(client, admin):
    for bad in ("javascript:alert(1)", "ftp://x.test/", "not a url", "https://a b.test/"):
        r = client.post("/settings", data={"app_url": "", "grafana_url": bad}, headers=ORIGIN)
        assert r.status_code == 400 and b"http" in r.data, bad
    assert admin.execute("SELECT grafana_url FROM garagebooks.setting").fetchone()["grafana_url"] is None


def test_settings_invoice_name_format(client, admin):
    q = lambda: admin.execute("SELECT invoice_name_format AS f FROM garagebooks.setting").fetchone()["f"]
    base = {"invoice_date_format": ""}
    assert q() is None
    ok = client.post("/settings/invoices", data={**base, "invoice_name_format": " %date - %category - %vendor "}, headers=ORIGIN)
    assert ok.status_code == 303 and q() == "%date - %category - %vendor"
    bad = client.post("/settings/invoices", data={**base, "invoice_name_format": "%category"}, headers=ORIGIN)
    assert bad.status_code == 400 and b"%date" in bad.data and q() == "%date - %category - %vendor"
    client.post("/settings/invoices", data={**base, "invoice_name_format": ""}, headers=ORIGIN)
    assert q() is None


def test_settings_multi_amount_choice(client, admin):
    q = lambda: admin.execute("SELECT multi_amount AS f FROM garagebooks.setting").fetchone()["f"]
    base = {"invoice_date_format": "", "invoice_name_format": ""}
    assert q() is None
    page = client.get("/settings/invoices").data.decode()
    assert 'name="multi_amount"' in page and "largest" in page and "smallest" in page and "blank" in page.lower()
    assert '<option value="max" selected>' in page                      # the default, until a choice is saved
    for choice in ("min", "blank", "max"):
        assert client.post("/settings/invoices", data={**base, "multi_amount": choice}, headers=ORIGIN).status_code == 303
        assert q() == choice
        assert f'<option value="{choice}" selected>' in client.get("/settings/invoices").data.decode()
    assert client.post("/settings/invoices", data={**base, "multi_amount": "median"}, headers=ORIGIN).status_code == 400
    assert q() == "max"


def test_settings_page_describes_every_alias(client):
    page = client.get("/settings/invoices").data.decode()
    for alias in ("%date", "%category", "%vendor", "%car", "%amount", "%%"):
        assert alias in page
    assert "261107 Tyres - Tyre Shop.pdf" in page          # live example of the current setting


def test_settings_example_follows_the_saved_template(client, admin):
    admin.execute("UPDATE garagebooks.setting SET invoice_name_format = '%date - %category - %vendor', "
                  "invoice_date_format = 'yyyy-mm-dd'")
    assert "2026-11-07 - Tyres - Tyre Shop.pdf" in client.get("/settings/invoices").data.decode()


def test_settings_invoice_date_format(client, admin):
    q = lambda: admin.execute("SELECT invoice_date_format AS f FROM garagebooks.setting").fetchone()["f"]
    assert q() is None and b"yymmdd" in client.get("/settings/invoices").data      # default is shown
    ok = client.post("/settings/invoices", data={"invoice_date_format": " YYYY-MM-DD "},
                     headers=ORIGIN)
    assert ok.status_code == 303 and q() == "yyyy-mm-dd"
    assert b'value="yyyy-mm-dd"' in client.get("/settings/invoices").data
    bad = client.post("/settings/invoices", data={"invoice_date_format": "yy/mm/dd"},
                      headers=ORIGIN)
    assert bad.status_code == 400 and q() == "yyyy-mm-dd"
    client.post("/settings/invoices", data={"invoice_date_format": ""}, headers=ORIGIN)
    assert q() is None                                                   # blank = back to the default


# ---- the app sets up its own schema on start ---------------------------------

def tables(url):
    with psycopg.connect(url) as conn:
        return {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'garagebooks'")}


def test_first_start_creates_the_schema(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    monkeypatch.delenv("SKIP_MIGRATE", raising=False)
    assert tables(blank_db) == set()
    client = create_app().test_client()           # no scripts, no injected connection
    assert {"expense", "category", "setting", "ownership"} <= tables(blank_db)
    assert client.get("/").status_code == 200 and client.get("/settings").status_code == 200


def test_restart_keeps_data_and_is_idempotent(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    create_app()
    with psycopg.connect(blank_db, autocommit=True) as conn:
        conn.execute("INSERT INTO garagebooks.category (name) VALUES ('Car wash')")
        conn.execute("UPDATE garagebooks.setting SET grafana_url = 'https://g.example.test/'")
    create_app()
    with psycopg.connect(blank_db) as conn:
        assert conn.execute("SELECT count(*) FROM garagebooks.category WHERE name = 'Car wash'").fetchone()[0] == 1
        assert conn.execute("SELECT grafana_url FROM garagebooks.setting").fetchone()[0] == "https://g.example.test/"
        assert conn.execute("SELECT count(*) FROM garagebooks.category WHERE sort_order < 100").fetchone()[0] == 7


def test_skip_migrate_for_a_restricted_role(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    monkeypatch.setenv("SKIP_MIGRATE", "1")
    create_app()
    assert tables(blank_db) == set()


def test_migration_failure_is_explained(pg, blank_db, monkeypatch):
    """A role that cannot create the schema gets a message saying what to do, not a stack trace."""
    with pg.admin() as conn:
        conn.execute("DROP ROLE IF EXISTS cannot_create")
        conn.execute("CREATE ROLE cannot_create LOGIN PASSWORD 'cannot-create-1234'")
    monkeypatch.setenv("DATABASE_URL", blank_db.replace("postgres:" + pg.admin_pass, "cannot_create:cannot-create-1234"))
    with pytest.raises(RuntimeError, match="SKIP_MIGRATE"):
        create_app()


# ---- first-start URLs come from FQDN_TM, like TeslaMate's own compose variable --

def stored_urls(url):
    with psycopg.connect(url) as conn:
        return conn.execute("SELECT app_url, grafana_url FROM garagebooks.setting").fetchone()


def test_first_start_seeds_urls_from_fqdn(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    monkeypatch.setenv("FQDN_TM", "tm.example.test")
    monkeypatch.setenv("BASE_PATH", "/expenses")
    create_app()
    assert stored_urls(blank_db) == ("https://tm.example.test/expenses/",
                                     "https://tm.example.test/grafana/d/garagebooks-tco")


def test_fqdn_seeds_only_once_so_clearing_a_url_sticks(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    monkeypatch.setenv("FQDN_TM", "tm.example.test")
    create_app()
    with psycopg.connect(blank_db, autocommit=True) as conn:
        conn.execute("UPDATE garagebooks.setting SET grafana_url = NULL, app_url = 'https://other.test/x/'")
    create_app()                                   # a restart
    assert stored_urls(blank_db) == ("https://other.test/x/", None)


def test_grafana_path_can_be_changed(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    monkeypatch.setenv("FQDN_TM", "tm.example.test")
    monkeypatch.setenv("GRAFANA_PATH", "/dash")
    create_app()
    assert stored_urls(blank_db)[1] == "https://tm.example.test/dash/d/garagebooks-tco"


def test_no_fqdn_or_a_bad_one_leaves_urls_empty(blank_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", blank_db)
    monkeypatch.delenv("FQDN_TM", raising=False)
    create_app()
    assert stored_urls(blank_db) == (None, None)
    with psycopg.connect(blank_db, autocommit=True) as conn:
        conn.execute("DROP SCHEMA garagebooks CASCADE")
    for bad in ("evil.test/x y", "http://tm.example.test", "tm example"):
        monkeypatch.setenv("FQDN_TM", bad)
        create_app()                               # must not crash
        assert stored_urls(blank_db) == (None, None), bad
        with psycopg.connect(blank_db, autocommit=True) as conn:
            conn.execute("DROP SCHEMA garagebooks CASCADE")


def test_settings_file_name_defaults_are_real_text_you_can_edit(client, admin):
    """A placeholder vanishes as soon as you type, so the defaults are filled in as values."""
    page = client.get("/settings/invoices").data.decode()
    assert 'name="invoice_date_format" maxlength="20" value="yymmdd"' in page
    assert 'name="invoice_name_format" maxlength="100" value="%date %category - %vendor"' in page


def test_saving_the_default_file_name_keeps_following_the_default(client, admin):
    """The text is the default, so it's stored as 'default' (NULL) rather than frozen as a copy."""
    data = {"invoice_date_format": "yymmdd",
            "invoice_name_format": "%date %category - %vendor"}
    assert client.post("/settings/invoices", data=data, headers=ORIGIN).status_code == 303
    row = admin.execute("SELECT invoice_date_format AS d, invoice_name_format AS n FROM garagebooks.setting").fetchone()
    assert row["d"] is None and row["n"] is None
    data["invoice_name_format"] = "%date - %category"
    client.post("/settings/invoices", data=data, headers=ORIGIN)
    assert admin.execute("SELECT invoice_name_format AS n FROM garagebooks.setting").fetchone()["n"] == "%date - %category"



def test_saving_a_purchase_before_the_first_data_moves_the_dashboard_start(pg, admin, monkeypatch, tmp_path):
    """The initial purchase is almost always older than TeslaMate's first record."""
    import json
    monkeypatch.delenv("BASE_PATH", raising=False)
    monkeypatch.setenv("APP_TZ", "Australia/Brisbane")
    monkeypatch.setenv("DASHBOARD_DIR", str(tmp_path))
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row))
    app.testing = True
    target = tmp_path / "cost-of-ownership.json"
    before = json.loads(target.read_text())["time"]["from"]
    resp = app.test_client().post("/new", headers=ORIGIN, data=form(
        admin, category_id=str(category_id(admin, "Initial purchase")), date="2019-03-05", amount="60,000"))
    assert resp.status_code == 303
    after = json.loads(target.read_text())["time"]["from"]
    assert after == "2019-03-01T00:00:00.000Z" and after < before


# ---- look and feel: what the stylesheet hooks onto ----

def test_header_marks_the_page_you_are_on(client):
    home = client.get("/").data.decode()
    assert home.count('aria-current="page"') == 1
    assert re.search(r'<a href="/" aria-current="page">Expenses</a>', home)
    cats = client.get("/categories").data.decode()
    assert re.search(r'<a href="/categories" aria-current="page">Categories</a>', cats)         # in the settings sidebar
    assert 'aria-current="page">Settings<' in cats and 'aria-current="page">Expenses<' not in cats
    assert 'aria-current="page">Settings<' in client.get("/settings").data.decode()
    assert 'aria-current' not in client.get("/new").data.decode()


def test_list_has_a_heading_and_a_total(client, admin):
    client.post("/new", data=form(admin), headers=ORIGIN)
    client.post("/new", data=form(admin, amount="99.50", date="2026-11-08",
                                  category_id=str(category_id(admin, "Insurance"))), headers=ORIGIN)
    html = client.get("/").data.decode()
    assert "<h1>All expenses</h1>" in html
    assert re.search(r'class="total"[^>]*>\s*<small>2 items</small>\s*<strong>\$1,300\.00</strong>', html)
    tyres = client.get(f"/?category={category_id(admin, 'Tyres')}").data.decode()
    assert "<h1>Tyres</h1>" in tyres and "<small>1 item</small>" in tyres


def test_category_is_a_chip_with_a_steady_colour(client, admin):
    """The colour is a class picked from the category, never an inline style: the CSP forbids those."""
    client.post("/new", data=form(admin), headers=ORIGIN)
    client.post("/new", data=form(admin, date="2026-11-09", amount="5"), headers=ORIGIN)
    client.post("/new", data=form(admin, date="2026-11-10", amount="6",
                                  category_id=str(category_id(admin, "Insurance"))), headers=ORIGIN)
    html = client.get("/").data.decode()
    tyres = re.findall(r'<span class="chip hue-(\d)">Tyres</span>', html)
    insurance = re.findall(r'<span class="chip hue-(\d)">Insurance</span>', html)
    assert len(tyres) == 2 and len(set(tyres)) == 1 and len(insurance) == 1
    assert tyres[0] != insurance[0], "the starter categories next to each other get different colours"
    css = client.get("/static/style.css").data.decode()
    for n in range(10):
        assert f".hue-{n}" in css


def test_a_refund_is_marked_as_a_credit(client, admin):
    client.post("/new", data=form(admin), headers=ORIGIN)
    client.post("/new", data=form(admin, amount="-3000", date="2026-11-08", vendor="State rebate"), headers=ORIGIN)
    html = client.get("/").data.decode()
    assert re.search(r'<td class="num amount credit"[^>]*>-\$3,000\.00</td>', html)
    assert re.search(r'<td class="num amount"[^>]*>\$1,200\.50</td>', html)


def test_no_page_uses_inline_styles(client, admin):
    """style-src 'self' in the CSP: an inline style or <style> block is silently dropped by the browser."""
    client.post("/new", data=form(admin), headers=ORIGIN)
    for path in ("/", "/new", "/1/edit", "/categories", "/settings", "/storage", "/learned"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        html = resp.data.decode()
        assert " style=" not in html and "<style" not in html, path


def test_stylesheet_has_light_and_dark_colours_without_newer_css(client):
    """Colours switch on prefers-color-scheme. light-dark() and color-mix() are left out: a browser
    that doesn't know them drops the whole declaration, and the page loses its colours."""
    css = client.get("/static/style.css").data.decode()
    assert "prefers-color-scheme: dark" in css
    assert "light-dark(" not in css and "color-mix(" not in css


def test_form_is_grouped_and_amount_has_its_unit_beside_it(client):
    html = client.get("/new").data.decode()
    assert html.count('class="card stack"') >= 2
    assert re.search(r'<span class="affix"><span>\$</span>\s*<input name="amount"', html)
    assert re.search(r'<span class="affix">\s*<input name="odometer_km"[^>]*>\s*<span>km</span>', html)


def test_dashboards_link_carries_the_grafana_icon_instead_of_an_arrow(client, admin):
    admin.execute("UPDATE garagebooks.setting SET grafana_url = 'https://tm.example.test/grafana/d/tco'")
    html = client.get("/").data.decode()
    assert re.search(r'<a href="https://tm\.example\.test/grafana/d/tco" target="_blank" rel="noopener noreferrer">'
                     r'<img src="/provider-icon/grafana" alt="" class="nav-icon">Dashboards</a>', html)
    assert "Dashboards ↗" not in html


def test_grafana_icon_needs_no_storage_provider(pg, admin, monkeypatch):
    """The OneDrive logo is only served when uploads are set up; the Dashboards link is always there."""
    from tests.test_icons import GOOD, Fetch
    monkeypatch.delenv("BASE_PATH", raising=False)
    connect = lambda: psycopg.connect(pg.app_url, row_factory=dict_row)
    fetch = Fetch()
    c = create_app(connect=connect, icon_fetch=fetch).test_client()
    resp = c.get("/provider-icon/grafana")
    assert resp.status_code == 200 and resp.mimetype == "image/svg+xml" and resp.data == GOOD
    assert fetch.urls == [icons.SOURCES["grafana"]["url"]]
    assert c.get("/provider-icon/onedrive").status_code == 404           # no storage provider here
    # and with the request switched off or failing, the drawing that comes with the app
    monkeypatch.setenv("PROVIDER_ICONS", "0")
    off = create_app(connect=connect, icon_fetch=fetch).test_client().get("/provider-icon/grafana")
    assert off.status_code == 200 and b"<svg" in off.data and off.data != GOOD and len(fetch.urls) == 1


def test_list_shows_the_date_without_the_time(client, admin):
    """The time of day is kept (and is the cell's tooltip); the column only shows the day."""
    client.post("/new", data=form(admin), headers=ORIGIN)
    html = client.get("/").data.decode()
    assert '<td class="date" data-label="Date" title="07 Nov 2026 14:05">07 Nov 2026</td>' in html


def test_column_widths_can_be_overridden_from_the_browser(client):
    """Each column's width, and the table's, come from a custom property that view.js sets from the
    person's saved choice (CSSOM, so the CSP is content), falling back to the built-in width."""
    css = client.get("/static/style.css").data.decode()
    for name in ("date", "cat", "vendor", "amount", "odo", "inv", "act"):
        assert re.search(rf"col\.c-{name} \{{ width: var\(--col-{name}, [\d.]+%\); \}}", css), name
    assert "min-width: var(--cols-total," in css
    view = client.get("/static/view.js").data.decode()
    assert "expenses-columns" in view and "setProperty" in view

def test_static_urls_carry_a_version_so_a_stale_browser_cache_refetches(client):
    import re
    page = client.get("/").data.decode()
    urls = re.findall(r'(?:src|href)="(/static/(?:app\.js|view\.js|style\.css)\?v=[0-9a-f]+)"', page)
    assert len(urls) == 3
    assert all(client.get(u).status_code == 200 for u in urls)


def test_list_sorting_parameters_are_not_echoed_unescaped(client):
    """ZAP's 10031 flags `sort` and `dir` coming back in the page; they only choose a selected option, escaped."""
    page = client.get('/?sort="><script>alert(1)</script>&dir="><script>alert(2)</script>')
    assert page.status_code == 200
    assert b"<script>alert" not in page.data


def test_the_odometer_can_be_estimated_for_a_car_teslamate_does_not_track(client, admin):
    admin.execute("INSERT INTO garagebooks.car (id, name) VALUES (7, 'Petrol car')")
    admin.execute("INSERT INTO garagebooks.odometer_reading (car_id, km, read_at) VALUES "
                  "(7, 10000, '2026-01-01 12:00+10'), (7, 12000, '2026-03-02 12:00+10')")        # 60 days, 2,000 km
    q = lambda car, day: client.get(f"/api/odometer?car_id={car}&date={day}&time=12:00&estimate=1").get_json()
    assert q(7, "2026-02-01") == {"odometer_km": 11033}        # between the readings, in proportion to the time
    assert q(7, "2026-03-12") == {"odometer_km": 12333}        # after the last, at the pace of the readings
    assert q(7, "2027-01-01") == {"odometer_km": None}         # too long after the last reading to say
    assert q(1, "2026-02-01") == {"odometer_km": None}         # a car TeslaMate tracks has its own figures
    assert client.get("/api/odometer?car_id=7&date=2026-02-01&time=12:00").get_json() == {"odometer_km": None}   # not estimated unasked


def test_the_form_offers_to_estimate_the_odometer(client):
    page = client.get("/new").data.decode()
    assert 'id="estimate-odometer"' in page and "Estimate from recent readings" in page
