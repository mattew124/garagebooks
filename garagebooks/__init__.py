"""GarageBooks: a small web UI for recording what the car costs to own.

Data lives in the `garagebooks` schema, in TeslaMate's database where there is a TeslaMate;
the Grafana dashboard in grafana/ turns it (plus TeslaMate's own charging costs, when it has
them) into total cost of ownership. TeslaMate is optional: see sources.py.

`create_app` only wires things together: wiring.py and schedule.py set up the services and the scheduled jobs,
and each module of routes/ registers one area's pages.
"""

import os

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from . import logs, notify, schedule, validation, wiring
from .routes import register_all
from .routes.context import Context


class PrefixMiddleware:
    """Serve under BASE_PATH (e.g. /garagebooks) without the proxy stripping it.
    /healthz stays reachable unprefixed for the container healthcheck."""

    def __init__(self, wsgi, prefix):
        self.wsgi, self.prefix = wsgi, prefix.rstrip("/")

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if not self.prefix or path == "/healthz":
            return self.wsgi(environ, start_response)
        if path == self.prefix or path.startswith(self.prefix + "/"):
            environ["SCRIPT_NAME"] = self.prefix
            environ["PATH_INFO"] = path[len(self.prefix):] or "/"
            return self.wsgi(environ, start_response)
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Not found\n"]


def create_app(connect=None, onedrive_transport=None, release_fetch=None, icon_fetch=None, background_jobs=True,
               notify_send=None, ato_fetch=None, tesla_transport=None, llm_transport=None):
    """`connect` is injectable so tests can hand in a connection to a scratch DB,
    `onedrive_transport` so they can stand in for Microsoft, `release_fetch` for GitHub, `icon_fetch` for the provider icon's source, `notify_send` for the notification
    service (notify.send's signature) `ato_fetch` for the ATO's pages (ato.get's signature) `tesla_transport` for Tesla's Fleet API (tesla.http's signature) and `llm_transport` for Gemini (llm.http's).
    `background_jobs=False` is for the worker (`python -m garagebooks worker`), which runs the scheduled jobs itself."""
    app = Flask(__name__)
    logs.configure(app.logger, os.environ.get("LOG_LEVEL"))
    ctx = Context(app=app, log=app.logger, tz=os.environ.get("APP_TZ", "UTC"),
                  # this worker's access tokens, per sign-in: {"key": the stored refresh token it came with, "token", "until"}
                  kept={"drive": {}, "mail": {}, "send": {}, "tesla": {}},
                  send_notice=notify_send or notify.send)
    real_start = connect is None      # not a test handing in its own database
    ctx.connect = wiring.open_database(app, connect, ctx.tz)
    wiring.start_teslamate(ctx)
    ctx.refresh_dashboard = wiring.make_dashboard_refresher(ctx)
    ctx.refresh_dashboard()
    # Room for the largest PDF plus the rest of the form.
    app.config["MAX_CONTENT_LENGTH"] = validation.MAX_PDF_BYTES + 1024 * 1024
    wiring.setup_onedrive(ctx, onedrive_transport)
    wiring.setup_tesla(ctx, tesla_transport)
    wiring.setup_llm(ctx, llm_transport)
    if real_start:                # a test handing in its own connection has nothing saved to move
        wiring.upgrade_secrets(ctx)
    wiring.setup_local_folder(ctx)
    wiring.setup_services(ctx, release_fetch, icon_fetch)
    base_path = os.environ.get("BASE_PATH", "")
    if base_path:
        app.wsgi_app = PrefixMiddleware(app.wsgi_app, base_path)
    # The proxy's scheme and host, so the OneDrive callback address is the
    # public one. The app is only reachable through the proxy (or on loopback).
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=1, x_host=1)
    ctx.log.info("started: version=%s tz=%s base_path=%s onedrive=%s invoice_folder=%s update_check=%s claims=%s",
                 ctx.version or "dev", ctx.tz, base_path or "/", "on" if ctx.drive else "off",
                 "on" if ctx.local else "off", "on" if ctx.update_check.active else "off",
                 "on" if ctx.connector else "off")
    ctx.update_check.status()    # starts the first check now, so the footer knows by the first page
    schedule.schedule_jobs(ctx, background_jobs, real_start, ato_fetch)
    wiring.add_template_helpers(ctx)
    wiring.add_static_versions(app)
    wiring.add_template_context(ctx)
    wiring.add_request_hooks(ctx)
    register_all(app, ctx)
    return app
