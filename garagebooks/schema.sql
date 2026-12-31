-- GarageBooks schema. Idempotent: safe to re-run (scripts/provision-db.sh
-- does so on every deploy). Lives in its own `garagebooks` schema. Beside TeslaMate
-- that is TeslaMate's database, so Grafana needs no second datasource; with no
-- TeslaMate it is any PostgreSQL database. Nothing here needs TeslaMate's tables
-- (cars, positions, charging_processes) to exist: where they do, they are read,
-- never changed and never pointed at by a foreign key.
--
-- Run as the database superuser/owner, NOT as the app role: it creates the
-- schema and the reporting view.

-- Releases up to 0.4.0-rc1 called the schema `expenses`. Rename it, with everything in it, the
-- first time this release starts. Only a schema that is ours (it has our `setting` table), and
-- only while there is no `garagebooks` schema yet: another app's `expenses` is left alone.
DO $$
BEGIN
    IF to_regclass('expenses.setting') IS NOT NULL AND to_regnamespace('garagebooks') IS NULL THEN
        ALTER SCHEMA expenses RENAME TO garagebooks;
    END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS garagebooks;

-- kind: 'purchase' = capital cost (what you paid for the car),
--       'running'  = everything spent keeping it on the road.
CREATE TABLE IF NOT EXISTS garagebooks.category (
    id        smallserial PRIMARY KEY,
    name      text NOT NULL UNIQUE CHECK (btrim(name) <> ''),
    kind      text NOT NULL DEFAULT 'running' CHECK (kind IN ('purchase', 'running', 'energy')),
    sort_order integer NOT NULL DEFAULT 100
);
-- kind 'energy' = charging and fuel entered by hand: what TeslaMate's charging costs are for a
-- car it tracks. Databases made before it existed get the wider check.
ALTER TABLE garagebooks.category DROP CONSTRAINT IF EXISTS category_kind_check;
ALTER TABLE garagebooks.category ADD CONSTRAINT category_kind_check
    CHECK (kind IN ('purchase', 'running', 'energy'));

INSERT INTO garagebooks.category (name, kind, sort_order) VALUES
    ('Initial purchase',  'purchase',  10),
    ('Insurance',         'running',   20),
    ('Registration',      'running',   30),
    ('Tyres',             'running',   40),
    ('Charging',          'energy',    90),
    ('Fuel',              'energy',    95)
ON CONFLICT (name) DO NOTHING;

-- The cars. GarageBooks keeps its own list, so a car needs no TeslaMate: one added by hand has
-- teslamate_car_id NULL. A car TeslaMate tracks is added by sync_teslamate_cars() below, with
-- TeslaMate's own id where that is free (so nothing that was saved against it moves), and
-- follows TeslaMate's name until it is renamed here (name_from_teslamate). The link is not a
-- foreign key: TeslaMate may be absent, and may delete its car without asking us.
--   kind: BEV (battery electric), ICE (petrol or diesel), PHEV (plug-in hybrid), HEV (hybrid)
-- Cars added by hand are numbered from 1000, clear of TeslaMate's own small ids.
CREATE SEQUENCE IF NOT EXISTS garagebooks.car_id_seq AS smallint START 1000 MINVALUE 1000;
CREATE TABLE IF NOT EXISTS garagebooks.car (
    id                  smallint PRIMARY KEY DEFAULT nextval('garagebooks.car_id_seq'),
    name                text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 100),
    kind                text NOT NULL DEFAULT 'BEV' CHECK (kind IN ('BEV', 'ICE', 'PHEV', 'HEV')),
    make                text CHECK (make IS NULL OR (btrim(make) <> '' AND length(make) <= 60)),
    model               text CHECK (model IS NULL OR (btrim(model) <> '' AND length(model) <= 60)),
    teslamate_car_id    smallint UNIQUE,
    name_from_teslamate boolean NOT NULL DEFAULT false,
    created_at          timestamptz NOT NULL DEFAULT now()
);

-- Selling the car: when (a moment, entered as a date in APP_TZ) and for how much. Both or neither.
-- Added to databases made before it existed; safe to run again.
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS sold_at timestamptz;
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS sale_price numeric(12,2) CHECK (sale_price >= 0);
ALTER TABLE garagebooks.car DROP CONSTRAINT IF EXISTS car_sale_both;
ALTER TABLE garagebooks.car ADD CONSTRAINT car_sale_both CHECK ((sold_at IS NULL) = (sale_price IS NULL));

-- Adds a row for each TeslaMate car that has none, and keeps the names of cars not renamed here
-- in step. Returns how many it added. Does nothing when there is no TeslaMate. Run on every
-- start and by the app from time to time, as whoever calls it (the app's role may read cars).
CREATE OR REPLACE FUNCTION garagebooks.sync_teslamate_cars() RETURNS integer
LANGUAGE plpgsql AS $fn$
DECLARE
    tm    record;
    added integer := 0;
BEGIN
    IF to_regclass('public.cars') IS NULL THEN
        RETURN 0;
    END IF;
    FOR tm IN
        SELECT c.id, left(COALESCE(NULLIF(btrim(c.name), ''), NULLIF(right(c.vin, 6), ''), 'Car ' || c.id), 100) AS name,
               NULLIF(left(btrim(c.model), 60), '') AS model
        FROM public.cars c
        WHERE NOT EXISTS (SELECT 1 FROM garagebooks.car g WHERE g.teslamate_car_id = c.id)
        ORDER BY c.id
    LOOP
        INSERT INTO garagebooks.car (id, name, kind, make, model, teslamate_car_id, name_from_teslamate)
        VALUES (CASE WHEN EXISTS (SELECT 1 FROM garagebooks.car g WHERE g.id = tm.id)
                     THEN nextval('garagebooks.car_id_seq') ELSE tm.id END,
                tm.name, 'BEV', 'Tesla', tm.model, tm.id, true);
        added := added + 1;
    END LOOP;
    UPDATE garagebooks.car g
       SET name = left(btrim(c.name), 100)
      FROM public.cars c
     WHERE g.teslamate_car_id = c.id AND g.name_from_teslamate
       AND NULLIF(btrim(c.name), '') IS NOT NULL AND g.name <> left(btrim(c.name), 100);
    RETURN added;
END
$fn$;
SELECT garagebooks.sync_teslamate_cars();

-- Odometer readings entered by hand: the odometer for a car TeslaMate doesn't track, and for
-- any car while TeslaMate can't be read. An expense's own odometer counts as a reading too.
CREATE TABLE IF NOT EXISTS garagebooks.odometer_reading (
    id       bigserial PRIMARY KEY,
    car_id   smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    read_at  timestamptz NOT NULL,
    km       numeric(9, 1) NOT NULL CHECK (km >= 0),
    UNIQUE (car_id, read_at)
);

-- Novated leases (roadmap L1): what the provider's statement says about the lease behind a car.
-- A car can have several over time (a refinance starts a new one from its date); the app keeps
-- their date ranges from overlapping. Dates are plain dates. Money is dollars. Nothing personal is
-- stored here (no names, employer, payroll or bank numbers). The statutory percentage is data,
-- never a constant in code that calculates.
CREATE TABLE IF NOT EXISTS garagebooks.lease (
    id                      serial PRIMARY KEY,
    car_id                  smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    package_name            text CHECK (package_name IS NULL OR (btrim(package_name) <> '' AND length(package_name) <= 100)),
    financier               text NOT NULL CHECK (btrim(financier) <> '' AND length(financier) <= 100),
    start_date              date NOT NULL,
    end_date                date NOT NULL,
    refinance_date          date,
    term_months             smallint NOT NULL CHECK (term_months BETWEEN 1 AND 120),
    pay_frequency           text NOT NULL CHECK (pay_frequency IN ('weekly', 'fortnightly', 'monthly')),
    pretax_payment          numeric(12, 2) NOT NULL DEFAULT 0 CHECK (pretax_payment >= 0),
    posttax_payment         numeric(12, 2) NOT NULL DEFAULT 0 CHECK (posttax_payment >= 0),
    admin_fee               numeric(12, 2) NOT NULL DEFAULT 0 CHECK (admin_fee >= 0),
    car_cost                numeric(12, 2) CHECK (car_cost IS NULL OR car_cost >= 0),
    residual_amount         numeric(12, 2) CHECK (residual_amount IS NULL OR residual_amount >= 0),
    residual_percent        numeric(6, 3) CHECK (residual_percent IS NULL OR residual_percent BETWEEN 0 AND 100),
    fbt_base_value          numeric(12, 2) CHECK (fbt_base_value IS NULL OR fbt_base_value >= 0),
    fbt_method              text NOT NULL DEFAULT 'statutory' CHECK (fbt_method IN ('statutory', 'operating_cost')),
    statutory_percent       numeric(5, 2) NOT NULL DEFAULT 20 CHECK (statutory_percent BETWEEN 0 AND 100),
    ev_exempt               boolean NOT NULL DEFAULT false,
    tax_treatment           text CHECK (tax_treatment IS NULL OR tax_treatment IN ('employee_contribution', 'other')),
    tax_treatment_note      text CHECK (tax_treatment_note IS NULL OR (btrim(tax_treatment_note) <> '' AND length(tax_treatment_note) <= 100)),
    estimated_km_per_year   integer CHECK (estimated_km_per_year IS NULL OR estimated_km_per_year BETWEEN 0 AND 1000000),
    rego_expiry             date,
    rego_renewed_by_provider boolean NOT NULL DEFAULT false,
    created_at              timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date > start_date),
    CHECK (refinance_date IS NULL OR (refinance_date >= start_date AND refinance_date <= end_date))
);
CREATE INDEX IF NOT EXISTS lease_car_idx ON garagebooks.lease (car_id, start_date);

-- The provider's yearly budget for each running cost (a "pool"). Each row holds from its date until
-- a later row for the same pool: a re-budget adds a row, so earlier periods are never rewritten.
-- Entering a lease adds the first set, effective from the lease's start date.
--   pool: lease, fuel_charging (fuel or charging), insurance, registration (and CTP), maintenance,
--         tyres, other (other running costs)
CREATE TABLE IF NOT EXISTS garagebooks.lease_budget (
    lease_id       integer NOT NULL REFERENCES garagebooks.lease (id) ON DELETE CASCADE,
    pool           text NOT NULL CHECK (pool IN ('lease', 'fuel_charging', 'insurance', 'registration',
                                                 'maintenance', 'tyres', 'other')),
    yearly_amount  numeric(12, 2) NOT NULL CHECK (yearly_amount >= 0),
    effective_from date NOT NULL,
    PRIMARY KEY (lease_id, pool, effective_from)
);

-- The FBT year (1 April to 31 March) a date falls in, as the year it starts in: 2025 is "FBT 2025-26".
-- The app, the dashboard and any query of your own share this one definition; pass the date in the
-- time zone you mean (occurred_at AT TIME ZONE 'Australia/Brisbane')::date. Roadmap L2.
CREATE OR REPLACE FUNCTION garagebooks.fbt_year(d date) RETURNS integer
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
AS $$ SELECT CASE WHEN EXTRACT(month FROM d) >= 4 THEN EXTRACT(year FROM d)::integer
                  ELSE EXTRACT(year FROM d)::integer - 1 END $$;

-- The pool each category's expenses are paid from, or NULL for none. Added once, with defaults for
-- the standard categories; after that the owner's edits (on the Categories page) are never overwritten.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category'
                     AND column_name = 'budget_pool') THEN
        ALTER TABLE garagebooks.category ADD COLUMN budget_pool text
            CHECK (budget_pool IS NULL OR budget_pool IN ('lease', 'fuel_charging', 'insurance', 'registration',
                                                          'maintenance', 'tyres', 'other'));
        UPDATE garagebooks.category SET budget_pool = 'insurance' WHERE name = 'Insurance';
        UPDATE garagebooks.category SET budget_pool = 'registration' WHERE name = 'Registration';
        UPDATE garagebooks.category SET budget_pool = 'tyres' WHERE name IN ('Tyres', 'Wheel alignment', 'Tyre rotation');
        UPDATE garagebooks.category SET budget_pool = 'maintenance' WHERE name IN ('Cabin air filter', 'Air filter');
        UPDATE garagebooks.category SET budget_pool = 'fuel_charging' WHERE name IN ('Charging', 'Fuel');
    END IF;
END $$;

-- Subfolder of the car's OneDrive folder that this category's invoices are uploaded
-- into (created on demand). NULL = a subfolder named after the category. The column
-- is added once, with sensible defaults for the standard categories; after that the
-- owner's edits (on the Categories page) are never overwritten.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category'
                     AND column_name = 'upload_folder') THEN
        ALTER TABLE garagebooks.category ADD COLUMN upload_folder text
            CHECK (upload_folder IS NULL OR (btrim(upload_folder) <> '' AND length(upload_folder) <= 255));
        UPDATE garagebooks.category SET upload_folder = 'Maintenance'
            WHERE name IN ('Tyres', 'Cabin air filter', 'Air filter', 'Wheel alignment', 'Tyre rotation');
        UPDATE garagebooks.category SET upload_folder = name WHERE name IN ('Insurance', 'Registration');
    END IF;
END $$;

-- What the invoice importer has learned from the owner's corrections. Labels only (the
-- words printed beside a value, e.g. 'annual premium'), never amounts or document text.
-- A label is trusted once it has been confirmed `hits` >= 2 times.
CREATE TABLE IF NOT EXISTS garagebooks.learned_label (
    field text NOT NULL CHECK (field IN ('amount', 'date', 'odometer_km')),
    label text NOT NULL CHECK (length(label) BETWEEN 3 AND 40),
    hits  integer NOT NULL DEFAULT 1,
    PRIMARY KEY (field, label)
);
-- Vendor (lower case) -> the category the owner gave its invoices.
CREATE TABLE IF NOT EXISTS garagebooks.learned_vendor (
    vendor      text NOT NULL CHECK (length(vendor) BETWEEN 1 AND 100),
    category_id smallint NOT NULL REFERENCES garagebooks.category (id) ON DELETE CASCADE,
    hits        integer NOT NULL DEFAULT 1,
    PRIMARY KEY (vendor, category_id)
);

-- PDFs in a car's folder the owner marked "skip" on the import page, so they stop being
-- offered. Keyed by the file's link (or its path, in the folder on the server), the same thing
-- an imported expense stores.
CREATE TABLE IF NOT EXISTS garagebooks.import_skip (
    car_id smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    url    text NOT NULL CHECK (url <> ''),
    PRIMARY KEY (car_id, url)
);

-- Settings, saved from the app's Settings page (the same idea as TeslaMate's own).
-- A single row. Both are optional, and http(s) only: they are rendered as links.
--   app_url  where this app is published; the Grafana dashboard links back to it
--   grafana_url   the Grafana dashboard for this app; the app's header links to it
CREATE TABLE IF NOT EXISTS garagebooks.setting (
    id            smallint PRIMARY KEY CHECK (id = 1),
    app_url  text CHECK (app_url IS NULL OR app_url ~* '^https?://[^[:space:]]+$'),
    grafana_url   text CHECK (grafana_url IS NULL OR grafana_url ~* '^https?://[^[:space:]]+$')
);
-- Added after the table first shipped, so existing databases get it too.
--   invoice_date_format  the date in uploaded invoice names (yyyy, yy, mm, dd); NULL = yymmdd
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS invoice_date_format text
    CHECK (invoice_date_format IS NULL OR length(invoice_date_format) <= 20);
--   invoice_name_format  the file name template (%date %category %vendor %car %amount); NULL = the original style
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS invoice_name_format text
    CHECK (invoice_name_format IS NULL OR length(invoice_name_format) <= 100);
--   multi_amount         which figure to take when an invoice offers several (6 or 12 months): max, min or blank; NULL = max
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS multi_amount text
    CHECK (multi_amount IS NULL OR multi_amount IN ('max', 'min', 'blank'));
INSERT INTO garagebooks.setting (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
-- Up to 0.4.0-rc1: app_url was called expenses_url, and the dashboard's uid was tm-expenses-tco,
-- which a saved dashboard link still names. Both follow the rename, once.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'garagebooks' AND table_name = 'setting'
                 AND column_name = 'expenses_url') THEN
        ALTER TABLE garagebooks.setting RENAME COLUMN expenses_url TO app_url;
        ALTER TABLE garagebooks.setting RENAME CONSTRAINT setting_expenses_url_check TO setting_app_url_check;
    END IF;
END $$;
UPDATE garagebooks.setting SET grafana_url = replace(grafana_url, '/d/tm-expenses-tco', '/d/garagebooks-tco')
    WHERE grafana_url LIKE '%/d/tm-expenses-tco%';

CREATE TABLE IF NOT EXISTS garagebooks.expense (
    id           bigserial PRIMARY KEY,
    car_id       smallint NOT NULL REFERENCES garagebooks.car (id),
    category_id  smallint NOT NULL REFERENCES garagebooks.category (id),
    -- Moment the cost was incurred (timestamptz; the UI enters it in APP_TZ).
    occurred_at  timestamptz NOT NULL,
    -- Negative for a rebate or refund (it reduces the totals).
    amount       numeric(12, 2) NOT NULL,
    -- Odometer in km at occurred_at. Optional: not every cost has a reading to go with it.
    odometer_km  numeric(9, 1) CHECK (odometer_km IS NULL OR odometer_km >= 0),
    vendor       text,
    notes        text,
    -- Link to the PDF invoice (a cloud-storage share link). https only: it is rendered
    -- as an <a href>, so never allow javascript:/data: schemes in here.
    invoice_url  text CHECK (invoice_url IS NULL OR invoice_url ~* '^https://[^[:space:]]+$'),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- An invoice kept in the folder on the server (INVOICES_DIR) rather than behind a link: its path
-- below that folder, always starting with '/', so remounting the folder elsewhere breaks nothing.
-- The app serves it at /invoice/<id>.
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS invoice_path text
    CHECK (invoice_path IS NULL OR (invoice_path LIKE '/_%' AND length(invoice_path) <= 1024));

-- The TeslaMate charge an expense documents: set by the Tesla invoice sync when it wrote the invoiced amount into that
-- charge's cost. The expense then holds the invoice at 0.00 (TeslaMate's charge carries the cost, so the totals count it
-- once), and its notes say what was invoiced. Not a foreign key: TeslaMate may be absent, and may delete a charge.
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS teslamate_charge_id integer;

CREATE INDEX IF NOT EXISTS expense_car_time_idx ON garagebooks.expense (car_id, occurred_at);
CREATE INDEX IF NOT EXISTS expense_category_idx ON garagebooks.expense (category_id);

-- The folder each car's invoice PDFs go to, chosen on the app's OneDrive or Invoice
-- folder page. OneDrive uploads go by folder_id, so renaming or moving the folder in OneDrive
-- doesn't break them; folder_path is only for showing where that is.
CREATE TABLE IF NOT EXISTS garagebooks.car_folder (
    car_id      smallint PRIMARY KEY REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    folder_id   text NOT NULL CHECK (folder_id <> ''),
    folder_path text NOT NULL
);
-- Where that folder is: OneDrive (the only choice when the table first shipped) or the folder on
-- the server, in which case folder_id is its path below INVOICES_DIR. One or the other per car.
ALTER TABLE garagebooks.car_folder ADD COLUMN IF NOT EXISTS backend text NOT NULL DEFAULT 'onedrive'
    CHECK (backend IN ('onedrive', 'local'));

-- The OneDrive connection: at most one row. client_id/client_secret are the
-- installer's own Entra app registration, entered on the OneDrive page.
-- client_secret, refresh_token and auth_state are encrypted by the app with
-- GARAGEBOOKS_ENCRYPTION_KEY, so a database dump or backup on its own can't open the
-- drive. auth_state holds the state and PKCE verifier of a sign-in in progress.
CREATE TABLE IF NOT EXISTS garagebooks.onedrive_account (
    id              boolean PRIMARY KEY DEFAULT true CHECK (id),
    client_id       text,
    client_secret   text,
    secret_expires  date,
    account         text,
    refresh_token   text,
    auth_state      text,
    auth_expires_at timestamptz,
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- Up to 0.4.0 these three tables pointed at TeslaMate's public.cars. Point them at our own
-- car table instead (every TeslaMate car has a row there with the same id by now, so nothing
-- moves), which also stops our foreign key standing in the way of TeslaMate deleting a car.
DO $$
DECLARE
    fk record;
BEGIN
    FOR fk IN
        SELECT con.conname, con.conrelid::regclass AS tbl, con.confdeltype
        FROM pg_constraint con
        JOIN pg_class t   ON t.oid = con.conrelid    JOIN pg_namespace tn ON tn.oid = t.relnamespace
        JOIN pg_class ref ON ref.oid = con.confrelid JOIN pg_namespace rn ON rn.oid = ref.relnamespace
        WHERE con.contype = 'f' AND tn.nspname = 'garagebooks' AND rn.nspname = 'public' AND ref.relname = 'cars'
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', fk.tbl, fk.conname);
        EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I FOREIGN KEY (car_id) REFERENCES garagebooks.car (id)%s',
                       fk.tbl, fk.conname, CASE fk.confdeltype WHEN 'c' THEN ' ON DELETE CASCADE' ELSE '' END);
    END LOOP;
END $$;

-- One row per car: everything the TCO dashboard's headline panels need, so the
-- definitions (what counts as "start odometer", what is charging) live in one
-- place instead of being copy-pasted across panels.
--   charging_total            charging and fuel: TeslaMate's charging costs plus 'energy' expenses
--   teslamate_charging_total  TeslaMate's part of that alone (0 for a car it doesn't track)
--   start_km    odometer when you bought it (purchase expense), else the lowest odometer known
--   current_km  the highest odometer known: TeslaMate's, a reading entered by hand, an expense's
--   owned_since purchase date, else the earliest position, reading or expense
--   sale_price, sold_at   what the car sold for and when (NULL while it is owned); tco is net of the sale price
--   owned_until the sale date (never before owned_since), NULL while owned: time owned and the per-day
--               and per-month figures stop there. current_km for a sold car is the highest odometer
--               known at or before the sale.
--
-- The view comes in two forms, built by build_ownership(): with TeslaMate's charging costs
-- and positions, or without them (there is no TeslaMate, or the app is holding its figures
-- back: it can't be read, or is a version the app wasn't tested with). Without them, a car
-- that TeslaMate tracks has NULL where the answer needs TeslaMate (charging_total, tco),
-- never a wrong zero; a car entered by hand is complete either way. The columns and their
-- types are the same in both forms. Returns whether TeslaMate's tables are in the view.
--
-- SECURITY DEFINER, so the app's least-privilege role can switch forms as TeslaMate comes and
-- goes; its only input is the boolean.
CREATE OR REPLACE FUNCTION garagebooks.build_ownership(use_teslamate boolean DEFAULT true) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    tm       boolean := COALESCE(use_teslamate, false)
                        AND to_regclass('public.charging_processes') IS NOT NULL
                        AND to_regclass('public.positions') IS NOT NULL;
    charging text;
    odometer text;
    body     text;
BEGIN
  LOOP
    charging := 'CROSS JOIN (SELECT NULL::numeric AS charging_total) ch';
    odometer := 'CROSS JOIN (SELECT NULL::double precision AS first_km, NULL::double precision AS last_km,
                                    NULL::timestamptz AS first_at) pos';
    IF tm THEN
        charging := 'LEFT JOIN LATERAL (
            SELECT SUM(cp.cost)::numeric AS charging_total
            FROM public.charging_processes cp
            WHERE cp.car_id = car.teslamate_car_id
        ) ch ON true';
        odometer := 'LEFT JOIN LATERAL (
            SELECT MIN(p.odometer)::double precision AS first_km,
                   MAX(p.odometer) FILTER (WHERE car.sold_at IS NULL OR p.date <= car.sold_at AT TIME ZONE ''UTC'')::double precision AS last_km,
                   MIN(p.date) AT TIME ZONE ''UTC''  AS first_at
            FROM public.positions p
            WHERE p.car_id = car.teslamate_car_id
        ) pos ON true';
    END IF;
    body := format($view$
SELECT
    v.car_id, v.car_name, v.purchase_total, v.running_total, v.charging_total,
    v.purchase_total + v.running_total + v.charging_total - COALESCE(v.sale_price, 0) AS tco,
    v.start_km, v.current_km,
    -- No odometer known => no distance, not 0.
    CASE WHEN v.current_km IS NULL THEN NULL
         ELSE GREATEST(v.current_km - v.start_km, 0)
    END AS distance_km,
    v.owned_since, v.teslamate_charging_total,
    v.sale_price, v.sold_at,
    CASE WHEN v.sold_at IS NULL THEN NULL ELSE GREATEST(v.sold_at, v.owned_since) END AS owned_until
FROM (
    SELECT
        car.id                                         AS car_id,
        car.name::text                                 AS car_name,
        COALESCE(ex.purchase_total, 0)::numeric        AS purchase_total,
        COALESCE(ex.running_total, 0)::numeric         AS running_total,
        (tmc.total + COALESCE(ex.energy_total, 0))::numeric AS charging_total,
        COALESCE(ex.purchase_km::double precision, LEAST(pos.first_km, man.first_km)) AS start_km,
        GREATEST(pos.last_km, man.last_km)             AS current_km,
        COALESCE(ex.purchase_at, LEAST(pos.first_at, man.first_at, ex.first_at)) AS owned_since,
        tmc.total                                      AS teslamate_charging_total,
        car.sale_price, car.sold_at
    FROM garagebooks.car car
    LEFT JOIN LATERAL (
        SELECT
            SUM(e.amount) FILTER (WHERE c.kind = 'purchase') AS purchase_total,
            SUM(e.amount) FILTER (WHERE c.kind = 'running')  AS running_total,
            SUM(e.amount) FILTER (WHERE c.kind = 'energy')   AS energy_total,
            (ARRAY_AGG(e.odometer_km ORDER BY e.occurred_at)
                FILTER (WHERE c.kind = 'purchase' AND e.odometer_km IS NOT NULL))[1] AS purchase_km,
            MIN(e.occurred_at) FILTER (WHERE c.kind = 'purchase') AS purchase_at,
            MIN(e.occurred_at) AS first_at
        FROM garagebooks.expense e
        JOIN garagebooks.category c ON c.id = e.category_id
        WHERE e.car_id = car.id
    ) ex ON true
    LEFT JOIN LATERAL (
        SELECT MIN(r.km)::double precision AS first_km, MAX(r.km) FILTER (WHERE car.sold_at IS NULL OR r.at <= car.sold_at)::double precision AS last_km,
               MIN(r.at) AS first_at
        FROM (
            SELECT o.km, o.read_at AS at FROM garagebooks.odometer_reading o WHERE o.car_id = car.id
            UNION ALL
            SELECT e.odometer_km, e.occurred_at FROM garagebooks.expense e
            WHERE e.car_id = car.id AND e.odometer_km IS NOT NULL
        ) r
    ) man ON true
    %s
    %s
    -- TeslaMate's charging for this car: its total, 0 for a car it doesn't track, and NULL
    -- (unknown) for a car it tracks while its tables are not in this view.
    CROSS JOIN LATERAL (
        SELECT CASE WHEN car.teslamate_car_id IS NULL THEN 0::numeric
                    WHEN %L THEN COALESCE(ch.charging_total, 0)
               END AS total
    ) tmc
) v$view$, charging, odometer, tm);
    BEGIN
        BEGIN
            EXECUTE 'CREATE OR REPLACE VIEW garagebooks.ownership AS' || body;
        EXCEPTION WHEN invalid_table_definition THEN
            -- A view from an older release, whose columns took TeslaMate's types: make it afresh.
            EXECUTE 'DROP VIEW garagebooks.ownership';
            EXECUTE 'CREATE VIEW garagebooks.ownership AS' || body;
        END;
        RETURN tm;
    EXCEPTION WHEN OTHERS THEN
        -- TeslaMate's tables are not as expected (a column renamed, say): build the form without
        -- them, so a TeslaMate that changed never stops GarageBooks starting.
        IF NOT tm THEN
            RAISE;
        END IF;
        RAISE WARNING 'garagebooks.ownership is built without TeslaMate: %', SQLERRM;
        tm := false;
    END;
  END LOOP;
END
$fn$;
REVOKE ALL ON FUNCTION garagebooks.build_ownership(boolean) FROM PUBLIC;
SELECT garagebooks.build_ownership(true);

-- Rebates and refunds are negative amounts. Databases made before that allowed them still carry
-- the old CHECK (amount >= 0); drop it (a no-op once gone).
ALTER TABLE garagebooks.expense DROP CONSTRAINT IF EXISTS expense_amount_check;

-- Reminders (roadmap item 4): service and paperwork that fall due on a date, an odometer reading
-- or whichever comes first. What is due is worked out when a page or the dashboard is viewed (the
-- app's reminders.status() and the dashboard's Reminders panel share the lead times below), never
-- stored. A resolved reminder is kept, with the expense that did the job; a recurring one makes
-- the next when it is resolved, and previous_id links the chain back. edited_at is set when the owner
-- changes a reminder, so un-resolving can tell an automatic next reminder from one they touched.
CREATE TABLE IF NOT EXISTS garagebooks.reminder (
    id                  serial PRIMARY KEY,
    car_id              smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    title               text NOT NULL CHECK (btrim(title) <> '' AND length(title) <= 100),
    category_id         smallint REFERENCES garagebooks.category (id) ON DELETE SET NULL,
    due_date            date,
    due_km              numeric(9, 1) CHECK (due_km IS NULL OR due_km >= 0),
    lead_days           integer NOT NULL DEFAULT 30 CHECK (lead_days BETWEEN 0 AND 3650),
    lead_km             numeric(9, 1) NOT NULL DEFAULT 1000 CHECK (lead_km >= 0),
    every_months        integer CHECK (every_months IS NULL OR every_months BETWEEN 1 AND 600),
    every_km            numeric(9, 1) CHECK (every_km IS NULL OR every_km > 0),
    notes               text CHECK (notes IS NULL OR length(notes) <= 2000),
    resolved_at         timestamptz,
    resolved_expense_id bigint REFERENCES garagebooks.expense (id) ON DELETE SET NULL,
    resolved_km         numeric(9, 1),
    previous_id         integer REFERENCES garagebooks.reminder (id) ON DELETE SET NULL,
    edited_at           timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    CHECK (due_date IS NOT NULL OR due_km IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS reminder_car_idx ON garagebooks.reminder (car_id) WHERE resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS reminder_previous_idx ON garagebooks.reminder (previous_id);

-- (service_item_id is NULL here and filled in by the redefinition at the end of this file, once service_item exists;
-- next_lease_start is NULL here and in the next one, and filled in by the last.)
-- Everything that is due, in one place for the app and Grafana: the open reminders, plus two derived
-- from a car's current lease, so they follow the lease and can't drift from it (the lease that
-- covers today, else the next to start): registration expiry, which is informational when the provider renews it,
-- and the lease's end, with a longer lead time. reminder_id is NULL for a derived one.
-- (Dates use the database's own day; the app works out "today" in APP_TZ for its pages.)
CREATE OR REPLACE VIEW garagebooks.reminder_due AS
SELECT 'reminder'::text AS kind, r.id AS reminder_id, r.car_id, r.title, r.category_id, r.due_date,
       r.due_km, r.lead_days, r.lead_km, false AS informational, NULL::smallint AS service_item_id,
       NULL::date AS next_lease_start
FROM garagebooks.reminder r
WHERE r.resolved_at IS NULL
UNION ALL
SELECT 'registration', NULL::integer, cl.car_id, 'Registration expires', NULL::smallint, cl.rego_expiry,
       NULL::numeric(9, 1), 30, 0::numeric(9, 1), cl.rego_renewed_by_provider, NULL::smallint, NULL::date
FROM garagebooks.lease cl
WHERE cl.rego_expiry IS NOT NULL
  AND cl.id = (SELECT l.id FROM garagebooks.lease l WHERE l.car_id = cl.car_id AND l.end_date >= CURRENT_DATE
               ORDER BY l.start_date LIMIT 1)
UNION ALL
SELECT 'lease_end', NULL::integer, cl.car_id, 'Lease ends', NULL::smallint, cl.end_date,
       NULL::numeric(9, 1), 90, 0::numeric(9, 1), false, NULL::smallint, NULL::date
FROM garagebooks.lease cl
WHERE cl.id = (SELECT l.id FROM garagebooks.lease l WHERE l.car_id = cl.car_id AND l.end_date >= CURRENT_DATE
               ORDER BY l.start_date LIMIT 1);
-- Change history: an append-only log of every add, edit and delete of an expense or a category,
-- written by triggers, so changes made by other tools straight in the database are caught too.
--   actor      who, from the identity header the sign-in gate sets (AUTH_USER_HEADER); NULL = unknown
--   row_id     the changed row's id; before_row / after_row are the whole row as jsonb
-- Only the history before this release is missing: nothing is invented for it.
CREATE TABLE IF NOT EXISTS garagebooks.change_log (
    id         bigserial PRIMARY KEY,
    changed_at timestamptz NOT NULL DEFAULT now(),
    actor      text,
    table_name text NOT NULL CHECK (table_name IN ('expense', 'category')),
    row_id     bigint NOT NULL,
    operation  text NOT NULL CHECK (operation IN ('insert', 'update', 'delete')),
    before_row jsonb,
    after_row  jsonb
);
CREATE INDEX IF NOT EXISTS change_log_time_idx ON garagebooks.change_log (changed_at DESC, id DESC);

CREATE OR REPLACE FUNCTION garagebooks.log_change() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    old_row jsonb := CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE to_jsonb(OLD) END;
    new_row jsonb := CASE WHEN TG_OP = 'DELETE' THEN NULL ELSE to_jsonb(NEW) END;
BEGIN
    -- The app stamps updated_at on every save: an edit that changes nothing else is not a change.
    IF TG_OP = 'UPDATE' AND (old_row - 'updated_at') = (new_row - 'updated_at') THEN
        RETURN NULL;
    END IF;
    INSERT INTO garagebooks.change_log (actor, table_name, row_id, operation, before_row, after_row)
    VALUES (NULLIF(left(btrim(current_setting('garagebooks.actor', true)), 200), ''), TG_TABLE_NAME,
            (COALESCE(new_row, old_row) ->> 'id')::bigint, lower(TG_OP), old_row, new_row);
    RETURN NULL;
END
$fn$;

DROP TRIGGER IF EXISTS log_change ON garagebooks.expense;
CREATE TRIGGER log_change AFTER INSERT OR UPDATE OR DELETE ON garagebooks.expense
    FOR EACH ROW EXECUTE FUNCTION garagebooks.log_change();
DROP TRIGGER IF EXISTS log_change ON garagebooks.category;
CREATE TRIGGER log_change AFTER INSERT OR UPDATE OR DELETE ON garagebooks.category
    FOR EACH ROW EXECUTE FUNCTION garagebooks.log_change();

CREATE OR REPLACE FUNCTION garagebooks.change_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'garagebooks.change_log is append-only';
END
$fn$;

DROP TRIGGER IF EXISTS append_only ON garagebooks.change_log;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON garagebooks.change_log
    FOR EACH ROW EXECUTE FUNCTION garagebooks.change_log_append_only();
DROP TRIGGER IF EXISTS append_only_truncate ON garagebooks.change_log;
CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON garagebooks.change_log
    FOR EACH STATEMENT EXECUTE FUNCTION garagebooks.change_log_append_only();

-- Lease details, second pass. Added to databases made before them; safe to run again.
--   associate_lease  the car is owned outright and leased to the employer by an associate: there is
--                    no financier and no residual (balloon), so those are left empty
--   form_url / form_path            the provider's lease form the details were read from, kept for reference
--   agreement_url / agreement_path  the lease agreement, kept for reference and never read
-- Each document is a link (OneDrive) or a path in the invoice folder on the server, as an expense's invoice is.
ALTER TABLE garagebooks.lease ALTER COLUMN financier DROP NOT NULL;
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS associate_lease boolean NOT NULL DEFAULT false;
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS form_url text
    CHECK (form_url IS NULL OR form_url ~* '^https://[^[:space:]]+$');
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS form_path text
    CHECK (form_path IS NULL OR (form_path LIKE '/_%' AND length(form_path) <= 1024));
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS agreement_url text
    CHECK (agreement_url IS NULL OR agreement_url ~* '^https://[^[:space:]]+$');
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS agreement_path text
    CHECK (agreement_path IS NULL OR (agreement_path LIKE '/_%' AND length(agreement_path) <= 1024));
-- Lease budgets (the provider's yearly budget pools) are optional and off until turned on in Settings:
-- the lease pages, the Categories page and the FBT year report leave them out while this is false.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS lease_budgets boolean NOT NULL DEFAULT false;

-- Claims (roadmap L3, the "claimed" part): an expense sent to the salary packaging provider through a
-- claims connector (see docs/claims-connector.md), kept so nothing is claimed twice. One row per
-- expense. ON DELETE RESTRICT: a claimed expense can't be deleted until its claim record is removed
-- (the app says so). `fields` is what the owner typed for the claim form, as sent. approved_amount,
-- paid_date and status_checked_at are filled in when the provider's statuses are refreshed.
CREATE TABLE IF NOT EXISTS garagebooks.expense_claim (
    expense_id        bigint PRIMARY KEY REFERENCES garagebooks.expense (id) ON DELETE RESTRICT,
    provider          text NOT NULL CHECK (btrim(provider) <> ''),
    provider_id       text NOT NULL CHECK (btrim(provider_id) <> ''),
    reference         text,
    status            text,
    amount            numeric(12, 2),
    gst               numeric(12, 2),
    fields            jsonb,
    submitted_at      timestamptz NOT NULL DEFAULT now(),
    status_checked_at timestamptz,
    approved_amount   numeric(12, 2),
    paid_date         date
);

-- The change history covers claims too. A claim has no id of its own: its row_id is the expense's.
-- status_checked_at moves on every refresh, so like updated_at it doesn't count as a change.
ALTER TABLE garagebooks.change_log DROP CONSTRAINT IF EXISTS change_log_table_name_check;
ALTER TABLE garagebooks.change_log ADD CONSTRAINT change_log_table_name_check
    CHECK (table_name IN ('expense', 'category', 'expense_claim'));

CREATE OR REPLACE FUNCTION garagebooks.log_change() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    old_row jsonb := CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE to_jsonb(OLD) END;
    new_row jsonb := CASE WHEN TG_OP = 'DELETE' THEN NULL ELSE to_jsonb(NEW) END;
BEGIN
    -- The app stamps updated_at on every save: an edit that changes nothing else is not a change.
    IF TG_OP = 'UPDATE' AND (old_row - 'updated_at' - 'status_checked_at') = (new_row - 'updated_at' - 'status_checked_at') THEN
        RETURN NULL;
    END IF;
    INSERT INTO garagebooks.change_log (actor, table_name, row_id, operation, before_row, after_row)
    VALUES (NULLIF(left(btrim(current_setting('garagebooks.actor', true)), 200), ''), TG_TABLE_NAME,
            COALESCE(COALESCE(new_row, old_row) ->> 'id', COALESCE(new_row, old_row) ->> 'expense_id')::bigint,
            lower(TG_OP), old_row, new_row);
    RETURN NULL;
END
$fn$;

DROP TRIGGER IF EXISTS log_change ON garagebooks.expense_claim;
CREATE TRIGGER log_change AFTER INSERT OR UPDATE OR DELETE ON garagebooks.expense_claim
    FOR EACH ROW EXECUTE FUNCTION garagebooks.log_change();

-- ---- the provider's transaction history (a cache) ----------------------------------------------------
-- What the claims connector says the provider paid or deducted, kept here so the Claims page can be filtered
-- and still opens when the connector is down. Rebuilt from the connector on every sync: nothing here is the
-- owner's own data, and it is not in the change history. (provider, provider_id) is the connector's own key.
-- kind: 'claim_payment' (a claim paid out), 'per_km_charging' (an electric car's cents-per-km home charging
-- reimbursement: it has no expense, and needs none) or 'other'. claim_provider_id is the claim it belongs to,
-- when the connector knows. expense_id is the expense it was matched to by the app (never by hand); deleting
-- the expense leaves the transaction unmatched.
CREATE TABLE IF NOT EXISTS garagebooks.provider_transaction (
    id                bigserial PRIMARY KEY,
    provider          text NOT NULL CHECK (btrim(provider) <> ''),
    provider_id       text NOT NULL CHECK (btrim(provider_id) <> ''),
    occurred_on       date NOT NULL,
    amount            numeric(12, 2) NOT NULL,
    gst               numeric(12, 2),
    type              text,
    status            text,
    description       text,
    payee             text,
    kind              text NOT NULL DEFAULT 'other' CHECK (kind IN ('claim_payment', 'per_km_charging', 'other')),
    car_id            integer REFERENCES garagebooks.car (id) ON DELETE SET NULL,
    claim_provider_id text,
    reference         text,
    expense_id        bigint REFERENCES garagebooks.expense (id) ON DELETE SET NULL,
    synced_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_id)
);
CREATE INDEX IF NOT EXISTS provider_transaction_on_idx ON garagebooks.provider_transaction (occurred_on DESC);
CREATE INDEX IF NOT EXISTS provider_transaction_expense_idx ON garagebooks.provider_transaction (expense_id);

-- The provider's claim history (also a cache): one row per claim line, so a payment, which may be only part of
-- a claim, can be checked against what the claim should have paid. expense_id is the expense the line is for:
-- the claim made from here (expense_claim.provider_id), else the one expense with the line's car, day and
-- amount. Both are set by the app, and a deleted expense leaves the line unmatched.
CREATE TABLE IF NOT EXISTS garagebooks.provider_claim (
    id              bigserial PRIMARY KEY,
    provider        text NOT NULL CHECK (btrim(provider) <> ''),
    provider_id     text NOT NULL CHECK (btrim(provider_id) <> ''),
    line_id         text NOT NULL DEFAULT '',
    reference       text,
    occurred_on     date NOT NULL,
    amount          numeric(12, 2) NOT NULL,
    approved_amount numeric(12, 2),
    status          text,
    paid_date       date,
    description     text,
    car_id          integer REFERENCES garagebooks.car (id) ON DELETE SET NULL,
    expense_id      bigint REFERENCES garagebooks.expense (id) ON DELETE SET NULL,
    synced_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_id, line_id)
);
CREATE INDEX IF NOT EXISTS provider_claim_expense_idx ON garagebooks.provider_claim (expense_id);
CREATE INDEX IF NOT EXISTS provider_claim_claim_idx ON garagebooks.provider_claim (provider_id);

-- Fetching the provider's history can take minutes (its own site is slow), so the app does it in the background
-- and keeps the state of the one running sync here, where every web worker can see it. One row, always id 1.
-- outcome: 'synced', 'signin' (the provider needs signing in) or 'problem' (message says why). A 'running' sync
-- older than half an hour is taken to have died with its worker.
CREATE TABLE IF NOT EXISTS garagebooks.provider_sync (
    id          integer PRIMARY KEY CHECK (id = 1),
    state       text NOT NULL DEFAULT 'idle' CHECK (state IN ('idle', 'running')),
    started_at  timestamptz,
    finished_at timestamptz,
    outcome     text CHECK (outcome IN ('synced', 'signin', 'problem')),
    message     text,
    since       date
);
INSERT INTO garagebooks.provider_sync (id) VALUES (1) ON CONFLICT DO NOTHING;

-- 'direct_payment': the provider paid something itself on the owner's behalf, with no claim made (a registration
-- renewal, say). It belongs to an expense like a claim does, and is matched to one by car, nearby day and amount.
ALTER TABLE garagebooks.provider_transaction DROP CONSTRAINT IF EXISTS provider_transaction_kind_check;
ALTER TABLE garagebooks.provider_transaction ADD CONSTRAINT provider_transaction_kind_check
    CHECK (kind IN ('claim_payment', 'per_km_charging', 'direct_payment', 'other'));

-- Kilometre pace (roadmap L4): the odometer at a moment, for the dashboard's panel, with the same answer
-- as sources.odometer_at in the app. A car TeslaMate tracks gets TeslaMate's last position at or before
-- the moment, else (and for any other car) the latest reading entered by hand or on an expense at or
-- before it; NULL when nothing is known, never 0. Built in two forms by build_odometer_at(), as
-- build_ownership() is: with TeslaMate's positions, or without them (there is no TeslaMate, or the app
-- is holding its figures back), when only what was entered by hand answers. Same arguments and result
-- either way. Both are SECURITY DEFINER, so the dashboard's reader needs no access to TeslaMate's tables
-- and the app's least-privilege role can switch forms; their only inputs are a car, a moment and a boolean.
CREATE OR REPLACE FUNCTION garagebooks.build_odometer_at(use_teslamate boolean DEFAULT true) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    tm      boolean := COALESCE(use_teslamate, false) AND to_regclass('public.positions') IS NOT NULL;
    teslamate text;
BEGIN
  LOOP
    teslamate := 'NULL::double precision';
    IF tm THEN
        teslamate := '(SELECT round(p.odometer::numeric, 1)::double precision FROM public.positions p
                       WHERE p.car_id = (SELECT c.teslamate_car_id FROM garagebooks.car c WHERE c.id = p_car)
                         AND p.odometer IS NOT NULL AND p.date <= (p_at AT TIME ZONE ''UTC'')
                       ORDER BY p.date DESC LIMIT 1)';
    END IF;
    BEGIN
        EXECUTE format($def$
CREATE OR REPLACE FUNCTION garagebooks.odometer_at(p_car integer, p_at timestamptz) RETURNS double precision
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $body$
    SELECT COALESCE(
        %s,
        (SELECT r.km::double precision FROM (
            SELECT o.km, o.read_at AS taken FROM garagebooks.odometer_reading o WHERE o.car_id = p_car AND o.read_at <= p_at
            UNION ALL
            SELECT e.odometer_km, e.occurred_at FROM garagebooks.expense e
            WHERE e.car_id = p_car AND e.odometer_km IS NOT NULL AND e.occurred_at <= p_at
        ) r ORDER BY r.taken DESC, r.km DESC LIMIT 1))
$body$$def$, teslamate);
        RETURN tm;
    EXCEPTION WHEN OTHERS THEN
        -- TeslaMate's tables are not as expected: build the form without them, so a TeslaMate that
        -- changed never stops GarageBooks starting.
        IF NOT tm THEN
            RAISE;
        END IF;
        RAISE WARNING 'garagebooks.odometer_at is built without TeslaMate: %', SQLERRM;
        tm := false;
    END;
  END LOOP;
END
$fn$;
REVOKE ALL ON FUNCTION garagebooks.build_odometer_at(boolean) FROM PUBLIC;
SELECT garagebooks.build_odometer_at(true);

-- Cost after tax (roadmap L5): what an expense paid from pre-tax salary through a novated lease's package
-- costs once the GST is claimed back and the rest comes from pre-tax salary. All of it is read-only
-- arithmetic on what is entered; nothing here is tax advice, and no salary is ever stored.
--   setting.marginal_tax_rate  the owner's marginal rate as a percentage, Medicare levy included (34 for
--                              32 + 2); NULL = not entered, and no after-tax figure is shown anywhere
--   expense.packaged           true = paid from the package, false = paid personally, NULL = automatic:
--                              packaged when a lease of the car covers the date and the category is
--                              not a purchase (a budget pool no longer matters)
--   category.gst_free          "GST only partly applies" (the column kept its first name, when the option was
--                              "GST-free"): the GST is not taken to be one eleventh of the invoice, it is the
--                              expense's gst_amount, and with none known no GST is counted (registration: only its CTP
--                              part has GST). Added once, with its defaults; the owner's later edits are never overwritten
--   lease.charging_reimbursed  the provider reimburses home charging at the ATO's cents-per-km rate
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS marginal_tax_rate numeric(5, 2)
    CHECK (marginal_tax_rate IS NULL OR marginal_tax_rate BETWEEN 0 AND 100);
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS packaged boolean;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category' AND column_name = 'gst_free') THEN
        ALTER TABLE garagebooks.category ADD COLUMN gst_free boolean NOT NULL DEFAULT false;
        -- The defaults are not an edit by anyone: keep them out of the change history.
        ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
        UPDATE garagebooks.category SET gst_free = true WHERE name = 'Registration';
        ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    END IF;
END $$;
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS charging_reimbursed boolean NOT NULL DEFAULT false;

-- The ATO's rate for reimbursing an electric car's home charging, in cents per km, by FBT year (the year
-- it starts in, as fbt_year() numbers them). Data, not code: add or change a year on the Settings page.
-- A year with no row uses the latest earlier year's rate; a year before the first has none.
CREATE TABLE IF NOT EXISTS garagebooks.ev_charging_rate (
    fbt_year      integer PRIMARY KEY,
    cents_per_km  numeric(6, 2) NOT NULL CHECK (cents_per_km >= 0)
);
INSERT INTO garagebooks.ev_charging_rate (fbt_year, cents_per_km) VALUES
    (2022, 4.20), (2023, 4.20), (2024, 4.20), (2025, 4.20), (2026, 5.47)
ON CONFLICT (fbt_year) DO NOTHING;

-- Every expense with whether it is packaged and what it costs after tax, in the time zone `tz` (the date
-- an expense is on decides the lease that covers it, as for the FBT year). The one definition the app
-- and the dashboard share; tests/test_after_tax.py holds it to lease.effective_cost(). With no rate
-- entered effective_cost is NULL for a packaged expense: never the invoice standing in for it.
--   ex_gst    = amount, or amount x 10 / 11 unless the category's GST only partly applies (category.gst_free)
--   post      = the lease's post-tax payment / (pre-tax + post-tax payment), 0 with no lease or no payments
--   effective = ex_gst x ((1 - post) x (1 - rate) + post), rounded half away from zero to the cent
-- Written as one division so nothing is rounded before the end. It reads no TeslaMate table.
CREATE OR REPLACE FUNCTION garagebooks.expense_after_tax(tz text)
RETURNS TABLE (expense_id bigint, car_id smallint, occurred_at timestamptz, amount numeric,
               packaged boolean, effective_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT e.id, e.car_id, e.occurred_at, e.amount, p.packaged,
           CASE WHEN NOT p.packaged THEN e.amount
                WHEN r.rate IS NULL THEN NULL
                ELSE round(e.amount * CASE WHEN k.gst_free THEN 1 ELSE 10 END
                               * (q.pre * (100 - r.rate) + 100 * q.post)
                               / ((CASE WHEN k.gst_free THEN 1 ELSE 11 END) * 100 * (q.pre + q.post)), 2) END
    FROM garagebooks.expense e
    JOIN garagebooks.category k ON k.id = e.category_id
    LEFT JOIN LATERAL (SELECT l.pretax_payment, l.posttax_payment FROM garagebooks.lease l
                       WHERE l.car_id = e.car_id
                         AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
                       ORDER BY l.start_date LIMIT 1) l ON true
    CROSS JOIN LATERAL (SELECT COALESCE(e.packaged, l.pretax_payment IS NOT NULL AND k.budget_pool IS NOT NULL
                                                    AND k.kind <> 'purchase') AS packaged) p
    CROSS JOIN LATERAL (SELECT CASE WHEN COALESCE(l.pretax_payment, 0) + COALESCE(l.posttax_payment, 0) > 0
                                    THEN l.pretax_payment ELSE 1 END AS pre,
                                   CASE WHEN COALESCE(l.pretax_payment, 0) + COALESCE(l.posttax_payment, 0) > 0
                                    THEN l.posttax_payment ELSE 0 END AS post) q
    CROSS JOIN (SELECT (SELECT marginal_tax_rate FROM garagebooks.setting WHERE id = 1) AS rate) r
$fn$;

-- Scheduled jobs (roadmap item 7): one row per job the app knows, written by the scheduler (jobs.py).
-- last_started_at is also the claim: a job that is due is taken with one UPDATE of this row, so two
-- web workers, or the app and a worker container, never both run it.
--   last_finished_at  NULL while it runs (or when the process stopped part-way)
--   last_ok           how the last run went; last_message is a few words for the Settings page
CREATE TABLE IF NOT EXISTS garagebooks.job (
    name             text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_]{0,39}$'),
    last_started_at  timestamptz,
    last_finished_at timestamptz,
    last_ok          boolean,
    last_message     text CHECK (last_message IS NULL OR length(last_message) <= 500)
);

-- Notifications (roadmap item 8): the Settings page's address for push notices, and what has been sent.
--   notify_url     where a notice is POSTed (an ntfy topic, an Apprise API, a Home Assistant webhook): a
--                  secret for most of them, so it is never shown back, logged or put in an error. NULL = off.
--   notify_format  'ntfy' (the message as text, the title in a header) or 'json' (for Apprise and
--                  Home Assistant). NULL = ntfy.
--   notification   one row per notice sent, so each thing is told once. The key names the event and
--                  what it was about (for a reminder, the date and odometer it was due on), so a
--                  reminder that is edited is a new event. Rows are pruned after a year.
--   onedrive_account.signin_lost_at / signin_checked_at: set when a refresh finds the saved sign-in no
--                  longer works, and when it was last tried, so the job needn't ask Microsoft every run.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS notify_url text
    CHECK (notify_url IS NULL OR (notify_url ~* '^https?://[^[:space:]]+$' AND length(notify_url) <= 500));
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS notify_format text
    CHECK (notify_format IS NULL OR notify_format IN ('ntfy', 'json'));
--   claims_code_channel    where the claims provider sends its sign-in code: 'sms' or 'email'; NULL = sms
--   claims_code_mail_from  with 'email': part of the sender's name or address, to find the code email in the mailbox
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS claims_code_channel text
    CHECK (claims_code_channel IS NULL OR claims_code_channel IN ('sms', 'email'));
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS claims_code_mail_from text
    CHECK (claims_code_mail_from IS NULL OR length(claims_code_mail_from) <= 200);
CREATE TABLE IF NOT EXISTS garagebooks.notification (
    key     text PRIMARY KEY CHECK (length(key) <= 200),
    sent_at timestamptz NOT NULL DEFAULT now(),
    title   text NOT NULL CHECK (length(title) <= 300)
);
--   notify_teslamate  whether to tell the owner when TeslaMate is newer than this release was tested with.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS notify_teslamate boolean NOT NULL DEFAULT false;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS signin_lost_at timestamptz;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS signin_checked_at timestamptz;

-- Invoices by email: an Outlook.com mailbox folder per car, read with the OneDrive app registration.
--   onedrive_account.mail_refresh_token  the mailbox's own sign-in (Mail.Read), encrypted like refresh_token;
--                  a separate sign-in from the drive's, so it can be another account, and NULL = not connected
--   mail_account / mail_signin_lost_at / mail_signin_checked_at: as account and signin_*_at, for the mailbox
--   car_mail_folder  the folder each car's emailed invoices arrive in (where they come from, not where they
--                  are kept: that stays car_folder). waiting / newest_at are what the mail job last found
--                  not yet imported, so a notice can say so once per new email.
--   mail_import    which emails (and which PDF in each) became which expense, by the email's link; an
--                  expense that is deleted takes its row with it, and the email is offered again.
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_refresh_token text;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_account text;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_signin_lost_at timestamptz;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_signin_checked_at timestamptz;
CREATE TABLE IF NOT EXISTS garagebooks.car_mail_folder (
    car_id      smallint PRIMARY KEY REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    folder_id   text NOT NULL CHECK (folder_id <> ''),
    folder_path text NOT NULL,
    waiting     integer CHECK (waiting IS NULL OR waiting >= 0),
    newest_at   timestamptz,
    checked_at  timestamptz
);
CREATE TABLE IF NOT EXISTS garagebooks.mail_import (
    ref         text PRIMARY KEY CHECK (ref ~* '^https://[^[:space:]]+$' AND length(ref) <= 4000),
    car_id      smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    expense_id  bigint NOT NULL REFERENCES garagebooks.expense (id) ON DELETE CASCADE,
    imported_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mail_import_expense_idx ON garagebooks.mail_import (expense_id);

-- The Microsoft account: the app registration OneDrive and the mailbox share.
--   onedrive_account.callback  no longer read or written (every sign-in uses /microsoft/callback); kept so
--                  an older image can still run against this database.
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS callback text
    CHECK (callback IS NULL OR callback = 'microsoft');

-- Import rows and periods. Added to databases made before them; safe to run again.
--   expense.period_start / period_end  the days an insurance policy or a registration covers (read from the
--                                      document when imported). Either may be empty; if both are there the end
--                                      is not before the start.
--   category.has_period                the category's expenses have such a period (insurance and registration
--                                      by default; the owner's later edits are never overwritten)
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS period_start date;
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS period_end date;
ALTER TABLE garagebooks.expense DROP CONSTRAINT IF EXISTS expense_period_order;
ALTER TABLE garagebooks.expense ADD CONSTRAINT expense_period_order
    CHECK (period_start IS NULL OR period_end IS NULL OR period_end >= period_start);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category' AND column_name = 'has_period') THEN
        ALTER TABLE garagebooks.category ADD COLUMN has_period boolean NOT NULL DEFAULT false;
        ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
        UPDATE garagebooks.category SET has_period = true WHERE name IN ('Insurance', 'Registration');
        ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    END IF;
END $$;

-- Services: the Service category, and the items a service covered (fuel filter, brake fluid...), chosen per
-- expense. The list is the owner's to edit on the Categories page, so it is seeded once, when the table is
-- made: running this file again never brings back an item that was removed. An item's name is unique ignoring
-- case. Removing an item unlinks it from the expenses that had it; renaming keeps the links.
--   service_item          the list
--   expense_service_item  which items an expense had
--   expense_service       one row per expense and item, with what Grafana needs to chart or tabulate them
DO $$
BEGIN
    IF to_regclass('garagebooks.service_item') IS NULL THEN
        CREATE TABLE garagebooks.service_item (
            id         smallserial PRIMARY KEY,
            name       text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 60),
            sort_order integer NOT NULL DEFAULT 100
        );
        INSERT INTO garagebooks.service_item (name, sort_order) VALUES
            ('Fuel filter', 10), ('Oil filter', 20), ('Engine oil', 30), ('Tyre rotation', 40),
            ('Windscreen washer fluid', 50), ('Windscreen wipers', 60), ('Brakes', 70), ('Brake fluid', 80),
            ('Timing belt', 90), ('Air filter', 91), ('Coolant', 92), ('Cabin air filter', 93), ('Wheel alignment', 94);
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS service_item_name_key ON garagebooks.service_item (lower(name));
CREATE TABLE IF NOT EXISTS garagebooks.expense_service_item (
    expense_id bigint   NOT NULL REFERENCES garagebooks.expense (id) ON DELETE CASCADE,
    item_id    smallint NOT NULL REFERENCES garagebooks.service_item (id) ON DELETE CASCADE,
    PRIMARY KEY (expense_id, item_id)
);
CREATE INDEX IF NOT EXISTS expense_service_item_item_idx ON garagebooks.expense_service_item (item_id);
-- The Service category is added once, in the maintenance budget pool, and not as anyone's edit: kept out of the
-- change history. An existing category of that name is left as it is.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM garagebooks.category WHERE name = 'Service') THEN
        ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
        INSERT INTO garagebooks.category (name, kind, sort_order, budget_pool, upload_folder)
        VALUES ('Service', 'running', 85, 'maintenance', 'Maintenance');
        ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    END IF;
END $$;
CREATE OR REPLACE VIEW garagebooks.expense_service AS
    SELECT e.id AS expense_id, e.car_id, e.occurred_at, e.amount, e.vendor, e.odometer_km, i.id AS item_id, i.name AS item
    FROM garagebooks.expense_service_item l
    JOIN garagebooks.expense e ON e.id = l.expense_id
    JOIN garagebooks.service_item i ON i.id = l.item_id;

-- Registration's GST, and the payment references on a registration notice.
--   expense.gst_amount        the GST in the amount, as the document states it. When there is one it replaces the
--                             category's GST rule (category.gst_free, or one eleventh of the amount) in
--                             expense_after_tax(): GST on a registration is only on its CTP insurance part, so
--                             neither rule fits. Between 0 and the amount (the same sign as the amount).
--   expense.card_payment_ref, bpay_biller_code, bpay_ref
--                             how the notice says to pay it. Never listed or charted; the edit form keeps them in a
--                             closed "Payment references" section, and the change history doesn't show them.
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS gst_amount numeric(12, 2);
ALTER TABLE garagebooks.expense DROP CONSTRAINT IF EXISTS expense_gst_amount_range;
ALTER TABLE garagebooks.expense ADD CONSTRAINT expense_gst_amount_range
    CHECK (gst_amount IS NULL OR (amount >= 0 AND gst_amount BETWEEN 0 AND amount)
                              OR (amount < 0 AND gst_amount BETWEEN amount AND 0));
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS card_payment_ref text
    CHECK (card_payment_ref IS NULL OR length(card_payment_ref) <= 60);
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS bpay_biller_code text
    CHECK (bpay_biller_code IS NULL OR length(bpay_biller_code) <= 60);
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS bpay_ref text
    CHECK (bpay_ref IS NULL OR length(bpay_ref) <= 60);

-- The after-tax function again, with the stored GST: ex_gst = amount - gst_amount when there is one.
CREATE OR REPLACE FUNCTION garagebooks.expense_after_tax(tz text)
RETURNS TABLE (expense_id bigint, car_id smallint, occurred_at timestamptz, amount numeric,
               packaged boolean, effective_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT e.id, e.car_id, e.occurred_at, e.amount, p.packaged,
           CASE WHEN NOT p.packaged THEN e.amount
                WHEN r.rate IS NULL THEN NULL
                WHEN e.gst_amount IS NOT NULL
                    THEN round((e.amount - e.gst_amount) * (q.pre * (100 - r.rate) + 100 * q.post)
                               / (100 * (q.pre + q.post)), 2)
                ELSE round(e.amount * CASE WHEN k.gst_free THEN 1 ELSE 10 END
                               * (q.pre * (100 - r.rate) + 100 * q.post)
                               / ((CASE WHEN k.gst_free THEN 1 ELSE 11 END) * 100 * (q.pre + q.post)), 2) END
    FROM garagebooks.expense e
    JOIN garagebooks.category k ON k.id = e.category_id
    LEFT JOIN LATERAL (SELECT l.pretax_payment, l.posttax_payment FROM garagebooks.lease l
                       WHERE l.car_id = e.car_id
                         AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
                       ORDER BY l.start_date LIMIT 1) l ON true
    CROSS JOIN LATERAL (SELECT COALESCE(e.packaged, l.pretax_payment IS NOT NULL AND k.budget_pool IS NOT NULL
                                                    AND k.kind <> 'purchase') AS packaged) p
    CROSS JOIN LATERAL (SELECT CASE WHEN COALESCE(l.pretax_payment, 0) + COALESCE(l.posttax_payment, 0) > 0
                                    THEN l.pretax_payment ELSE 1 END AS pre,
                                   CASE WHEN COALESCE(l.pretax_payment, 0) + COALESCE(l.posttax_payment, 0) > 0
                                    THEN l.posttax_payment ELSE 0 END AS post) q
    CROSS JOIN (SELECT (SELECT marginal_tax_rate FROM garagebooks.setting WHERE id = 1) AS rate) r
$fn$;

-- Car details read from the purchase invoice (all optional): the VIN (17 characters, without I, O and Q), the
-- year it was built, its model year and its body type. Filled in from the import, only where blank; the Cars
-- page edits them. None of them is a TeslaMate-sourced field, so a sync never touches them.
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS vin text
    CHECK (vin IS NULL OR vin ~ '^[A-HJ-NPR-Z0-9]{17}$');
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS build_year smallint
    CHECK (build_year IS NULL OR build_year BETWEEN 1900 AND 2100);
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS model_year smallint
    CHECK (model_year IS NULL OR model_year BETWEEN 1900 AND 2100);
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS body_type text
    CHECK (body_type IS NULL OR (btrim(body_type) <> '' AND length(body_type) <= 40));

-- Documents attached to an expense: the other PDFs merged into it on the import page (an invoice plus its service
-- report, say). The expense's own invoice stays in expense.invoice_url / invoice_path; each document is a link
-- (OneDrive) or a path in the invoice folder on the server, one or the other, as an invoice is, and counts as known
-- so it is never offered for import again. Deleted with its expense; removing one only forgets it (the file stays).
CREATE TABLE IF NOT EXISTS garagebooks.expense_document (
    id           bigserial PRIMARY KEY,
    expense_id   bigint NOT NULL REFERENCES garagebooks.expense (id) ON DELETE CASCADE,
    name         text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 300),
    invoice_url  text CHECK (invoice_url IS NULL OR invoice_url ~* '^https://[^[:space:]]+$'),
    invoice_path text CHECK (invoice_path IS NULL OR (invoice_path LIKE '/_%' AND length(invoice_path) <= 1024)),
    created_at   timestamptz NOT NULL DEFAULT now(),
    CHECK ((invoice_url IS NULL) <> (invoice_path IS NULL))
);
CREATE INDEX IF NOT EXISTS expense_document_expense_idx ON garagebooks.expense_document (expense_id);
CREATE UNIQUE INDEX IF NOT EXISTS expense_document_url_key ON garagebooks.expense_document (invoice_url) WHERE invoice_url IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS expense_document_path_key ON garagebooks.expense_document (invoice_path) WHERE invoice_path IS NOT NULL;

-- Service items in reminders, and the end of the service-type categories.
--   reminder.service_item_id  a reminder can be for a service item ("Cabin air filter every 2 years"): an expense
--                             with that item ticked resolves it, as one in the reminder's category does. Removing an
--                             item leaves its reminders as they were, without the item.
ALTER TABLE garagebooks.reminder ADD COLUMN IF NOT EXISTS service_item_id smallint
    REFERENCES garagebooks.service_item (id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS reminder_item_idx ON garagebooks.reminder (service_item_id) WHERE service_item_id IS NOT NULL;
-- reminder_due again, with the item as its last column (the lease-derived rows have none).
CREATE OR REPLACE VIEW garagebooks.reminder_due AS
SELECT 'reminder'::text AS kind, r.id AS reminder_id, r.car_id, r.title, r.category_id, r.due_date,
       r.due_km, r.lead_days, r.lead_km, false AS informational, r.service_item_id, NULL::date AS next_lease_start
FROM garagebooks.reminder r
WHERE r.resolved_at IS NULL
UNION ALL
SELECT 'registration', NULL::integer, cl.car_id, 'Registration expires', NULL::smallint, cl.rego_expiry,
       NULL::numeric(9, 1), 30, 0::numeric(9, 1), cl.rego_renewed_by_provider, NULL::smallint, NULL::date
FROM garagebooks.lease cl
WHERE cl.rego_expiry IS NOT NULL
  AND cl.id = (SELECT l.id FROM garagebooks.lease l WHERE l.car_id = cl.car_id AND l.end_date >= CURRENT_DATE
               ORDER BY l.start_date LIMIT 1)
UNION ALL
SELECT 'lease_end', NULL::integer, cl.car_id, 'Lease ends', NULL::smallint, cl.end_date,
       NULL::numeric(9, 1), 90, 0::numeric(9, 1), false, NULL::smallint, NULL::date
FROM garagebooks.lease cl
WHERE cl.id = (SELECT l.id FROM garagebooks.lease l WHERE l.car_id = cl.car_id AND l.end_date >= CURRENT_DATE
               ORDER BY l.start_date LIMIT 1);

-- Releases before this had the categories Cabin air filter, Air filter, Wheel alignment and Tyre rotation. They are
-- items of the Service category now (Tyres stays a category of its own: tyres are bought, not serviced). Once, on
-- the first start that finds them (a comment on service_item says it has been done, so a category of that name
-- the owner adds later is theirs to keep), for each one that exists:
--   - its item is added to the list if missing (matched ignoring case);
--   - every expense in it moves to Service with that item ticked (the change history records the move);
--   - its reminders move to Service and to that item, so they are resolved by an expense with the item ticked;
--   - what the importer learned about vendors moves over (hits add up);
--   - Service takes its invoice subfolder if Service has none; the budget pool is left as it is (Service is in the
--     maintenance pool, and the owner's choice for it is never overwritten);
--   - the category is deleted, but only when nothing in any table refers to it any more (not logged in the history).
DO $$
DECLARE
    old record;
    svc smallint;
    item smallint;
    ref record;
    in_use boolean;
BEGIN
    IF obj_description('garagebooks.service_item'::regclass, 'pg_class') IS NOT DISTINCT FROM 'service categories moved' THEN
        RETURN;
    END IF;
    SELECT id INTO svc FROM garagebooks.category WHERE name = 'Service';
    IF svc IS NULL THEN
        RETURN;
    END IF;
    -- Housekeeping of the standard categories is not anyone's edit: kept out of the change history (the moves of
    -- the owner's expenses, which are changes to their data, are logged as usual).
    ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
    FOR old IN SELECT id, name, upload_folder FROM garagebooks.category
               WHERE name IN ('Cabin air filter', 'Air filter', 'Wheel alignment', 'Tyre rotation') ORDER BY sort_order, id
    LOOP
        INSERT INTO garagebooks.service_item (name, sort_order) VALUES (old.name, 94) ON CONFLICT DO NOTHING;
        SELECT id INTO item FROM garagebooks.service_item WHERE lower(name) = lower(old.name);
        INSERT INTO garagebooks.expense_service_item (expense_id, item_id)
            SELECT id, item FROM garagebooks.expense WHERE category_id = old.id ON CONFLICT DO NOTHING;
        UPDATE garagebooks.expense SET category_id = svc WHERE category_id = old.id;
        UPDATE garagebooks.reminder SET category_id = svc, service_item_id = item WHERE category_id = old.id;
        INSERT INTO garagebooks.learned_vendor (vendor, category_id, hits)
            SELECT vendor, svc, hits FROM garagebooks.learned_vendor WHERE category_id = old.id
        ON CONFLICT (vendor, category_id) DO UPDATE SET hits = garagebooks.learned_vendor.hits + EXCLUDED.hits;
        DELETE FROM garagebooks.learned_vendor WHERE category_id = old.id;
        UPDATE garagebooks.category SET upload_folder = old.upload_folder
            WHERE id = svc AND upload_folder IS NULL AND old.upload_folder IS NOT NULL;
        in_use := false;
        FOR ref IN SELECT k.conrelid::regclass AS tbl, a.attname AS col
                   FROM pg_constraint k JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
                   WHERE k.contype = 'f' AND k.confrelid = 'garagebooks.category'::regclass
        LOOP
            EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s WHERE %I = $1)', ref.tbl, ref.col) INTO in_use USING old.id;
            EXIT WHEN in_use;
        END LOOP;
        IF NOT in_use THEN
            DELETE FROM garagebooks.category WHERE id = old.id;
        END IF;
    END LOOP;
    ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    COMMENT ON TABLE garagebooks.service_item IS 'service categories moved';
END $$;

-- The tax rate by income year (1 July to 30 June), replacing the single marginal rate of earlier releases.
--   tax_bracket  the ATO's resident income tax brackets for each income year (the year it starts in: 2025 is
--                2025-26), as data. Seeded with the published years; the app's ato_rates job reads the ATO's page
--                and replaces a year's rows only when the page reads cleanly (checked_at: when it last did).
--                The tax on an income in a bracket is base_tax + rate% x (income - threshold).
--   tax_choice   each person's bracket and Medicare levy status for an income year, chosen on the Settings page.
--                A bracket stands for an income (its middle, or $10,000 into the top one): never a salary. A year
--                with no choice uses the latest earlier year's, by the income it stands for.
--                person: 'employee' (the one packaging the car) or 'associate' (their partner, for an associate lease)
--                medicare: not_exempt (2% levy), half_exempt (1%) or exempt (0)
CREATE TABLE IF NOT EXISTS garagebooks.tax_bracket (
    income_year  integer NOT NULL CHECK (income_year BETWEEN 1990 AND 2200),
    lower_income integer NOT NULL CHECK (lower_income >= 0),
    threshold    numeric(12, 2) NOT NULL CHECK (threshold >= 0),
    base_tax     numeric(12, 2) NOT NULL CHECK (base_tax >= 0),
    rate         numeric(5, 2) NOT NULL CHECK (rate BETWEEN 0 AND 100),
    checked_at   timestamptz,
    PRIMARY KEY (income_year, lower_income)
);
INSERT INTO garagebooks.tax_bracket (income_year, lower_income, threshold, base_tax, rate)
SELECT y, b.lower_income, b.threshold, b.base_tax, b.rate
FROM generate_series(2020, 2023) y,
     (VALUES (0, 0, 0, 0), (18201, 18200, 0, 19), (45001, 45000, 5092, 32.5), (120001, 120000, 29467, 37),
             (180001, 180000, 51667, 45)) b (lower_income, threshold, base_tax, rate)
UNION ALL
SELECT y, b.lower_income, b.threshold, b.base_tax, b.rate
FROM generate_series(2024, 2025) y,
     (VALUES (0, 0, 0, 0), (18201, 18200, 0, 16), (45001, 45000, 4288, 30), (135001, 135000, 31288, 37),
             (190001, 190000, 51638, 45)) b (lower_income, threshold, base_tax, rate)
UNION ALL
SELECT 2026, b.lower_income, b.threshold, b.base_tax, b.rate
FROM (VALUES (0, 0, 0, 0), (18201, 18200, 0, 15), (45001, 45000, 4020, 30), (135001, 135000, 31020, 37),
             (190001, 190000, 51370, 45)) b (lower_income, threshold, base_tax, rate)
ON CONFLICT (income_year, lower_income) DO NOTHING;
CREATE TABLE IF NOT EXISTS garagebooks.tax_choice (
    person        text NOT NULL CHECK (person IN ('employee', 'associate')),
    income_year   integer NOT NULL CHECK (income_year BETWEEN 1990 AND 2200),
    bracket_lower integer NOT NULL CHECK (bracket_lower >= 0),
    medicare      text NOT NULL DEFAULT 'not_exempt' CHECK (medicare IN ('not_exempt', 'half_exempt', 'exempt')),
    PRIMARY KEY (person, income_year)
);
-- The home charging rates gain where they came from and when the ato_rates job last confirmed them (NULL: the
-- rate shipped with GarageBooks, not yet checked).
ALTER TABLE garagebooks.ev_charging_rate ADD COLUMN IF NOT EXISTS source_url text
    CHECK (source_url IS NULL OR source_url ~ '^https://www\.ato\.gov\.au/');
ALTER TABLE garagebooks.ev_charging_rate ADD COLUMN IF NOT EXISTS checked_at timestamptz;

-- The income year a date falls in, as the year it starts in (2025 is 2025-26), like fbt_year().
CREATE OR REPLACE FUNCTION garagebooks.income_year(d date) RETURNS integer
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
AS $$ SELECT CASE WHEN EXTRACT(month FROM d) >= 7 THEN EXTRACT(year FROM d)::integer
                  ELSE EXTRACT(year FROM d)::integer - 1 END $$;

-- The ATO year whose brackets an income year uses: its own, else the newest earlier one (a year not published
-- yet), else the oldest (a year before the first).
CREATE OR REPLACE FUNCTION garagebooks.tax_table_year(y integer) RETURNS integer
LANGUAGE sql STABLE
AS $$ SELECT COALESCE((SELECT max(income_year) FROM garagebooks.tax_bracket WHERE income_year <= y),
                      (SELECT min(income_year) FROM garagebooks.tax_bracket)) $$;

-- A person's tax position in an income year: the choice it comes from (that year's, or the latest earlier one),
-- the income its bracket stands for, and the bracket that income falls in this year. No row when nothing is
-- chosen at or before the year, or the chosen bracket is no longer one of its year's.
--   marginal_rate = the bracket's rate + the Medicare levy (2, 1 or 0), as a percentage.
-- tests/test_tax_years.py holds it to tax.py's labels and the Settings page.
CREATE OR REPLACE FUNCTION garagebooks.tax_position(who text, y integer)
RETURNS TABLE (chosen_year integer, table_year integer, income numeric, lower_income integer, threshold numeric,
               base_tax numeric, rate numeric, medicare text, levy numeric, marginal_rate numeric)
LANGUAGE sql STABLE
AS $fn$
    WITH c AS (SELECT * FROM garagebooks.tax_choice WHERE person = who AND income_year <= y
               ORDER BY income_year DESC LIMIT 1),
    b AS (SELECT t.*, lead(t.lower_income) OVER (PARTITION BY t.income_year ORDER BY t.lower_income) AS next_lower
          FROM garagebooks.tax_bracket t),
    i AS (SELECT c.income_year, c.medicare,
                 CASE WHEN b.next_lower IS NULL THEN b.lower_income + 10000
                      ELSE (b.lower_income + b.next_lower - 1) / 2.0 END AS income
          FROM c JOIN b ON b.income_year = garagebooks.tax_table_year(c.income_year) AND b.lower_income = c.bracket_lower)
    SELECT i.income_year, t.income_year, i.income, t.lower_income, t.threshold, t.base_tax, t.rate, i.medicare, m.levy,
           t.rate + m.levy
    FROM i
    CROSS JOIN LATERAL (SELECT CASE i.medicare WHEN 'not_exempt' THEN 2 WHEN 'half_exempt' THEN 1 ELSE 0 END::numeric AS levy) m
    JOIN LATERAL (SELECT * FROM b WHERE b.income_year = garagebooks.tax_table_year(y) AND b.lower_income <= i.income
                  ORDER BY b.lower_income DESC LIMIT 1) t ON true
$fn$;

-- The marginal rate (Medicare levy included, as a percentage) of a person on a date, by its income year; NULL
-- when none is chosen for that year or any earlier one.
CREATE OR REPLACE FUNCTION garagebooks.marginal_rate(who text, d date) RETURNS numeric
LANGUAGE sql STABLE
AS $$ SELECT marginal_rate FROM garagebooks.tax_position(who, garagebooks.income_year(d)) $$;

-- The single rate of earlier releases, once: if one was entered, every income year from the first with brackets
-- to the current one gets the bracket whose rate + 2% (not exempt) is nearest it (the lower on a tie), so the
-- after-tax figures stay the same where a bracket matches. The old column is then cleared, and no longer read.
DO $$
DECLARE
    old numeric;
BEGIN
    SELECT marginal_tax_rate INTO old FROM garagebooks.setting WHERE id = 1;
    IF old IS NULL OR EXISTS (SELECT 1 FROM garagebooks.tax_choice WHERE person = 'employee') THEN
        RETURN;
    END IF;
    INSERT INTO garagebooks.tax_choice (person, income_year, bracket_lower, medicare)
    SELECT 'employee', y, (SELECT b.lower_income FROM garagebooks.tax_bracket b
                           WHERE b.income_year = garagebooks.tax_table_year(y)
                           ORDER BY abs(b.rate + 2 - old), b.rate LIMIT 1), 'not_exempt'
    FROM generate_series((SELECT min(income_year) FROM garagebooks.tax_bracket),
                         garagebooks.income_year(CURRENT_DATE)) y;
    UPDATE garagebooks.setting SET marginal_tax_rate = NULL WHERE id = 1;
END $$;

-- The after-tax function again, with the rate by the expense's date: the employee's marginal rate for the
-- income year its date (in `tz`) falls in (marginal_rate()). Its columns are as before.
CREATE OR REPLACE FUNCTION garagebooks.expense_after_tax(tz text)
RETURNS TABLE (expense_id bigint, car_id smallint, occurred_at timestamptz, amount numeric,
               packaged boolean, effective_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT e.id, e.car_id, e.occurred_at, e.amount, p.packaged,
           CASE WHEN NOT p.packaged THEN e.amount
                WHEN r.rate IS NULL THEN NULL
                WHEN e.gst_amount IS NOT NULL
                    THEN round((e.amount - e.gst_amount) * (q.pre * (100 - r.rate) + 100 * q.post)
                               / (100 * (q.pre + q.post)), 2)
                ELSE round(e.amount * CASE WHEN k.gst_free THEN 1 ELSE 10 END
                               * (q.pre * (100 - r.rate) + 100 * q.post)
                               / ((CASE WHEN k.gst_free THEN 1 ELSE 11 END) * 100 * (q.pre + q.post)), 2) END
    FROM garagebooks.expense e
    JOIN garagebooks.category k ON k.id = e.category_id
    LEFT JOIN LATERAL (SELECT l.pretax_payment, l.posttax_payment FROM garagebooks.lease l
                       WHERE l.car_id = e.car_id
                         AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
                       ORDER BY l.start_date LIMIT 1) l ON true
    CROSS JOIN LATERAL (SELECT COALESCE(e.packaged, l.pretax_payment IS NOT NULL AND k.budget_pool IS NOT NULL
                                                    AND k.kind <> 'purchase') AS packaged) p
    CROSS JOIN LATERAL (SELECT CASE WHEN COALESCE(l.pretax_payment, 0) + COALESCE(l.posttax_payment, 0) > 0
                                    THEN l.pretax_payment ELSE 1 END AS pre,
                                   CASE WHEN COALESCE(l.pretax_payment, 0) + COALESCE(l.posttax_payment, 0) > 0
                                    THEN l.posttax_payment ELSE 0 END AS post) q
    CROSS JOIN LATERAL (SELECT garagebooks.marginal_rate('employee', (e.occurred_at AT TIME ZONE tz)::date) AS rate) r
$fn$;

-- An associate lease after tax, for the household (roadmap L7, docs/lease-calculations.md "The what-if model").
--   lease.depreciation_value  the car's value for depreciation at the lease's start (the associate owns it); NULL
--                             uses the lease's car cost. Never more than the car limit counts.
--   car_limit                 the ATO's car limit by income year (the year it starts in), as data: the most of a
--                             car's cost that can be depreciated. A lease uses the limit of the income year it starts
--                             in, or the latest earlier year's.
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS depreciation_value numeric(12, 2)
    CHECK (depreciation_value IS NULL OR depreciation_value >= 0);
CREATE TABLE IF NOT EXISTS garagebooks.car_limit (
    income_year integer PRIMARY KEY CHECK (income_year BETWEEN 1990 AND 2200),
    amount      numeric(12, 2) NOT NULL CHECK (amount > 0)
);
INSERT INTO garagebooks.car_limit (income_year, amount) VALUES
    (2020, 59136), (2021, 60733), (2022, 64741), (2023, 68108), (2024, 69674), (2025, 69674)
ON CONFLICT (income_year) DO NOTHING;

-- The income tax on a taxable income by an income year's brackets (base + rate% x (income - threshold)); 0 for
-- an income of 0 or less. Unrounded: callers round once, at the end.
CREATE OR REPLACE FUNCTION garagebooks.income_tax(table_year integer, income numeric) RETURNS numeric
LANGUAGE sql STABLE
AS $$ SELECT COALESCE((SELECT b.base_tax + b.rate / 100 * (income - b.threshold) FROM garagebooks.tax_bracket b
                       WHERE b.income_year = table_year AND b.lower_income <= income AND income > 0
                       ORDER BY b.lower_income DESC LIMIT 1), 0) $$;

-- Yearly savings: what a lease costs once, and the depreciation the owner's tax return shows.
--   setup_fee, setup_fee_lease   a one-off fee for setting an associate lease up: your own cost and your own tax
--                         deduction (not the associate's, and not paid through the salary packaging provider, so no
--                         expense). One invoice can cover several leases (one per car): the fee is split between the
--                         leases it is linked to, and counts in the income year of its date (the nearest year the lease
--                         is held in, for a lease the invoice precedes or follows).
--   lease_depreciation    depreciation per income year as the owner's tax return (MyTax) has it, replacing the
--                         calculated figure for that year; the years after it start from the value less this.
CREATE TABLE IF NOT EXISTS garagebooks.setup_fee (
    id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fee_date     date NOT NULL,
    amount       numeric(12, 2) NOT NULL CHECK (amount > 0),
    note         text CHECK (note IS NULL OR length(note) <= 200),
    invoice_url  text CHECK (invoice_url IS NULL OR invoice_url ~* '^https://[^[:space:]]+$'),
    invoice_path text CHECK (invoice_path IS NULL OR (invoice_path LIKE '/_%' AND length(invoice_path) <= 1024)),
    CHECK (invoice_url IS NULL OR invoice_path IS NULL)
);
CREATE TABLE IF NOT EXISTS garagebooks.setup_fee_lease (
    setup_fee_id integer NOT NULL REFERENCES garagebooks.setup_fee (id) ON DELETE CASCADE,
    lease_id     integer NOT NULL REFERENCES garagebooks.lease (id) ON DELETE CASCADE,
    PRIMARY KEY (setup_fee_id, lease_id)
);
-- A setup fee once kept on the lease itself moves to its own record, linked to that lease.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'garagebooks' AND table_name = 'lease'
                 AND column_name = 'setup_fee') THEN
        WITH moved AS (
            INSERT INTO garagebooks.setup_fee (fee_date, amount, note)
            SELECT COALESCE(setup_fee_date, start_date), setup_fee, 'lease #' || id FROM garagebooks.lease
            WHERE setup_fee > 0 RETURNING id, note)
        INSERT INTO garagebooks.setup_fee_lease (setup_fee_id, lease_id)
        SELECT m.id, substr(m.note, 8)::integer FROM moved m;
        UPDATE garagebooks.setup_fee SET note = NULL WHERE note ~ '^lease #[0-9]+$';
        ALTER TABLE garagebooks.lease DROP COLUMN setup_fee, DROP COLUMN setup_fee_date;
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS garagebooks.lease_depreciation (
    lease_id    integer NOT NULL REFERENCES garagebooks.lease (id) ON DELETE CASCADE,
    income_year integer NOT NULL CHECK (income_year BETWEEN 1990 AND 2200),
    amount      numeric(12, 2) NOT NULL CHECK (amount >= 0),
    note        text CHECK (note IS NULL OR length(note) <= 200),
    PRIMARY KEY (lease_id, income_year)
);

-- The salary the provider really took for a lease (POST /v1/deductions, kept by the claims sync): the car's lease
-- payment (pre- and post-tax), the GST on the post-tax contribution, and the package's admin fee (no car).
CREATE TABLE IF NOT EXISTS garagebooks.provider_deduction (
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    car_id smallint REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    day    date NOT NULL,
    code   text NOT NULL CHECK (code IN ('LEASE', 'CONTRIBGST', 'ADMIN FEE')),
    tax    text CHECK (tax IN ('pre', 'post')),
    amount numeric(12, 2) NOT NULL
);

-- Each lease's figures for each income year (1 July to 30 June) it is held in: the one definition the FBT year
-- report and the dashboard share. Money is rounded to the cent once per figure. A figure that needs something not
-- entered (a bracket, the car's value) is NULL, never 0.
--   pays              pay dates in the year, stepping from the lease's start by its frequency (as lease.pay_dates)
--   payments          (pre-tax + post-tax payment) x pays: the lease payments. For an associate lease the associate
--                     receives them.
--   pretax            the pre-tax part of them, plus the admin fee x pays: what comes from pre-tax salary
--   employee_saving   pretax x your marginal rate for the year
--   depreciation      associate lease only: diminishing value, 25% a year (200% / 8 years) of the value at the
--                     start of the year x days held / days in the year; the first year's value is the lower of the
--                     car limit and depreciation_value, else (a lease ticked first_lease) fbt_base_value, else what
--                     the car's previous associate lease ended with (never car_cost); each later year's is that less
--                     the depreciation before it (the tax return's figure when one is entered)
--   business_income   payments - depreciation (the associate's; a loss is negative)
--   associate_tax     the associate's income tax on (the income their bracket stands for + business_income), less on
--                     the income alone, by the year's brackets
--   associate_medicare  their levy (2%, 1% or 0) x business_income
--   small_business_offset  min(16% x their tax on the higher income x business_income / that income, $1,000); 0 for a loss
--   associate_cost    associate_tax + associate_medicare - small_business_offset: their extra tax
--   household_cost    associate lease: admin fees + contribution_gst + setup_fee - setup_fee_saving - employee_saving +
--                     associate_cost (the payments stay in the household); otherwise payments + admin fees +
--                     contribution_gst + setup_fee - setup_fee_saving - employee_saving. Negative is a saving.
--   depreciation_calculated / depreciation_source   the calculated figure, and whether `depreciation` is that
--                     ('calculated') or the tax return's (lease_depreciation, 'mytax')
--   contribution      the post-tax payment x pays: the provider's post-tax contribution, set by the car's value
--   contribution_gst  the GST on it (1/11), which the provider takes from pre-tax salary on top of the payments; it is
--                     in `pretax` (and so saves tax) and a cost of the household
--   setup_fee         this lease's share of the setup fees whose date is in this income year, else 0: your own cost
--   setup_fee_saving  the tax it saves you: setup_fee x your marginal rate (the associate's income is unchanged)
-- Not modelled: the low income tax offset, the Medicare levy's low-income phase-in, GST on the payments, HELP.
-- The result gained columns, which CREATE OR REPLACE cannot do; nothing stored depends on it.
-- With use_actual (the default) a pay the provider has really taken (provider_deduction) replaces the lease form's
-- figures, and the lease form stands for the pays before and after the provider's history (actual_pays: how many are
-- real). lease_income_year(false) is the lease form alone, for comparison.
ALTER TABLE garagebooks.lease ADD COLUMN IF NOT EXISTS first_lease boolean NOT NULL DEFAULT false;
DROP FUNCTION IF EXISTS garagebooks.lease_income_year();
DROP FUNCTION IF EXISTS garagebooks.lease_income_year(boolean);
CREATE OR REPLACE FUNCTION garagebooks.lease_income_year(use_actual boolean DEFAULT true)
RETURNS TABLE (lease_id integer, car_id smallint, associate boolean, income_year integer, days_held integer,
               days_in_year integer, pays integer, payments numeric, pretax numeric, admin_fees numeric,
               employee_rate numeric, employee_saving numeric, depreciation numeric, business_income numeric,
               associate_rate numeric, associate_tax numeric, associate_medicare numeric, small_business_offset numeric,
               associate_cost numeric, household_cost numeric, depreciation_calculated numeric,
               depreciation_source text, contribution numeric, contribution_gst numeric, setup_fee numeric,
               actual_pays integer, setup_fee_saving numeric)
LANGUAGE plpgsql STABLE
AS $fn$
#variable_conflict use_column
DECLARE
    l record;
    y integer;
    first_day date;
    last_day date;
    value numeric;
    emp record;
    asc_pos record;
    net numeric;
    higher numeric;
    tax_return numeric;
    seen record;
    real record;
    gap integer;
    projected integer;
    projected_fee numeric;
    carry numeric;
    prev_car smallint;
    car_max numeric;
BEGIN
    FOR l IN SELECT * FROM garagebooks.lease ORDER BY car_id, start_date, id LOOP
        IF l.car_id IS DISTINCT FROM prev_car THEN carry := NULL; prev_car := l.car_id; END IF;
        SELECT c.amount INTO car_max FROM garagebooks.car_limit c
        WHERE c.income_year <= garagebooks.income_year(l.start_date) ORDER BY c.income_year DESC LIMIT 1;
        -- the opening value: one entered, else the FBT base value of a first lease, else where the car's last
        -- associate lease left off; NULL (nothing is worked out) when none of those is known
        value := CASE WHEN l.depreciation_value IS NOT NULL THEN least(l.depreciation_value, car_max)
                      WHEN l.first_lease AND l.fbt_base_value IS NOT NULL THEN least(l.fbt_base_value, car_max)
                      ELSE carry END;
        -- the span the provider's history covers for this lease, widened by half a pay period
        SELECT min(d.day) AS first_day, max(d.day) AS last_day INTO seen FROM garagebooks.provider_deduction d
        WHERE use_actual AND d.car_id = l.car_id AND d.code = 'LEASE' AND d.day BETWEEN l.start_date AND l.end_date;
        gap := CASE l.pay_frequency WHEN 'weekly' THEN 3 WHEN 'fortnightly' THEN 7 ELSE 15 END;
        FOR y IN garagebooks.income_year(l.start_date) .. garagebooks.income_year(l.end_date) LOOP
            first_day := greatest(l.start_date, make_date(y, 7, 1));
            last_day := least(l.end_date, make_date(y + 1, 6, 30));
            lease_id := l.id; car_id := l.car_id; associate := l.associate_lease; income_year := y;
            days_held := last_day - first_day + 1;
            days_in_year := make_date(y + 1, 7, 1) - make_date(y, 7, 1);
            -- the provider's admin fee is one fee for the package: the leases active on a pay share it
            SELECT count(*), count(*) FILTER (WHERE seen.first_day IS NULL
                                              OR p.d NOT BETWEEN seen.first_day - gap AND seen.last_day + gap),
                   COALESCE(sum(l.admin_fee / GREATEST(1, (SELECT count(*) FROM garagebooks.lease o
                                                           WHERE o.admin_fee > 0 AND p.d BETWEEN o.start_date AND o.end_date
                                                             AND o.package_name IS NOT DISTINCT FROM l.package_name)))
                            FILTER (WHERE seen.first_day IS NULL
                                    OR p.d NOT BETWEEN seen.first_day - gap AND seen.last_day + gap), 0)
            INTO pays, projected, projected_fee FROM generate_series(0, 2000) n
            CROSS JOIN LATERAL (SELECT CASE l.pay_frequency WHEN 'weekly' THEN l.start_date + 7 * n
                                                            WHEN 'fortnightly' THEN l.start_date + 14 * n
                                                            ELSE (l.start_date + make_interval(months => n))::date END AS d) p
            WHERE p.d BETWEEN first_day AND last_day;
            -- the real pays; the package's admin fee is shared by the leases that pay one on that day
            SELECT COALESCE(sum(d.amount) FILTER (WHERE d.code = 'LEASE' AND d.tax = 'pre'), 0) AS pre,
                   COALESCE(sum(d.amount) FILTER (WHERE d.code = 'LEASE' AND d.tax = 'post'), 0) AS post,
                   COALESCE(sum(d.amount) FILTER (WHERE d.code = 'CONTRIBGST'), 0) AS gst,
                   COALESCE(round(sum(d.amount / (SELECT count(*) FROM garagebooks.lease o WHERE o.admin_fee > 0
                                                  AND d.day BETWEEN o.start_date AND o.end_date
                                                  AND o.package_name IS NOT DISTINCT FROM l.package_name))
                                  FILTER (WHERE d.code = 'ADMIN FEE' AND l.admin_fee > 0), 2), 0) AS fee,
                   count(DISTINCT d.day) FILTER (WHERE d.code = 'LEASE') AS days
            INTO real FROM garagebooks.provider_deduction d
            WHERE seen.first_day IS NOT NULL AND d.day BETWEEN first_day AND last_day
              AND (d.car_id = l.car_id OR (d.car_id IS NULL AND d.code = 'ADMIN FEE'));
            actual_pays := real.days;
            contribution := real.post + round(l.posttax_payment * projected, 2);
            payments := real.pre + real.post + round((l.pretax_payment + l.posttax_payment) * projected, 2);
            contribution_gst := real.gst + round(l.posttax_payment / 11 * projected, 2);
            admin_fees := real.fee + round(projected_fee, 2);
            pretax := real.pre + round(l.pretax_payment * projected, 2) + admin_fees + contribution_gst;
            SELECT COALESCE(round(sum(f.amount / (SELECT count(*) FROM garagebooks.setup_fee_lease o
                                                  WHERE o.setup_fee_id = f.id)), 2), 0) INTO setup_fee
            FROM garagebooks.setup_fee f JOIN garagebooks.setup_fee_lease k ON k.setup_fee_id = f.id AND k.lease_id = l.id
            WHERE least(greatest(garagebooks.income_year(f.fee_date), garagebooks.income_year(l.start_date)),
                        garagebooks.income_year(l.end_date)) = y;
            SELECT * INTO emp FROM garagebooks.tax_position('employee', y);
            employee_rate := emp.marginal_rate;
            employee_saving := round(pretax * employee_rate / 100, 2);
            setup_fee_saving := round(setup_fee * employee_rate / 100, 2);
            depreciation := NULL; depreciation_calculated := NULL; depreciation_source := NULL; business_income := NULL; associate_rate := NULL; associate_tax := NULL;
            associate_medicare := NULL; small_business_offset := NULL; associate_cost := NULL;
            IF l.associate_lease THEN
                SELECT d.amount INTO tax_return FROM garagebooks.lease_depreciation d
                WHERE d.lease_id = l.id AND d.income_year = y;
                IF value IS NOT NULL THEN
                    depreciation_calculated := round(value * 0.25 * days_held / days_in_year, 2);
                END IF;
                IF tax_return IS NOT NULL THEN
                    depreciation := tax_return; depreciation_source := 'mytax';
                ELSIF depreciation_calculated IS NOT NULL THEN
                    depreciation := depreciation_calculated; depreciation_source := 'calculated';
                END IF;
                IF value IS NOT NULL THEN
                    value := greatest(value - COALESCE(depreciation, 0), 0);
                END IF;
                carry := value;
                IF depreciation IS NOT NULL THEN
                    business_income := payments - depreciation;
                END IF;
                SELECT * INTO asc_pos FROM garagebooks.tax_position('associate', y);
                IF asc_pos.income IS NOT NULL AND business_income IS NOT NULL THEN
                    net := business_income;
                    higher := asc_pos.income + net;
                    associate_rate := asc_pos.marginal_rate;
                    associate_tax := round(garagebooks.income_tax(asc_pos.table_year, higher)
                                           - garagebooks.income_tax(asc_pos.table_year, asc_pos.income), 2);
                    associate_medicare := round(asc_pos.levy / 100 * net, 2);
                    small_business_offset := CASE WHEN net > 0 AND higher > 0
                        THEN round(least(1000, 0.16 * garagebooks.income_tax(asc_pos.table_year, higher) * net / higher), 2)
                        ELSE 0 END;
                    associate_cost := associate_tax + associate_medicare - small_business_offset;
                END IF;
                household_cost := admin_fees + contribution_gst + setup_fee - setup_fee_saving - employee_saving + associate_cost;
            ELSE
                household_cost := payments + admin_fees + contribution_gst + setup_fee - setup_fee_saving - employee_saving;
            END IF;
            RETURN NEXT;
        END LOOP;
    END LOOP;
END
$fn$;

-- The after-tax cost of ownership by income year (1 July to 30 June), per car: what the dashboard's "After-tax
-- cost of ownership" row draws, from the same definitions the app uses (expense_after_tax() for the running
-- costs, lease_income_year() for the leases). TeslaMate's charging is not here: the panels add it, as the
-- other after-tax panels do, so this reads no TeslaMate table. A sum that needs an unknown figure is NULL.
--   running_invoices / running_after_tax  running and energy costs entered (purchases left out)
--   lease_payments, admin_fees, employee_saving, depreciation, associate_cost, lease_household  summed over the
--                                          car's leases held in the year (lease_income_year())
--   household_cost = running_after_tax + lease_household
CREATE OR REPLACE FUNCTION garagebooks.after_tax_by_income_year(tz text)
RETURNS TABLE (car_id smallint, income_year integer, running_invoices numeric, running_after_tax numeric,
               lease_payments numeric, admin_fees numeric, employee_saving numeric, depreciation numeric,
               associate_cost numeric, lease_household numeric, household_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    WITH running AS (
        SELECT t.car_id, garagebooks.income_year((t.occurred_at AT TIME ZONE tz)::date) AS y,
               sum(t.amount) AS invoices,
               CASE WHEN bool_or(t.packaged AND t.effective_cost IS NULL) THEN NULL ELSE sum(t.effective_cost) END AS after
        FROM garagebooks.expense_after_tax(tz) t
        JOIN garagebooks.expense e ON e.id = t.expense_id
        JOIN garagebooks.category c ON c.id = e.category_id
        WHERE c.kind IN ('running', 'energy')
        GROUP BY 1, 2),
    leases AS (
        SELECT l.car_id, l.income_year AS y, sum(l.payments) AS payments, sum(l.admin_fees) AS admin,
               CASE WHEN bool_or(l.employee_saving IS NULL) THEN NULL ELSE sum(l.employee_saving) END AS saving,
               sum(l.depreciation) AS depreciation,
               CASE WHEN bool_or(l.associate AND l.associate_cost IS NULL) THEN NULL ELSE sum(l.associate_cost) END AS associate,
               CASE WHEN bool_or(l.household_cost IS NULL) THEN NULL ELSE sum(l.household_cost) END AS household
        FROM garagebooks.lease_income_year() l
        GROUP BY 1, 2)
    SELECT COALESCE(r.car_id, l.car_id), COALESCE(r.y, l.y), COALESCE(r.invoices, 0),
           CASE WHEN r.car_id IS NULL THEN 0 ELSE r.after END,
           COALESCE(l.payments, 0), COALESCE(l.admin, 0), CASE WHEN l.car_id IS NULL THEN 0 ELSE l.saving END,
           l.depreciation, l.associate, CASE WHEN l.car_id IS NULL THEN 0 ELSE l.household END,
           (CASE WHEN r.car_id IS NULL THEN 0 ELSE r.after END) + (CASE WHEN l.car_id IS NULL THEN 0 ELSE l.household END)
    FROM running r FULL JOIN leases l ON l.car_id = r.car_id AND l.y = r.y
$fn$;

-- The lease reminders on the app's own day, and a lease that is followed by the next one.
--   setting.app_tz  APP_TZ, written by the app on every start, so the database judges "today" as the app does: on
--                   the server's own day (UTC, usually) a lease that ended last night was still current for hours.
--                   NULL (nothing has started yet) falls back to the server's day.
-- reminder_due again, with next_lease_start as its last column: the start of another lease of the same car that
-- begins after the current one does and no later than a week after it ends. With one, the lease end is information
-- (the next lease is already loaded): never due soon or overdue, never told, not counted.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS app_tz text
    CHECK (app_tz IS NULL OR (btrim(app_tz) <> '' AND length(app_tz) <= 64));
CREATE OR REPLACE VIEW garagebooks.reminder_due AS
WITH today AS (
    SELECT COALESCE((SELECT (now() AT TIME ZONE s.app_tz)::date FROM garagebooks.setting s
                     WHERE s.id = 1 AND s.app_tz IS NOT NULL), CURRENT_DATE) AS d
), cur AS (
    SELECT DISTINCT ON (l.car_id) l.id, l.car_id, l.start_date, l.end_date, l.rego_expiry, l.rego_renewed_by_provider
    FROM garagebooks.lease l, today WHERE l.end_date >= today.d
    ORDER BY l.car_id, l.start_date, l.id
)
SELECT 'reminder'::text AS kind, r.id AS reminder_id, r.car_id, r.title, r.category_id, r.due_date,
       r.due_km, r.lead_days, r.lead_km, false AS informational, r.service_item_id, NULL::date AS next_lease_start
FROM garagebooks.reminder r
WHERE r.resolved_at IS NULL
UNION ALL
SELECT 'registration', NULL::integer, cur.car_id, 'Registration expires', NULL::smallint, cur.rego_expiry,
       NULL::numeric(9, 1), 30, 0::numeric(9, 1), cur.rego_renewed_by_provider, NULL::smallint, NULL::date
FROM cur
WHERE cur.rego_expiry IS NOT NULL
UNION ALL
SELECT 'lease_end', NULL::integer, cur.car_id, 'Lease ends', NULL::smallint, cur.end_date,
       NULL::numeric(9, 1), 90, 0::numeric(9, 1), nx.start_date IS NOT NULL, NULL::smallint, nx.start_date
FROM cur
LEFT JOIN LATERAL (SELECT min(n.start_date) AS start_date FROM garagebooks.lease n
                   WHERE n.car_id = cur.car_id AND n.id <> cur.id AND n.start_date > cur.start_date
                     AND n.start_date <= cur.end_date + 7) nx ON true;
-- Which cars a category or a service item applies to: 'all', 'electric' (cars that plug in: BEV and PHEV) or
-- 'combustion' (cars with an engine: ICE, PHEV and HEV). The expense form and the import page only offer what
-- applies to the car; expenses saved before keep what they have. The defaults are set once, when the column is
-- added, and not as anyone's edit (kept out of the change history); the owner's later choices are never overwritten.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category' AND column_name = 'applies_to') THEN
        ALTER TABLE garagebooks.category ADD COLUMN applies_to text NOT NULL DEFAULT 'all'
            CHECK (applies_to IN ('all', 'electric', 'combustion'));
        ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
        UPDATE garagebooks.category SET applies_to = 'combustion' WHERE name = 'Fuel';
        UPDATE garagebooks.category SET applies_to = 'electric' WHERE name = 'Charging';
        ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'service_item' AND column_name = 'applies_to') THEN
        ALTER TABLE garagebooks.service_item ADD COLUMN applies_to text NOT NULL DEFAULT 'all'
            CHECK (applies_to IN ('all', 'electric', 'combustion'));
        UPDATE garagebooks.service_item SET applies_to = 'combustion'
            WHERE lower(name) IN ('fuel filter', 'oil filter', 'engine oil', 'timing belt', 'air filter', 'engine air filter', 'spark plugs');
    END IF;
END $$;

--   onedrive_account.signed_in_at  when OneDrive was last signed in. The app keeps a listing of the drive in
--   memory for browsing, and this is how each web worker knows the listing belongs to an earlier sign-in.
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS signed_in_at timestamptz;

-- The folders and PDFs of the signed-in OneDrive (drivestore.py), so browsing them doesn't wait for Microsoft. A copy:
-- it is cleared on disconnect and listed again after a sign-in. drive_sync is the one row saying how far it got: the
-- next page of a listing under way, or the delta link that asks what has changed since.
CREATE TABLE IF NOT EXISTS garagebooks.drive_item (
    id        text PRIMARY KEY,
    parent_id text,                       -- NULL only for the top of the drive
    name      text NOT NULL,
    is_folder boolean NOT NULL,
    size      bigint NOT NULL DEFAULT 0,
    web_url   text
);
CREATE INDEX IF NOT EXISTS drive_item_parent ON garagebooks.drive_item (parent_id);
CREATE TABLE IF NOT EXISTS garagebooks.drive_sync (
    id           boolean PRIMARY KEY DEFAULT true CHECK (id),
    signed_in_at timestamptz,             -- the sign-in it was listed with
    cursor       text,
    complete     boolean NOT NULL DEFAULT false,
    synced_at    timestamptz,
    failed_at    timestamptz,
    lease_token  text,                    -- the run that is syncing, so only one does
    lease_until  timestamptz
);

-- Fuel: litres on a fill-up, and what they say about the car. Added to databases made before them; safe to
-- run again.
--   expense.litres      litres put in (a fuel expense; NULL for any other, and for fuel entered before this)
--   expense.full_tank   the fill-up filled the tank. Not ticked = a partial fill: its litres count towards the
--                       tank it is part of, and L/100 km is worked out when the tank is next filled
--   expense.missed_fill a fuel-up since the one before was not recorded, so the litres for this tank are not all
--                       known: the distance is still shown, L/100 km is not
--   expense.unit_price  the pump's price per litre in dollars, when entered (before any discount)
--   expense.latitude, longitude
--                       where the fuel was bought, when recorded (both or neither): the Fuel dashboard's heat map
--   category.has_litres the category's expenses record litres (Fuel by default; the owner's later edits are
--                       never overwritten)
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS litres numeric(7, 2);
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS full_tank boolean NOT NULL DEFAULT true;
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS missed_fill boolean NOT NULL DEFAULT false;
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS unit_price numeric(8, 3);
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS latitude numeric(8, 6);
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS longitude numeric(9, 6);
ALTER TABLE garagebooks.expense DROP CONSTRAINT IF EXISTS expense_unit_price_positive;
ALTER TABLE garagebooks.expense ADD CONSTRAINT expense_unit_price_positive CHECK (unit_price IS NULL OR unit_price > 0);
ALTER TABLE garagebooks.expense DROP CONSTRAINT IF EXISTS expense_location_valid;
ALTER TABLE garagebooks.expense ADD CONSTRAINT expense_location_valid CHECK (
    (latitude IS NULL) = (longitude IS NULL) AND abs(latitude) <= 90 AND abs(longitude) <= 180);
ALTER TABLE garagebooks.expense DROP CONSTRAINT IF EXISTS expense_litres_positive;
ALTER TABLE garagebooks.expense ADD CONSTRAINT expense_litres_positive CHECK (litres IS NULL OR litres > 0);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category' AND column_name = 'has_litres') THEN
        ALTER TABLE garagebooks.category ADD COLUMN has_litres boolean NOT NULL DEFAULT false;
        ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
        UPDATE garagebooks.category SET has_litres = true WHERE name = 'Fuel';
        ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    END IF;
END $$;

-- One row per fill-up (an expense with litres), in the order they were made for each car. The one definition of
-- the fuel figures: the app's list and form and the Fuel dashboard all read it.
--   distance_km   since the car's previous fill-up, whatever kind either was (NULL for the first, or where an
--                 odometer is missing)
--   tank_km, tank_litres, tank_cost, l_per_100km
--                 only on a fill-up that fills the tank, measured from the last time it was full: the litres put
--                 in since then (partial fills included) over the distance since then. NULL for the first full
--                 fill-up (nothing to measure from) and for a tank in which a fuel-up was missed
--                 (tank_cost, the money spent on the tank, is left out there too).
--   price_per_litre  the pump's price where it was entered, else what was paid per litre
CREATE OR REPLACE VIEW garagebooks.fuel_fill AS
WITH numbered AS (
    SELECT e.id, e.car_id, e.occurred_at, e.amount, e.litres, e.odometer_km, e.full_tank, e.missed_fill, e.unit_price,
           -- how many tanks were filled before this one: fill-ups with the same number are one tank
           count(*) FILTER (WHERE e.full_tank) OVER (
               PARTITION BY e.car_id ORDER BY e.occurred_at, e.id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS tank_no
    FROM garagebooks.expense e
    WHERE e.litres IS NOT NULL
), tanks AS (
    SELECT car_id, tank_no, sum(litres) AS tank_litres, sum(amount) AS tank_cost, bool_or(missed_fill) AS tank_missed,
           max(odometer_km) FILTER (WHERE full_tank) AS full_km,
           lag(max(odometer_km) FILTER (WHERE full_tank)) OVER (PARTITION BY car_id ORDER BY tank_no) AS start_km
    FROM numbered
    GROUP BY car_id, tank_no
)
SELECT n.id, n.car_id, n.occurred_at, n.amount, n.litres, n.odometer_km, n.full_tank, n.missed_fill,
       CASE WHEN n.odometer_km > prev.odometer_km THEN n.odometer_km - prev.odometer_km END AS distance_km,
       CASE WHEN n.full_tank AND n.odometer_km > t.start_km THEN n.odometer_km - t.start_km END AS tank_km,
       CASE WHEN n.full_tank AND n.odometer_km > t.start_km THEN t.tank_litres END AS tank_litres,
       CASE WHEN n.full_tank AND n.odometer_km > t.start_km AND NOT t.tank_missed THEN t.tank_cost END AS tank_cost,
       CASE WHEN n.full_tank AND n.odometer_km > t.start_km AND NOT t.tank_missed
            THEN (t.tank_litres / (n.odometer_km - t.start_km) * 100)::numeric(7, 2) END AS l_per_100km,
       COALESCE(n.unit_price, n.amount / n.litres)::numeric(9, 4) AS price_per_litre
FROM numbered n
JOIN tanks t ON t.car_id = n.car_id AND t.tank_no = n.tank_no
LEFT JOIN LATERAL (
    SELECT p.odometer_km FROM numbered p
    WHERE p.car_id = n.car_id AND p.odometer_km IS NOT NULL AND (p.occurred_at, p.id) < (n.occurred_at, n.id)
    ORDER BY p.occurred_at DESC, p.id DESC LIMIT 1
) prev ON true;

-- Which wheels a cost was for (FL, FR, RL, RR): on a per-wheel service item an expense had (brakes), and on the
-- expense itself for a per-wheel category (Tyres). per_wheel says which items and categories ask. It is set once,
-- when the column is added, and not as anyone's edit; the owner's later choices are never overwritten.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'category' AND column_name = 'per_wheel') THEN
        ALTER TABLE garagebooks.category ADD COLUMN per_wheel boolean NOT NULL DEFAULT false;
        ALTER TABLE garagebooks.category DISABLE TRIGGER log_change;
        UPDATE garagebooks.category SET per_wheel = true WHERE name = 'Tyres';
        ALTER TABLE garagebooks.category ENABLE TRIGGER log_change;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'garagebooks' AND table_name = 'service_item' AND column_name = 'per_wheel') THEN
        ALTER TABLE garagebooks.service_item ADD COLUMN per_wheel boolean NOT NULL DEFAULT false;
        UPDATE garagebooks.service_item SET per_wheel = true WHERE lower(name) IN ('brakes', 'brake pads', 'brake rotors');
    END IF;
END $$;
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS wheels text[]
    CHECK (wheels <@ ARRAY['FL', 'FR', 'RL', 'RR']);
ALTER TABLE garagebooks.expense_service_item ADD COLUMN IF NOT EXISTS wheels text[]
    CHECK (wheels <@ ARRAY['FL', 'FR', 'RL', 'RR']);

-- Tesla's Fleet API (garagebooks/tesla.py): charging invoices and service history.
--   tesla_account        at most one row. client_secret, refresh_token and auth_state are encrypted by the app with
--                        GARAGEBOOKS_ENCRYPTION_KEY, as OneDrive's are. write_cost: set TeslaMate's cost for a charge from
--                        its invoice (the one thing the app writes to a TeslaMate table).
--   tesla_charge         each charging session seen, once: its expense (kept if the expense is deleted, so the session
--                        isn't brought in again) and the TeslaMate charge whose cost was set.
--   tesla_service_visit  each service visit seen, once, with the expense made for it.
CREATE TABLE IF NOT EXISTS garagebooks.tesla_account (
    id              boolean PRIMARY KEY DEFAULT true CHECK (id),
    client_id       text,
    client_secret   text,
    region          text NOT NULL DEFAULT 'NA' CHECK (region IN ('NA', 'EU')),
    refresh_token   text,
    auth_state      text,
    auth_expires_at timestamptz,
    write_cost      boolean NOT NULL DEFAULT true,
    signin_lost_at  timestamptz,
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS garagebooks.tesla_charge (
    session_id         text PRIMARY KEY,
    car_id             smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    started_at         timestamptz NOT NULL,
    site               text,
    kwh                numeric(9, 3),
    amount             numeric(12, 2),
    currency           text,
    invoice_id         text,
    expense_id         bigint REFERENCES garagebooks.expense (id) ON DELETE SET NULL,
    teslamate_charge_id integer,
    cost_set_at        timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tesla_charge_car_idx ON garagebooks.tesla_charge (car_id, started_at);
CREATE TABLE IF NOT EXISTS garagebooks.tesla_service_visit (
    visit_id     text PRIMARY KEY,
    car_id       smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    completed_at timestamptz NOT NULL,
    visit_type   text,
    status       text,
    expense_id   bigint REFERENCES garagebooks.expense (id) ON DELETE SET NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tesla_service_visit_car_idx ON garagebooks.tesla_service_visit (car_id, completed_at);

-- The domain the app was registered with at Tesla (partner_accounts): the host that serves its public key.
ALTER TABLE garagebooks.tesla_account ADD COLUMN IF NOT EXISTS domain text
    CHECK (domain IS NULL OR domain ~ '^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$');
ALTER TABLE garagebooks.tesla_account ADD COLUMN IF NOT EXISTS registered_at timestamptz;

-- Where an expense was: the place or address as typed (or as Tesla names the site). Its latitude and longitude (above)
-- are found from it on OpenStreetMap, for the Fuel dashboard's map.
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS place text
    CHECK (place IS NULL OR char_length(place) BETWEEN 1 AND 300);

-- Fuel types: the grade bought at a fill-up (Unleaded 91, Diesel, ...), a list the owner edits on the Categories page.
-- Removing a type leaves the fill-ups that had it without one. Seeded once, when the table is first made.
DO $$
BEGIN
    IF to_regclass('garagebooks.fuel_type') IS NULL THEN
        CREATE TABLE garagebooks.fuel_type (
            id         smallserial PRIMARY KEY,
            name       text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 40),
            sort_order integer NOT NULL DEFAULT 100
        );
        INSERT INTO garagebooks.fuel_type (name, sort_order) VALUES
            ('Unleaded 91', 10), ('Premium 95', 20), ('Premium 98', 30), ('E10', 40), ('Diesel', 50), ('LPG', 60);
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS fuel_type_name_key ON garagebooks.fuel_type (lower(name));
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS fuel_type_id smallint
    REFERENCES garagebooks.fuel_type (id) ON DELETE SET NULL;
-- When a Tesla charge's invoice was last read for the GST-inclusive total and the full address (the sync puts right
-- a charge brought in before it did that, once).
ALTER TABLE garagebooks.tesla_charge ADD COLUMN IF NOT EXISTS checked_at timestamptz;
-- What the Tesla page's check corrected: the amount the sync first kept (before GST) and when it was put right.
ALTER TABLE garagebooks.tesla_charge ADD COLUMN IF NOT EXISTS corrected_from numeric(12, 2);
ALTER TABLE garagebooks.tesla_charge ADD COLUMN IF NOT EXISTS corrected_at timestamptz;

-- Reading documents with an LLM (Settings, off unless turned on): what the built-in rules leave blank on the Add
-- page is asked of the provider, with the text read from the document and card and account numbers taken out.
--   llm_provider  NULL (off) or 'gemini'
--   llm_model     the provider's model name; NULL = the app's default
--   llm_api_key   the provider's API key, encrypted by the app with GARAGEBOOKS_ENCRYPTION_KEY
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS llm_provider text
    CHECK (llm_provider IS NULL OR llm_provider IN ('gemini'));
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS llm_model text
    CHECK (llm_model IS NULL OR llm_model ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$');
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS llm_api_key text;

-- Infotainment map updates (mapupdates.py), off unless switched on for a car on the Reminders page.
--   map_check       ask the maker's portal about this car's VIN each week
--   map_seen        the releases already told of ("name|week/year"), so each makes one reminder
--   map_checked_at  when it was last asked, and map_result what it answered
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS map_check boolean NOT NULL DEFAULT false;
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS map_seen text[] NOT NULL DEFAULT '{}';
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS map_checked_at timestamptz;
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS map_result text CHECK (map_result IS NULL OR length(map_result) <= 500);

-- Map packages: what the portal said about a car's maps, and the downloads into the maps folder.
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS map_details jsonb;
CREATE TABLE IF NOT EXISTS garagebooks.map_download (
    file        text PRIMARY KEY CHECK (file ~ '^[A-Za-z0-9_-]+\.zip$'),
    state       text NOT NULL CHECK (state IN ('running', 'done', 'failed')),
    done_bytes  bigint NOT NULL DEFAULT 0,
    total_bytes bigint,
    message     text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- ntfy access token (Settings), encrypted with GARAGEBOOKS_ENCRYPTION_KEY and sent as a Bearer token. NULL = none.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS notify_token text;

-- Which car a Linkt tag or number plate belongs to, as confirmed on its import page ('tag:123', 'plate:ABC123'): the
-- import uses it when more than one car was owned on a toll's day. A car can have several (a tag is replaced, a plate
-- changes with a move interstate), and one can pass to the next car.
CREATE TABLE IF NOT EXISTS garagebooks.linkt_vehicle (
    identifier text NOT NULL CHECK (identifier ~ '^(tag|plate):.{1,40}$'),
    car_id     smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    PRIMARY KEY (identifier, car_id)
);

-- The kinds of notice switched off under Settings, Notifications (notices.KINDS). TeslaMate's keeps its own column.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS notify_off text[] NOT NULL DEFAULT '{}';

-- An estimate of the odometer at a moment, for a car TeslaMate doesn't track, from the readings near it (entered on
-- the car or on an expense of any category). Shown beside an expense that has none, and never saved, so a guess can't
-- feed cost per km, reminders or another guess. Between two readings it is in proportion to the time; up to 90 days
-- past the last (or before the first) it carries on at the pace of the readings there, where two at least 14 days apart
-- give one. NULL when that isn't enough to say.
CREATE OR REPLACE FUNCTION garagebooks.odometer_estimate(p_car integer, p_at timestamptz) RETURNS integer
LANGUAGE plpgsql STABLE AS $fn$
DECLARE
    before record;
    after record;
    edge record;
    other record;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM garagebooks.car WHERE id = p_car AND teslamate_car_id IS NULL) THEN
        RETURN NULL;
    END IF;
    SELECT r.km, r.at INTO before FROM (
        SELECT km, read_at AS at FROM garagebooks.odometer_reading WHERE car_id = p_car
        UNION ALL SELECT odometer_km, occurred_at FROM garagebooks.expense WHERE car_id = p_car AND odometer_km IS NOT NULL
    ) r WHERE r.at <= p_at ORDER BY r.at DESC, r.km DESC LIMIT 1;
    SELECT r.km, r.at INTO after FROM (
        SELECT km, read_at AS at FROM garagebooks.odometer_reading WHERE car_id = p_car
        UNION ALL SELECT odometer_km, occurred_at FROM garagebooks.expense WHERE car_id = p_car AND odometer_km IS NOT NULL
    ) r WHERE r.at >= p_at ORDER BY r.at, r.km LIMIT 1;
    IF before.at IS NOT NULL AND after.at IS NOT NULL THEN
        IF after.km < before.km THEN RETURN NULL; END IF;
        IF after.at = before.at THEN RETURN round(before.km); END IF;
        RETURN round(before.km + (after.km - before.km)
                     * (extract(epoch FROM p_at - before.at) / extract(epoch FROM after.at - before.at))::numeric);
    END IF;
    IF before.at IS NULL AND after.at IS NULL THEN RETURN NULL; END IF;
    IF before.at IS NOT NULL THEN edge := before; ELSE edge := after; END IF;
    IF abs(extract(epoch FROM p_at - edge.at)) > 90 * 86400 THEN RETURN NULL; END IF;
    -- The nearest other reading at least 14 days away, on the side the readings are, gives the pace.
    SELECT r.km, r.at INTO other FROM (
        SELECT km, read_at AS at FROM garagebooks.odometer_reading WHERE car_id = p_car
        UNION ALL SELECT odometer_km, occurred_at FROM garagebooks.expense WHERE car_id = p_car AND odometer_km IS NOT NULL
    ) r WHERE abs(extract(epoch FROM r.at - edge.at)) >= 14 * 86400
    ORDER BY abs(extract(epoch FROM r.at - edge.at)) LIMIT 1;
    IF other.at IS NULL OR (edge.km - other.km) * extract(epoch FROM edge.at - other.at) < 0 THEN RETURN NULL; END IF;
    RETURN NULLIF(greatest(round(edge.km + (edge.km - other.km)
        * (extract(epoch FROM p_at - edge.at) / extract(epoch FROM edge.at - other.at))::numeric), 0), 0);
END $fn$;

-- The mailbox's folders, kept the same way (drivestore.MailFolderStore): same columns, cleared with its sign-in.
CREATE TABLE IF NOT EXISTS garagebooks.mail_folder (LIKE garagebooks.drive_item INCLUDING ALL);
CREATE TABLE IF NOT EXISTS garagebooks.mail_folder_sync (LIKE garagebooks.drive_sync INCLUDING ALL);
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_signed_in_at timestamptz;

-- Reading a photo with the LLM when the text read from it gave no amount (Settings, off unless ticked), and a limit on
-- what is asked, because the free tiers allow few requests a day.
--   llm_image        also send the photo itself (card numbers can't be taken out of a picture)
--   llm_daily_limit  the most requests the app sends the provider in a day, text and photo together
--   llm_use          how many it has sent each day
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS llm_image boolean NOT NULL DEFAULT false;
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS llm_daily_limit integer NOT NULL DEFAULT 20
    CHECK (llm_daily_limit BETWEEN 1 AND 1000);
CREATE TABLE IF NOT EXISTS garagebooks.llm_use (
    day      date PRIMARY KEY,
    requests integer NOT NULL DEFAULT 0
);

-- What the import page read of each file or email (the slow part: a download, then OCR for a scan), so a later session
-- that is offered the same file again doesn't read it again. Only the reading is kept, never the proposal: what to
-- propose is worked out again from it every time, so a change to those rules shows at once.
--   ref      the file's link or path, or the email's link (with its attachment)
--   version  invoices.READ_VERSION when it was read: a newer reading method (OCR, say) reads again
--   size     the size the listing gave, so a file replaced by another is read again
--   text     the text read (the subject and body, for an email with no PDF)
--   email    for an email: {subject, sender, received, text, web_url}
CREATE TABLE IF NOT EXISTS garagebooks.import_read (
    ref     text PRIMARY KEY CHECK (ref <> '' AND length(ref) <= 4000),
    version integer NOT NULL,
    size    bigint,
    text    text NOT NULL CHECK (length(text) <= 1000000),
    email   jsonb,
    read_at timestamptz NOT NULL DEFAULT now()
);

-- New invoices the scheduled scans find (the mail job in a car's mailbox folder, the onedrive_folders job in its
-- OneDrive folder), read once so a notice can say what each is and offer to import it (notices.invoice_notices).
--   invoice_watch  the folder of each car and kind that is watched, and since when: a folder looked at for the first
--                  time (or chosen anew) only notes what it already holds, so old invoices are never a flood of notices
--   found_invoice  each file or email found, by its link (ref). quiet: noted on a first look, or not an invoice (a
--                  lease form, a brochure), so never told. occurred_on, category, vendor, amount: what was read from it
--                  (blank when it couldn't be). Imported or skipped is not kept here: the expense and import_skip say.
CREATE TABLE IF NOT EXISTS garagebooks.invoice_watch (
    car_id     smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    kind       text NOT NULL CHECK (kind IN ('mail', 'onedrive')),
    folder_id  text NOT NULL CHECK (folder_id <> ''),
    started_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (car_id, kind)
);
CREATE TABLE IF NOT EXISTS garagebooks.found_invoice (
    id          bigserial PRIMARY KEY,
    car_id      smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    kind        text NOT NULL CHECK (kind IN ('mail', 'onedrive')),
    ref         text NOT NULL CHECK (ref <> '' AND length(ref) <= 4000),
    name        text NOT NULL CHECK (length(name) <= 400),
    quiet       boolean NOT NULL DEFAULT false,
    occurred_on date,
    category    text CHECK (length(category) <= 100),
    vendor      text CHECK (length(vendor) <= 200),
    amount      numeric(12, 2),
    found_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (car_id, kind, ref)
);
--   found_invoice.token  the secret in a New invoice notice's Accept link, so only the notice can import it at a tap
ALTER TABLE garagebooks.found_invoice ADD COLUMN IF NOT EXISTS token text CHECK (token IS NULL OR length(token) <= 100);

-- The bytes of the PDFs the import has read or the app has stored, so the same document is recognised whatever its name,
-- folder, link or source (OneDrive, the mailbox, the invoice folder, the Add form).
--   ref         the file's link or path
--   sha384      a SHA-384 hash of the PDF's bytes (an ISM-approved algorithm)
--   expense_id  the expense the file was imported to, attached to or uploaded with; empty until then, and again if that
--               expense is deleted (the file is then offered like any other)
CREATE TABLE IF NOT EXISTS garagebooks.file_hash (
    ref        text PRIMARY KEY CHECK (ref <> '' AND length(ref) <= 4000),
    sha384     text NOT NULL CHECK (sha384 ~ '^[0-9a-f]{96}$'),
    expense_id bigint REFERENCES garagebooks.expense (id) ON DELETE SET NULL,
    read_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS file_hash_sha384_idx ON garagebooks.file_hash (sha384) WHERE expense_id IS NOT NULL;

-- Accept on a New invoice notice, answered through ntfy (noticeaccept).
--   setting.notify_accept        Accept posts to the notices' ntfy topic, which the app listens to; off: it opens the app
--   found_invoice.answered_at    when the last tap that has been answered was sent, so none is answered twice
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS notify_accept boolean NOT NULL DEFAULT false;
ALTER TABLE garagebooks.found_invoice ADD COLUMN IF NOT EXISTS answered_at timestamptz;

-- The claims connector's saved provider session, kept here so a connector that loses it (a restart, a rebuilt
-- container) can be given it back without another email-code sign-in. One row, encrypted by secretbox.py: the
-- session is as sensitive as the provider password.
--   session   the encrypted session text (never read back to a page or a log)
--   saved_at  when it last changed
CREATE TABLE IF NOT EXISTS garagebooks.claims_session (
    id       boolean PRIMARY KEY DEFAULT true CHECK (id),
    session  text NOT NULL CHECK (length(session) <= 600000),
    saved_at timestamptz NOT NULL DEFAULT now()
);

-- Names that are one business under another name over the years (Woolworths Caltex, EG Club and Ampol are one;
-- Coles Express and Shell are one): an alias, in lower case, and the name it stands for. vendor_group() gives a
-- vendor's group for the dashboard; the Add page names a fuel receipt's vendor the same way.
--   vendor_alias          the owner's own names (Settings, Vendor names). One for an alias the built-in list also has wins.
--   vendor_alias_builtin  the names this app ships, made again on each start (the owner never edits it)
CREATE TABLE IF NOT EXISTS garagebooks.vendor_alias (
    alias   text PRIMARY KEY CHECK (alias = lower(alias) AND length(alias) BETWEEN 1 AND 100),
    vendor  text NOT NULL CHECK (length(vendor) BETWEEN 1 AND 100)
);
CREATE TABLE IF NOT EXISTS garagebooks.vendor_alias_builtin (
    alias   text PRIMARY KEY CHECK (alias = lower(alias)),
    vendor  text NOT NULL
);
DELETE FROM garagebooks.vendor_alias_builtin;
INSERT INTO garagebooks.vendor_alias_builtin (alias, vendor) VALUES
    ('caltex', 'Ampol'), ('caltex woolworths', 'Ampol'), ('woolworths caltex', 'Ampol'),
    ('ampol woolworths', 'Ampol'), ('woolworths ampol', 'Ampol'), ('eg ampol', 'Ampol'),
    ('eg club', 'Ampol'), ('eg australia', 'Ampol'), ('eg group', 'Ampol'), ('eg fuel', 'Ampol'),
    ('coles express', 'Shell'), ('shell coles express', 'Shell'), ('shell coles', 'Shell'),
    ('coles shell', 'Shell'), ('reddy express', 'Shell'),
    ('liberty oil', 'Liberty'), ('liberty fuel', 'Liberty');

CREATE OR REPLACE FUNCTION garagebooks.vendor_group(name text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT COALESCE((SELECT a.vendor FROM garagebooks.vendor_alias a WHERE a.alias = lower(btrim(name))),
                    (SELECT b.vendor FROM garagebooks.vendor_alias_builtin b WHERE b.alias = lower(btrim(name))),
                    NULLIF(btrim(name), ''))
$$;

-- Invoices in OneDrive open through the app when it can fetch them, which the Grafana dashboard's Invoice column
-- needs to know (it can't see the encrypted sign-in). setting.onedrive_signed_in is true while OneDrive has a saved
-- sign-in; a trigger keeps it so whichever code changes the sign-in, and the app clears it at start when it has no
-- encryption key (a sign-in it can't use).
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS onedrive_signed_in boolean NOT NULL DEFAULT false;
CREATE OR REPLACE FUNCTION garagebooks.note_onedrive_signed_in() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    UPDATE garagebooks.setting SET onedrive_signed_in = (NEW.refresh_token IS NOT NULL) WHERE id = 1;
    RETURN NEW;
END
$fn$;
DROP TRIGGER IF EXISTS note_signed_in ON garagebooks.onedrive_account;
CREATE TRIGGER note_signed_in AFTER INSERT OR UPDATE OF refresh_token ON garagebooks.onedrive_account
    FOR EACH ROW EXECUTE FUNCTION garagebooks.note_onedrive_signed_in();
UPDATE garagebooks.setting SET onedrive_signed_in = EXISTS (SELECT 1 FROM garagebooks.onedrive_account
    WHERE refresh_token IS NOT NULL) WHERE id = 1 AND NOT onedrive_signed_in;

-- The after-tax function once more: a packaged expense is paid entirely from pre-tax salary, so the lease's own
-- pre-tax and post-tax payments no longer split it (the provider's post-tax contribution is set by the car's
-- value, not by any expense). Columns as before; lease.effective_cost() is the Python twin.
--   effective = (amount, or amount - gst_amount, or amount x 10 / 11 unless category.gst_free)
--               x (1 - rate / 100), rounded half away from zero to the cent; no rate: NULL for a packaged expense
CREATE OR REPLACE FUNCTION garagebooks.expense_after_tax(tz text)
RETURNS TABLE (expense_id bigint, car_id smallint, occurred_at timestamptz, amount numeric,
               packaged boolean, effective_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT e.id, e.car_id, e.occurred_at, e.amount, p.packaged,
           CASE WHEN NOT p.packaged THEN e.amount
                WHEN r.rate IS NULL THEN NULL
                WHEN e.gst_amount IS NOT NULL THEN round((e.amount - e.gst_amount) * (100 - r.rate) / 100, 2)
                ELSE round(e.amount * CASE WHEN k.gst_free THEN 1 ELSE 10 END * (100 - r.rate)
                               / ((CASE WHEN k.gst_free THEN 1 ELSE 11 END) * 100), 2) END
    FROM garagebooks.expense e
    JOIN garagebooks.category k ON k.id = e.category_id
    LEFT JOIN LATERAL (SELECT l.id FROM garagebooks.lease l
                       WHERE l.car_id = e.car_id
                         AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
                       ORDER BY l.start_date LIMIT 1) l ON true
    CROSS JOIN LATERAL (SELECT COALESCE(e.packaged, l.id IS NOT NULL AND k.kind <> 'purchase') AS packaged) p
    CROSS JOIN LATERAL (SELECT garagebooks.marginal_rate('employee', (e.occurred_at AT TIME ZONE tz)::date) AS rate) r
$fn$;

-- Where a lease's yearly cost comes from, per income year, for the "savings and costs" chart. The post-tax contribution
-- is no expense: it is the provider's charge for the car's value, so it is shown here, derived from the lease, and
-- never added to the expense list. Costs are positive; the two credits are what the household gets back.
--   pretax_payments   the pre-tax lease payments    contribution      the post-tax contribution (post-tax payment)
--   provider_fee      the provider's admin fees     contribution_gst  the GST on the contribution, from pre-tax salary
--   setup_fee         the lease's one-off setup fee associate_cost    an associate lease's extra tax (0 otherwise)
--   payments_received what an associate receives for the lease (0 when nobody does)
--   tax_saved         the tax saved on pre-tax salary (employee_saving) and on the setup fee (setup_fee_saving)
--   household_cost    costs - payments_received - tax_saved, as in lease_income_year(); NULL when a bracket is missing
CREATE OR REPLACE FUNCTION garagebooks.package_cost_year()
RETURNS TABLE (lease_id integer, car_id smallint, income_year integer, pretax_payments numeric, contribution numeric,
               provider_fee numeric, contribution_gst numeric, setup_fee numeric, associate_cost numeric,
               payments_received numeric, tax_saved numeric, household_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT y.lease_id, y.car_id, y.income_year,
           y.payments - y.contribution, y.contribution, y.admin_fees, y.contribution_gst, y.setup_fee,
           CASE WHEN y.associate THEN y.associate_cost ELSE 0 END,
           CASE WHEN y.associate THEN y.payments ELSE 0 END,
           y.employee_saving + y.setup_fee_saving, y.household_cost
    FROM garagebooks.lease_income_year() y
$fn$;

-- When the work was actually done, if that isn't the invoice's moment (occurred_at, which claims and financing go by).
-- NULL: when it was invoiced. Reminders and the odometer estimate go by it.
ALTER TABLE garagebooks.expense ADD COLUMN IF NOT EXISTS service_at timestamptz;

-- Further times the same expense's work was done: four tyres bought, two fitted now (the expense's own service_at and
-- wheels) and two later (a visit). Each says when, which wheels, and optionally the odometer then.
CREATE TABLE IF NOT EXISTS garagebooks.expense_service_visit (
    id          bigserial PRIMARY KEY,
    expense_id  bigint NOT NULL REFERENCES garagebooks.expense (id) ON DELETE CASCADE,
    service_at  timestamptz NOT NULL,
    wheels      text[] CHECK (wheels <@ ARRAY['FL', 'FR', 'RL', 'RR']),
    odometer_km numeric(9, 1) CHECK (odometer_km IS NULL OR odometer_km >= 0)
);
CREATE INDEX IF NOT EXISTS expense_service_visit_expense_idx ON garagebooks.expense_service_visit (expense_id);

-- The lease payment is not a budget pool: the lease sets it and it doesn't change, so it is not budgeted. Budgets
-- once entered for it are dropped (the lease's own payments hold the figure), and no category keeps it.
DELETE FROM garagebooks.lease_budget WHERE pool = 'lease';
UPDATE garagebooks.category SET budget_pool = NULL WHERE budget_pool = 'lease';

-- When the claims provider is asked for news (claims_schedule.py, set on the Claims page), when it was last tried, and
-- what it last said can be reimbursed.
CREATE TABLE IF NOT EXISTS garagebooks.claims_schedule (
    id              boolean PRIMARY KEY DEFAULT true CHECK (id),
    sync_on         boolean NOT NULL DEFAULT true,
    sync_days       integer NOT NULL DEFAULT 14 CHECK (sync_days BETWEEN 1 AND 90),
    sync_next       date,
    sync_tried_at   timestamptz,
    status_on       boolean NOT NULL DEFAULT true,
    status_days     integer NOT NULL DEFAULT 1 CHECK (status_days BETWEEN 1 AND 30),
    status_tried_at timestamptz,
    signin_on_new   boolean NOT NULL DEFAULT true,
    signin_tried_at timestamptz,
    balance         numeric(12, 2),
    balance_at      timestamptz
);

-- ---- odometer declarations (declarations.py): a signed PDF form, filed and emailed every so often ------------

-- The sign-in that sends the mail: a third one on the Microsoft app registration, with its own account and token.
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS send_refresh_token text;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS send_account text;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS send_signin_lost_at timestamptz;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS send_signin_checked_at timestamptz;
-- What the mailbox's sign-in was granted: it may send only once it was connected with Mail.Send.
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_scope text;

-- The one row of settings. signing_key is encrypted (secretbox.py).
CREATE TABLE IF NOT EXISTS garagebooks.declaration_setting (
    id                   boolean PRIMARY KEY DEFAULT true CHECK (id),
    enabled              boolean NOT NULL DEFAULT false,
    car_id               smallint REFERENCES garagebooks.car (id) ON DELETE SET NULL,
    every_days           integer NOT NULL DEFAULT 14 CHECK (every_days BETWEEN 1 AND 366),
    send_after           time NOT NULL DEFAULT '09:00',
    email_on             boolean NOT NULL DEFAULT true,
    recipient            text,
    subject              text NOT NULL DEFAULT 'Odometer declaration',
    body                 text NOT NULL DEFAULT 'Please find my odometer declaration attached.',
    template             bytea,
    template_name        text,
    template_at          timestamptz,
    fields               jsonb NOT NULL DEFAULT '{}',     -- {field name: {"source": ..., "text": ...}}
    signature_field      text,
    date_format          text NOT NULL DEFAULT '%d/%m/%y',
    send_from            text CHECK (send_from IN ('mailbox', 'other')),  -- NULL: never chosen (the mailbox)
    form_url             text,                             -- where the connector fetches the blank form from
    mapped_fields        jsonb,                            -- the form's fields when the mapping was last saved
    profile              jsonb,                            -- the connector's last GET /v1/profile answer
    profile_at           timestamptz,
    sign_on              boolean NOT NULL DEFAULT true,
    signer_name          text,
    stamp_text           text NOT NULL DEFAULT E'Signed by {signer}\n{time}',
    signing_cert         text,
    signing_key          text,
    folder_id            text,
    folder_path          text,
    name_format          text,
    year_end_name_format text,
    split_on             boolean NOT NULL DEFAULT true,
    split_day            integer NOT NULL DEFAULT 31 CHECK (split_day BETWEEN 1 AND 31),
    split_month          integer NOT NULL DEFAULT 3 CHECK (split_month BETWEEN 1 AND 12),
    previous_date        date,
    previous_odometer    integer CHECK (previous_odometer >= 0),
    problem              text,                            -- why the scheduled job couldn't go ahead, until it can
    problem_at           timestamptz
);
INSERT INTO garagebooks.declaration_setting (id) VALUES (true) ON CONFLICT (id) DO NOTHING;

-- One row for each email (or filing). prepared -> uploaded -> sending -> sent; failed = known not to have left, tried
-- again; sending and never finished = unknown whether it was delivered, so never tried again by itself.
CREATE TABLE IF NOT EXISTS garagebooks.declaration (
    id               bigserial PRIMARY KEY,
    car_id           smallint REFERENCES garagebooks.car (id) ON DELETE SET NULL,
    car_name         text NOT NULL,
    status           text NOT NULL DEFAULT 'prepared'
                     CHECK (status IN ('prepared', 'uploaded', 'sending', 'sent', 'failed', 'discarded')),
    closing_date     date NOT NULL,
    closing_odometer integer NOT NULL,
    total_km         integer NOT NULL,
    email_on         boolean NOT NULL,
    recipient        text,
    subject          text,
    error            text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    sent_at          timestamptz
);
-- The PDFs of a declaration: one, or one for each side of a tax-year split date.
CREATE TABLE IF NOT EXISTS garagebooks.declaration_part (
    id               bigserial PRIMARY KEY,
    declaration_id   bigint NOT NULL REFERENCES garagebooks.declaration (id) ON DELETE CASCADE,
    seq              integer NOT NULL,
    opening_date     date NOT NULL,
    opening_odometer integer NOT NULL,
    closing_date     date NOT NULL,
    closing_odometer integer NOT NULL,
    year_end         boolean NOT NULL,
    filename         text NOT NULL,
    pdf              bytea NOT NULL,
    upload_tried     boolean NOT NULL DEFAULT false,
    uploaded_url     text,
    UNIQUE (declaration_id, seq)
);

-- ---- claiming by the kilometre (lease.charging_reimbursed, electric cars) ----------------------------------------
-- Fuel and charging expenses dated in such a lease can't be claimed, so they are paid personally; the provider pays a
-- rate for each kilometre from the package instead, and the tax saved on that is what the owner gains. No GST.

-- Is this expense one of those? One already claimed, or that the provider's history holds, was paid by the package.
CREATE OR REPLACE FUNCTION garagebooks.per_km_personal(p_expense bigint, tz text) RETURNS boolean
LANGUAGE sql STABLE
AS $fn$
    SELECT EXISTS (
        SELECT 1 FROM garagebooks.expense e
        JOIN garagebooks.category k ON k.id = e.category_id AND k.budget_pool = 'fuel_charging'
        JOIN garagebooks.car c ON c.id = e.car_id AND c.kind = 'BEV'
        JOIN garagebooks.lease l ON l.car_id = e.car_id AND l.charging_reimbursed
             AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
        WHERE e.id = p_expense
          AND NOT EXISTS (SELECT 1 FROM garagebooks.expense_claim x WHERE x.expense_id = e.id)
          AND NOT EXISTS (SELECT 1 FROM garagebooks.provider_claim x WHERE x.expense_id = e.id)
          AND NOT EXISTS (SELECT 1 FROM garagebooks.provider_transaction x
                          WHERE x.expense_id = e.id AND x.kind = 'direct_payment'))
$fn$;

CREATE OR REPLACE FUNCTION garagebooks.expense_after_tax(tz text)
RETURNS TABLE (expense_id bigint, car_id smallint, occurred_at timestamptz, amount numeric,
               packaged boolean, effective_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT e.id, e.car_id, e.occurred_at, e.amount, p.packaged,
           CASE WHEN NOT p.packaged THEN e.amount
                WHEN r.rate IS NULL THEN NULL
                WHEN e.gst_amount IS NOT NULL THEN round((e.amount - e.gst_amount) * (100 - r.rate) / 100, 2)
                ELSE round(e.amount * CASE WHEN k.gst_free THEN 1 ELSE 10 END * (100 - r.rate)
                               / ((CASE WHEN k.gst_free THEN 1 ELSE 11 END) * 100), 2) END
    FROM garagebooks.expense e
    JOIN garagebooks.category k ON k.id = e.category_id
    LEFT JOIN LATERAL (SELECT l.id FROM garagebooks.lease l
                       WHERE l.car_id = e.car_id
                         AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
                       ORDER BY l.start_date LIMIT 1) l ON true
    CROSS JOIN LATERAL (SELECT COALESCE(e.packaged, l.id IS NOT NULL AND k.kind <> 'purchase'
                                                    AND NOT garagebooks.per_km_personal(e.id, tz)) AS packaged) p
    CROSS JOIN LATERAL (SELECT garagebooks.marginal_rate('employee', (e.occurred_at AT TIME ZONE tz)::date) AS rate) r
$fn$;

-- The reimbursement, cut where the rate changes (1 April, the FBT year) and where the tax rate does (1 July), up to
-- now, on the app's days (setting.app_tz). km is NULL when the odometer isn't known at either end: never 0.
CREATE OR REPLACE FUNCTION garagebooks.home_charging_segments(tz text)
RETURNS TABLE (car_id smallint, lease_id integer, fbt_year integer, income_year integer, km numeric, amount numeric,
               tax_saved numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT s.car_id, s.lease_id, garagebooks.fbt_year(s.first_day), garagebooks.income_year(s.first_day), d.km,
           round(d.km * rate.cents_per_km / 100, 2),
           round(round(d.km * rate.cents_per_km / 100, 2)
                 * garagebooks.marginal_rate('employee', s.first_day) / 100, 2)
    FROM (SELECT l.car_id, l.id AS lease_id, greatest(l.start_date, p.first_day) AS first_day,
                 least(l.end_date, p.last_day, (now() AT TIME ZONE tz)::date) AS last_day
          FROM garagebooks.lease l
          JOIN garagebooks.car c ON c.id = l.car_id AND c.kind = 'BEV'
          CROSS JOIN LATERAL generate_series(extract(year FROM l.start_date)::int - 1,
                                             extract(year FROM l.end_date)::int) y
          CROSS JOIN LATERAL (VALUES (make_date(y, 4, 1), make_date(y, 6, 30)),
                                     (make_date(y, 7, 1), make_date(y + 1, 3, 31))) p(first_day, last_day)
          WHERE l.charging_reimbursed) s
    CROSS JOIN LATERAL (SELECT garagebooks.odometer_at(s.car_id::integer, s.first_day::timestamp AT TIME ZONE tz) AS a,
                               garagebooks.odometer_at(s.car_id::integer, least((s.last_day + 1)::timestamp
                                                                            AT TIME ZONE tz, now())) AS b) o
    CROSS JOIN LATERAL (SELECT CASE WHEN o.b >= o.a THEN round((o.b - o.a)::numeric, 1) END AS km) d
    LEFT JOIN LATERAL (SELECT r.cents_per_km FROM garagebooks.ev_charging_rate r
                       WHERE r.fbt_year <= garagebooks.fbt_year(s.first_day)
                       ORDER BY r.fbt_year DESC LIMIT 1) rate ON true
    WHERE s.first_day <= s.last_day
$fn$;

CREATE OR REPLACE FUNCTION garagebooks.home_charging_year(tz text)
RETURNS TABLE (car_id smallint, lease_id integer, income_year integer, km numeric, amount numeric, tax_saved numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT s.car_id, s.lease_id, s.income_year,
           CASE WHEN bool_or(s.km IS NULL) THEN NULL ELSE sum(s.km) END,
           CASE WHEN bool_or(s.amount IS NULL) THEN NULL ELSE sum(s.amount) END,
           CASE WHEN bool_or(s.tax_saved IS NULL) THEN NULL ELSE sum(s.tax_saved) END
    FROM garagebooks.home_charging_segments(tz) s
    GROUP BY 1, 2, 3
$fn$;

-- The income year's after-tax cost once more: running costs are less the tax saved on the reimbursement.
CREATE OR REPLACE FUNCTION garagebooks.after_tax_by_income_year(tz text)
RETURNS TABLE (car_id smallint, income_year integer, running_invoices numeric, running_after_tax numeric,
               lease_payments numeric, admin_fees numeric, employee_saving numeric, depreciation numeric,
               associate_cost numeric, lease_household numeric, household_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    WITH running AS (
        SELECT t.car_id, garagebooks.income_year((t.occurred_at AT TIME ZONE tz)::date) AS y,
               sum(t.amount) AS invoices,
               CASE WHEN bool_or(t.packaged AND t.effective_cost IS NULL) THEN NULL ELSE sum(t.effective_cost) END AS after
        FROM garagebooks.expense_after_tax(tz) t
        JOIN garagebooks.expense e ON e.id = t.expense_id
        JOIN garagebooks.category c ON c.id = e.category_id
        WHERE c.kind IN ('running', 'energy')
        GROUP BY 1, 2),
    charging AS (
        SELECT h.car_id, h.income_year AS y,
               CASE WHEN bool_or(h.tax_saved IS NULL) THEN NULL ELSE sum(h.tax_saved) END AS saved
        FROM garagebooks.home_charging_year(tz) h
        GROUP BY 1, 2),
    costs AS (
        SELECT COALESCE(r.car_id, c.car_id) AS car_id, COALESCE(r.y, c.y) AS y, COALESCE(r.invoices, 0) AS invoices,
               (CASE WHEN r.car_id IS NULL THEN 0 ELSE r.after END)
               - (CASE WHEN c.car_id IS NULL THEN 0 ELSE c.saved END) AS after
        FROM running r FULL JOIN charging c ON c.car_id = r.car_id AND c.y = r.y),
    leases AS (
        SELECT l.car_id, l.income_year AS y, sum(l.payments) AS payments, sum(l.admin_fees) AS admin,
               CASE WHEN bool_or(l.employee_saving IS NULL) THEN NULL ELSE sum(l.employee_saving) END AS saving,
               sum(l.depreciation) AS depreciation,
               CASE WHEN bool_or(l.associate AND l.associate_cost IS NULL) THEN NULL ELSE sum(l.associate_cost) END AS associate,
               CASE WHEN bool_or(l.household_cost IS NULL) THEN NULL ELSE sum(l.household_cost) END AS household
        FROM garagebooks.lease_income_year() l
        GROUP BY 1, 2)
    SELECT COALESCE(r.car_id, l.car_id), COALESCE(r.y, l.y), COALESCE(r.invoices, 0),
           CASE WHEN r.car_id IS NULL THEN 0 ELSE r.after END,
           COALESCE(l.payments, 0), COALESCE(l.admin, 0), CASE WHEN l.car_id IS NULL THEN 0 ELSE l.saving END,
           l.depreciation, l.associate, CASE WHEN l.car_id IS NULL THEN 0 ELSE l.household END,
           (CASE WHEN r.car_id IS NULL THEN 0 ELSE r.after END) + (CASE WHEN l.car_id IS NULL THEN 0 ELSE l.household END)
    FROM costs r FULL JOIN leases l ON l.car_id = r.car_id AND l.y = r.y
$fn$;

CREATE OR REPLACE FUNCTION garagebooks.package_cost_year()
RETURNS TABLE (lease_id integer, car_id smallint, income_year integer, pretax_payments numeric, contribution numeric,
               provider_fee numeric, contribution_gst numeric, setup_fee numeric, associate_cost numeric,
               payments_received numeric, tax_saved numeric, household_cost numeric)
LANGUAGE sql STABLE
AS $fn$
    SELECT y.lease_id, y.car_id, y.income_year,
           y.payments - y.contribution, y.contribution, y.admin_fees, y.contribution_gst, y.setup_fee,
           CASE WHEN y.associate THEN y.associate_cost ELSE 0 END,
           CASE WHEN y.associate THEN y.payments ELSE 0 END,
           y.employee_saving + y.setup_fee_saving + CASE WHEN h.lease_id IS NULL THEN 0 ELSE h.tax_saved END,
           y.household_cost - CASE WHEN h.lease_id IS NULL THEN 0 ELSE h.tax_saved END
    FROM garagebooks.lease_income_year() y
    LEFT JOIN garagebooks.home_charging_year(COALESCE((SELECT s.app_tz FROM garagebooks.setting s WHERE s.id = 1),
                                                      current_setting('TimeZone'))) h
           ON h.lease_id = y.lease_id AND h.income_year = y.income_year
$fn$;

-- The sign-in code email (code_email.py): whether to delete it once used, and the one last sent to the connector.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS claims_code_delete boolean NOT NULL DEFAULT true;
ALTER TABLE garagebooks.claims_schedule ADD COLUMN IF NOT EXISTS code_email text;

-- ---- how home charging is claimed (per car per FBT year), and declarations for several cars ---------------------

-- 'actual' = actual costs are claimed; 'per_km' = the ATO's cents per km. A year with no row takes the latest earlier
-- year's choice, and with none it is 'actual'. It replaces lease.charging_reimbursed.
CREATE TABLE IF NOT EXISTS garagebooks.car_charging_method (
    car_id   smallint NOT NULL REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    fbt_year integer NOT NULL,
    method   text NOT NULL CHECK (method IN ('actual', 'per_km')),
    PRIMARY KEY (car_id, fbt_year)
);
-- A plug-in hybrid's petrol consumption in hybrid mode (L/100 km, the manufacturer's Condition B figure): what the
-- ATO's per-kilometre method takes the petrol kilometres from.
ALTER TABLE garagebooks.car ADD COLUMN IF NOT EXISTS hybrid_l_per_100km numeric(5, 2)
    CHECK (hybrid_l_per_100km IS NULL OR hybrid_l_per_100km > 0);

CREATE OR REPLACE FUNCTION garagebooks.charging_method(p_car integer, p_year integer) RETURNS text
LANGUAGE sql STABLE
AS $fn$
    SELECT COALESCE((SELECT m.method FROM garagebooks.car_charging_method m
                     WHERE m.car_id = p_car AND m.fbt_year <= p_year ORDER BY m.fbt_year DESC LIMIT 1), 'actual')
$fn$;

-- The leases' old tick, carried over once: the FBT years a ticked lease covers are 'per_km', and years that only an
-- unticked lease of the same car covers stay 'actual'. A choice already made is never overwritten.
ALTER TABLE garagebooks.setting ADD COLUMN IF NOT EXISTS charging_method_migrated boolean NOT NULL DEFAULT false;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM garagebooks.setting WHERE id = 1 AND NOT charging_method_migrated) THEN
        INSERT INTO garagebooks.car_charging_method (car_id, fbt_year, method)
        SELECT l.car_id, y, CASE WHEN bool_or(l.charging_reimbursed) THEN 'per_km' ELSE 'actual' END
        FROM garagebooks.lease l
        JOIN garagebooks.car c ON c.id = l.car_id AND c.kind IN ('BEV', 'PHEV')
        CROSS JOIN LATERAL generate_series(garagebooks.fbt_year(l.start_date), garagebooks.fbt_year(l.end_date)) y
        WHERE EXISTS (SELECT 1 FROM garagebooks.lease t WHERE t.car_id = l.car_id AND t.charging_reimbursed)
        GROUP BY l.car_id, y
        ON CONFLICT (car_id, fbt_year) DO NOTHING;
        UPDATE garagebooks.setting SET charging_method_migrated = true WHERE id = 1;
    END IF;
END $$;

-- Is this expense one paid personally because home charging is claimed per kilometre? A charging expense (never petrol,
-- which a plug-in hybrid still claims) on a day that a lease covers, in a per-kilometre FBT year.
CREATE OR REPLACE FUNCTION garagebooks.per_km_personal(p_expense bigint, tz text) RETURNS boolean
LANGUAGE sql STABLE
AS $fn$
    SELECT EXISTS (
        SELECT 1 FROM garagebooks.expense e
        JOIN garagebooks.category k ON k.id = e.category_id AND k.budget_pool = 'fuel_charging'
        JOIN garagebooks.car c ON c.id = e.car_id AND c.kind IN ('BEV', 'PHEV')
        JOIN garagebooks.lease l ON l.car_id = e.car_id
             AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN l.start_date AND l.end_date
        WHERE e.id = p_expense AND NOT k.has_litres AND e.litres IS NULL
          AND garagebooks.charging_method(e.car_id, garagebooks.fbt_year((e.occurred_at AT TIME ZONE tz)::date)) = 'per_km'
          AND NOT EXISTS (SELECT 1 FROM garagebooks.expense_claim x WHERE x.expense_id = e.id)
          AND NOT EXISTS (SELECT 1 FROM garagebooks.provider_claim x WHERE x.expense_id = e.id)
          AND NOT EXISTS (SELECT 1 FROM garagebooks.provider_transaction x
                          WHERE x.expense_id = e.id AND x.kind = 'direct_payment'))
$fn$;

-- The reimbursement again, for the years claimed by the kilometre. A plug-in hybrid is paid for its electric kilometres
-- only (PCG 2024/2): total km less the petrol kilometres (litres bought / hybrid-mode L per 100 km), worked out over the
-- FBT year and shared over its segments by distance. km and amount are NULL when something needed is unknown (no
-- consumption figure, no fill-up recorded, one without litres or after a missed one, more petrol km than km): never 0.
CREATE OR REPLACE FUNCTION garagebooks.home_charging_segments(tz text)
RETURNS TABLE (car_id smallint, lease_id integer, fbt_year integer, income_year integer, km numeric, amount numeric,
               tax_saved numeric)
LANGUAGE sql STABLE
AS $fn$
    WITH segment AS (
        SELECT l.car_id, l.id AS lease_id, c.kind, c.hybrid_l_per_100km AS per100,
               greatest(l.start_date, p.first_day) AS first_day,
               least(l.end_date, p.last_day, (now() AT TIME ZONE tz)::date) AS last_day
        FROM garagebooks.lease l
        JOIN garagebooks.car c ON c.id = l.car_id AND c.kind IN ('BEV', 'PHEV')
        CROSS JOIN LATERAL generate_series(extract(year FROM l.start_date)::int - 1,
                                           extract(year FROM l.end_date)::int) y
        CROSS JOIN LATERAL (VALUES (make_date(y, 4, 1), make_date(y, 6, 30)),
                                   (make_date(y, 7, 1), make_date(y + 1, 3, 31))) p(first_day, last_day)
        WHERE garagebooks.charging_method(l.car_id, garagebooks.fbt_year(p.first_day)) = 'per_km'),
    driven AS (
        SELECT s.*, garagebooks.fbt_year(s.first_day) AS year, d.km AS total_km, f.fills, f.litres, f.bad
        FROM segment s
        CROSS JOIN LATERAL (SELECT garagebooks.odometer_at(s.car_id::integer, s.first_day::timestamp AT TIME ZONE tz) AS a,
                                   garagebooks.odometer_at(s.car_id::integer, least((s.last_day + 1)::timestamp
                                                                                AT TIME ZONE tz, now())) AS b) o
        CROSS JOIN LATERAL (SELECT CASE WHEN o.b >= o.a THEN round((o.b - o.a)::numeric, 1) END AS km) d
        CROSS JOIN LATERAL (
            SELECT count(*) AS fills, COALESCE(sum(e.litres), 0) AS litres,
                   COALESCE(bool_or(e.litres IS NULL OR e.missed_fill), false) AS bad
            FROM garagebooks.expense e
            JOIN garagebooks.category k ON k.id = e.category_id AND k.budget_pool = 'fuel_charging'
            WHERE e.car_id = s.car_id AND (k.has_litres OR e.litres IS NOT NULL)
              AND (e.occurred_at AT TIME ZONE tz)::date BETWEEN s.first_day AND s.last_day) f
        WHERE s.first_day <= s.last_day),
    yearly AS (
        SELECT d.*, sum(d.total_km) OVER w AS year_km, count(*) OVER w - count(d.total_km) OVER w AS unknown,
               sum(d.fills) OVER w AS year_fills, sum(d.litres) OVER w AS year_litres, bool_or(d.bad) OVER w AS year_bad
        FROM driven d
        WINDOW w AS (PARTITION BY d.car_id, d.lease_id, d.year)),
    electric AS (
        SELECT y.*,
               CASE WHEN y.kind = 'BEV' THEN y.total_km
                    WHEN y.per100 IS NULL OR y.unknown > 0 OR y.year_fills = 0 OR y.year_bad OR y.year_km <= 0
                         OR y.year_km < y.year_litres * 100 / y.per100 THEN NULL
                    ELSE round(y.total_km * (y.year_km - y.year_litres * 100 / y.per100) / y.year_km, 1) END AS paid_km
        FROM yearly y)
    SELECT s.car_id, s.lease_id, s.year, garagebooks.income_year(s.first_day), s.paid_km,
           round(s.paid_km * rate.cents_per_km / 100, 2),
           round(round(s.paid_km * rate.cents_per_km / 100, 2)
                 * garagebooks.marginal_rate('employee', s.first_day) / 100, 2)
    FROM electric s
    LEFT JOIN LATERAL (SELECT r.cents_per_km FROM garagebooks.ev_charging_rate r
                       WHERE r.fbt_year <= s.year ORDER BY r.fbt_year DESC LIMIT 1) rate ON true
$fn$;

-- One row per car that declarations have been set up for. `selected`: it gets them now (the rest is kept when not).
-- found_*: the newest accepted form in its folder, as last looked.
CREATE TABLE IF NOT EXISTS garagebooks.declaration_car (
    car_id            smallint PRIMARY KEY REFERENCES garagebooks.car (id) ON DELETE CASCADE,
    selected          boolean NOT NULL DEFAULT true,
    folder_id         text,
    folder_path       text,
    previous_date     date,
    previous_odometer integer CHECK (previous_odometer >= 0),
    problem           text,
    problem_at        timestamptz,
    found_name        text,
    found_date        date,
    found_odometer    integer
);
-- The one car and folder of the single settings row move to its own row, once (car_id is emptied as they go).
INSERT INTO garagebooks.declaration_car (car_id, folder_id, folder_path, previous_date, previous_odometer)
SELECT car_id, folder_id, folder_path, previous_date, previous_odometer
FROM garagebooks.declaration_setting WHERE car_id IS NOT NULL
ON CONFLICT (car_id) DO NOTHING;
UPDATE garagebooks.declaration_setting SET car_id = NULL, folder_id = NULL, folder_path = NULL, previous_date = NULL,
       previous_odometer = NULL WHERE car_id IS NOT NULL;

-- One unfinished declaration for each car (it was one in all).
DROP INDEX IF EXISTS garagebooks.declaration_one_open_idx;
CREATE UNIQUE INDEX IF NOT EXISTS declaration_one_open_car_idx ON garagebooks.declaration (car_id)
    WHERE status IN ('prepared', 'uploaded', 'sending', 'failed');

-- Files that are declarations (in a declarations folder, or a PDF with the form's fields): never imported.
CREATE TABLE IF NOT EXISTS garagebooks.declaration_file (
    ref         text PRIMARY KEY,
    declaration boolean NOT NULL
);

-- Who the mailbox's and the sending sign-ins are (their addresses): a later sign-in that adds a permission, or renews
-- one, must be the same account.
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS mail_login text;
ALTER TABLE garagebooks.onedrive_account ADD COLUMN IF NOT EXISTS send_login text;
