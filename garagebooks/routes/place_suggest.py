"""The addresses offered under a Location box as it is typed (static/suggest.js asks)."""

from flask import abort, jsonify, request

from .. import suggest
from .registry import Routes

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


@routes.get("/places/suggest")
def place_suggestions(ctx):
    text = request.args.get("q", "")
    if len(text) > suggest.MAX_CHARS:
        abort(400)
    return jsonify(suggestions=ctx.suggester.suggest(text))
