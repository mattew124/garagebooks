"""Tesla (tesla.py): the page, signing in and out, and the jobs that bring in charging invoices and service history."""

import hmac
import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from flask import make_response, redirect, render_template, request, url_for

from .. import db, docinfo, jobs, storage, tesla, validation
from ..constants import TOKEN_MARGIN_SECONDS
from .common import or_404
from .expenses import upload_invoice
from .onedrive_routes import SIGN_IN_MINUTES
from .registry import Routes
from .stores import upload_ready

log = logging.getLogger("garagebooks.app")

routes = Routes()

COOKIE = "tesla_sign_in"


def register(app, ctx):
    routes.install(app, ctx)


# ---- what the scheduled jobs use ----------------------------------------------------------------------------

def access_token(ctx):
    """-> (access token, region). Spends the stored refresh token (Tesla's are single use) and keeps the one
    handed back; the access token is reused until shortly before it expires. A sign-in Tesla refuses is
    noted (signin_lost_at) and raised."""
    mine, lost = ctx.kept["tesla"], None
    with ctx.connect() as conn:
        account = db.tesla_account(conn, lock=True)
        if not account or not account["refresh_token"]:
            mine.clear()
            raise tesla.NotConnected()
        if mine.get("key") == account["refresh_token"] and mine["until"] > time.monotonic():
            return mine["token"], account["region"]
        try:
            tokens = ctx.fleet.refresh(account["client_id"], ctx.fleet.decrypt(account["refresh_token"]))
        except tesla.SignInExpired as exc:
            lost = exc
        else:
            stored = ctx.fleet.encrypt(tokens["refresh_token"]) if tokens.get("refresh_token") else account["refresh_token"]
            db.save_tesla_account(conn, refresh_token=stored, signin_lost_at=None)
    if lost is not None:
        mine.clear()
        with ctx.connect() as conn:
            conn.execute("UPDATE garagebooks.tesla_account SET signin_lost_at = COALESCE(signin_lost_at, now())")
        raise lost
    mine.clear()
    lifetime = tokens.get("expires_in", 0) - TOKEN_MARGIN_SECONDS
    if lifetime > 0:
        mine.update(key=stored, token=tokens["access_token"], until=time.monotonic() + lifetime)
    return tokens["access_token"], account["region"]


def keep_invoice(ctx, car_id, when, vendor, amount, pdf):
    """Keep a Tesla invoice in the car's invoice folder, as an uploaded one is. -> (ref_field, ref), or None
    when the car has no folder ready (the expense is still made, without the file)."""
    if not upload_ready(ctx, car_id):
        return None
    with ctx.connect() as conn:
        category = tesla._charging_category(conn)
    store, ref = upload_invoice(ctx, {"car_id": car_id, "category_id": category, "occurred_at": when,
                                      "vendor": vendor, "amount": amount or Decimal(0)}, pdf)
    return store.ref_field, ref


def match_vehicles(conn, ctx, region, token, found, ask_tesla=True):
    """Match the account's vehicles to cars by VIN -> (cars linked, notes). That is a convenience: when Tesla refuses it
    (a 412, say) the sync still runs and the note says what was refused. A lost sign-in still stops everything."""
    try:
        return tesla.link_vehicles(conn, ctx.fleet if ask_tesla else None, region, token, found)
    except (tesla.SignInExpired, tesla.NotConnected):
        raise
    except tesla.TeslaError as exc:
        log.warning("Tesla vehicle matching failed: %s", exc)
        return 0, [f"couldn't match vehicles by VIN: {exc.user_message}"]


def job(ctx, what):
    """The scheduled job that syncs `what` ("charging" or "service"), as a function of a connection."""
    def run(conn):
        if ctx.fleet is None or not (db.tesla_account(conn) or {}).get("refresh_token"):
            return "no Tesla connected"
        try:
            token, region = access_token(ctx)
            found = ctx.teslamate(conn)
            linked, notes = match_vehicles(conn, ctx, region, token, found, ask_tesla=what == "charging")
            if what == "charging":
                said = tesla.sync_charging(conn, ctx.fleet, region, token, lambda *a: keep_invoice(ctx, *a),
                                           found, db.tesla_account(conn)["write_cost"], locate=ctx.stations.find_place)
            else:
                said = tesla.sync_service(conn, ctx.fleet, region, token, found)
            extra = ([f"{linked} cars matched by VIN"] if linked else []) + notes
            return "; ".join([said, *extra])
        except (tesla.TeslaError, storage.StorageError) as exc:
            raise jobs.JobError(exc.user_message) from None
    return run


# ---- the page --------------------------------------------------------------------------------------------------

def need_tesla(ctx):
    or_404(ctx.fleet)


def render_tesla(ctx, errors=None, status=200, notice=None):
    with ctx.connect() as conn:
        account = db.tesla_account(conn)
        cars = db.cars(conn)
        counts = conn.execute(
            "SELECT (SELECT count(*) FROM garagebooks.tesla_charge) AS charges,"
            " (SELECT count(*) FROM garagebooks.tesla_charge WHERE teslamate_charge_id IS NOT NULL) AS costs,"
            " (SELECT count(*) FROM garagebooks.tesla_charge WHERE corrected_at IS NOT NULL) AS corrected,"
            " (SELECT count(*) FROM garagebooks.tesla_service_visit) AS visits").fetchone()
        counts["unchecked"] = tesla.unchecked_charges(conn)
        vins = conn.execute("SELECT count(*) AS n FROM garagebooks.car WHERE btrim(coalesce(vin, '')) <> ''").fetchone()["n"]
        job_rows = {j["name"]: j for j in ctx.scheduler.status(conn) if j["name"].startswith("tesla_")}
    return render_template("tesla.html", enabled=ctx.fleet is not None, account=account, connected=bool(account and account["refresh_token"]),
                           errors=errors or {}, notice=notice, counts=counts, vins=vins, cars=cars, jobs_=job_rows,
                           regions=tesla.REGIONS, callback_url=url_for("tesla_callback", _external=True), key_path=tesla.KEY_PATH,
                           suggested_domain=(request.host or "").split(":")[0].lower(),
                           msg=request.args.get("msg")), status


@routes.get("/tesla")
def tesla_page(ctx):
    return render_tesla(ctx)


@routes.post("/tesla/credentials")
def tesla_credentials(ctx):
    need_tesla(ctx)
    errors = {}
    try:
        client_id = validation.parse_tesla_client_id(request.form.get("client_id"))
    except ValueError as exc:
        errors["client_id"] = str(exc)
    region = request.form.get("region", "NA")
    if region not in tesla.REGIONS:
        errors["region"] = "Choose NA or EU."
    secret = (request.form.get("client_secret") or "").strip()
    if not secret:
        errors["client_secret"] = "Paste the app's client secret."
    if errors:
        return render_tesla(ctx, errors, 400)
    with ctx.connect() as conn:
        db.save_tesla_account(conn, client_id=client_id, client_secret=ctx.fleet.encrypt(secret), region=region,
                              refresh_token=None, auth_state=None, auth_expires_at=None, signin_lost_at=None)
    ctx.kept["tesla"].clear()
    return redirect(url_for("tesla_page", msg="credentials"), 303)


@routes.post("/tesla/register")
def tesla_register(ctx):
    """Step 2: register the app with Tesla in the account's region. Tesla then fetches the public key from the
    domain, which the owner serves (docs/tesla.md); each app must do this once per region."""
    need_tesla(ctx)
    try:
        domain = validation.parse_tesla_domain(request.form.get("domain"))
    except ValueError as exc:
        return render_tesla(ctx, {"domain": str(exc)}, 400)
    with ctx.connect() as conn:
        account = db.tesla_account(conn)
    if not account or not account["client_id"] or not account["client_secret"]:
        return redirect(url_for("tesla_page"), 303)
    try:
        token = ctx.fleet.partner_token(account["client_id"], ctx.fleet.decrypt(account["client_secret"]), account["region"])
        name = ctx.fleet.register(account["region"], token, domain)
    except tesla.TeslaError as exc:
        ctx.log.warning("Tesla registration failed: %s", exc)
        with ctx.connect() as conn:
            db.save_tesla_account(conn, domain=domain, registered_at=None)
        return render_tesla(ctx, status=400, notice=exc.user_message)
    with ctx.connect() as conn:
        db.save_tesla_account(conn, domain=domain, registered_at=datetime.now(timezone.utc))
    ctx.log.info("Tesla app registered for %s as %s", domain, docinfo.quote(name))
    return redirect(url_for("tesla_page", msg="registered"), 303)


@routes.post("/tesla/settings")
def tesla_settings(ctx):
    need_tesla(ctx)
    with ctx.connect() as conn:
        db.save_tesla_account(conn, write_cost=bool(request.form.get("write_cost")))
    return redirect(url_for("tesla_page", msg="saved"), 303)


@routes.post("/tesla/connect")
def tesla_connect(ctx):
    need_tesla(ctx)
    with ctx.connect() as conn:
        account = db.tesla_account(conn)
    if not account or not account["client_id"]:
        return redirect(url_for("tesla_page"), 303)
    state = ctx.fleet.new_state()
    with ctx.connect() as conn:
        db.save_tesla_account(conn, auth_state=ctx.fleet.encrypt(state),
                              auth_expires_at=datetime.now(timezone.utc) + timedelta(minutes=SIGN_IN_MINUTES))
    resp = make_response(render_template(
        "tesla_connecting.html", sign_in_url=ctx.fleet.authorize_url(account["client_id"], url_for("tesla_callback", _external=True), state)))
    resp.set_cookie(COOKIE, state, max_age=SIGN_IN_MINUTES * 60, httponly=True, samesite="Lax",
                    secure=request.is_secure, path=request.script_root or "/")
    return resp


def _sign_in_is_ours(ctx, account, state):
    """Did this browser start the sign-in that has just come back, and is it still within its time?"""
    try:
        pending = account and account["auth_state"] and ctx.fleet.decrypt(account["auth_state"])
    except tesla.SignInExpired:
        pending = None
    return bool(pending and account["auth_expires_at"] >= datetime.now(timezone.utc)
                and hmac.compare_digest(pending, state) and hmac.compare_digest(request.cookies.get(COOKIE, ""), state))


@routes.get("/tesla/callback")
def tesla_callback(ctx):
    need_tesla(ctx)
    with ctx.connect() as conn:
        account = db.tesla_account(conn)
    if not _sign_in_is_ours(ctx, account, request.args.get("state", "")):
        return render_tesla(ctx, status=400, notice=("This sign-in wasn't started from this browser, or took longer than "
                                                     f"{SIGN_IN_MINUTES} minutes. Press Connect Tesla to try again."))
    with ctx.connect() as conn:
        db.save_tesla_account(conn, auth_state=None, auth_expires_at=None)
    if request.args.get("error"):
        ctx.log.warning("Tesla didn't connect: %s", docinfo.quote(request.args["error"]))
        return render_tesla(ctx, status=400, notice="Tesla didn't connect: " + (request.args.get("error_description") or request.args["error"]))
    try:
        tokens = ctx.fleet.redeem_code(account["client_id"], ctx.fleet.decrypt(account["client_secret"]), request.args.get("code", ""),
                                       url_for("tesla_callback", _external=True), account["region"])
    except tesla.TeslaError as exc:
        ctx.log.warning("Tesla sign-in failed: %s", exc)
        return render_tesla(ctx, status=400, notice=exc.user_message)
    if not tokens.get("refresh_token"):
        return render_tesla(ctx, status=400, notice="Tesla gave no refresh token: the app needs the offline_access scope.")
    with ctx.connect() as conn:
        db.save_tesla_account(conn, refresh_token=ctx.fleet.encrypt(tokens["refresh_token"]), signin_lost_at=None)
    ctx.kept["tesla"].clear()
    ctx.log.info("Tesla connected")
    resp = redirect(url_for("tesla_page", msg="connected"), 303)
    resp.delete_cookie(COOKIE, path=request.script_root or "/")
    return resp


@routes.post("/tesla/disconnect")
def tesla_disconnect(ctx):
    need_tesla(ctx)
    with ctx.connect() as conn:
        db.save_tesla_account(conn, refresh_token=None, signin_lost_at=None)
    ctx.kept["tesla"].clear()
    ctx.log.info("Tesla disconnected")
    return redirect(url_for("tesla_page", msg="disconnected"), 303)


@routes.post("/tesla/check")
def tesla_check_now(ctx):
    """Check the charges brought in before the sync read their invoice's GST-inclusive total, once, when asked."""
    need_tesla(ctx)
    try:
        with ctx.connect() as conn:
            token, region = access_token(ctx)
            corrected, agreed = tesla.check_charges(conn, ctx.fleet, region, token, ctx.teslamate(conn),
                                                    db.tesla_account(conn)["write_cost"], locate=ctx.stations.find_place)
    except (tesla.TeslaError, storage.StorageError) as exc:
        return render_tesla(ctx, status=502, notice=exc.user_message)
    said = f"Checked {corrected + agreed} charges against their invoices: {corrected} corrected, {agreed} already right."
    ctx.log.info("Tesla invoice check: %s", said)
    return render_tesla(ctx, notice=said)


@routes.post("/tesla/sync")
def tesla_sync_now(ctx):
    """Run both Tesla jobs now, rather than at their next turn."""
    need_tesla(ctx)
    said = []
    for what in ("charging", "service"):
        try:
            with ctx.connect() as conn:
                said.append(job(ctx, what)(conn))
        except jobs.JobError as exc:
            said.append(str(exc))
    ctx.log.info("Tesla sync: %s", "; ".join(said))
    return render_tesla(ctx, notice="; ".join(said))
