"""Provider icons and the health check."""

from pathlib import Path

from flask import abort, make_response

from .. import icons
from .registry import Routes


routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


@routes.get("/provider-icon/<name>")
def provider_icon(ctx, name):
    """Another product's logo (the storage provider's, Grafana's): fetched once from its public source
    and kept (see icons.py), or the bundled drawing when that isn't possible. Browsers may keep it,
    unlike the pages. The storage provider's is only served when there is one."""
    source = icons.SOURCES.get(name)
    if source is None or (source["storage"] and ctx.drive is None):
        abort(404)
    fetched = ctx.icon_cache.get(name)
    body = fetched or (Path(ctx.app.static_folder) / f"provider-{name}.svg").read_bytes()
    resp = make_response(body)
    resp.mimetype = "image/svg+xml"
    # The bundled drawing is a stand-in: look again soon, so the real one shows once it can be fetched.
    resp.headers["Cache-Control"] = "public, max-age=86400" if fetched else "public, max-age=300"
    return resp


@routes.get("/healthz")
def healthz(ctx):
    """The container's health check. With INVOICES_REQUIRED=1, an invoice folder that can't be used
    (the NAS went away, say) makes the container unhealthy, with the reason."""
    if ctx.local is not None and ctx.invoices_required:
        try:
            problem = ctx.local.problem()
        except Exception:      # noqa: BLE001 - the database is down: nothing to say about the folder
            problem = None
        if problem:
            ctx.log.warning("health check: invoice folder can't be used: %s", problem)
            resp = make_response(f"invoice folder can't be used: {problem}\n", 503)
            resp.mimetype = "text/plain"
            return resp
    return "ok\n"
