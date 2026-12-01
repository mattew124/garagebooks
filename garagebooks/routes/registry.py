"""Collects a module's routes and hooks as it is imported, and puts them on the app when it is built.

Routes are registered straight on the app (not on blueprints) so every endpoint keeps its plain name, which the
templates give to `url_for`. A view that takes the application context as its first argument, named `ctx`, is
handed it when it is registered; a view that does not need it is registered as it is.
"""

import functools
import inspect

METHODS = ("GET", "POST")


def wants_context(view):
    params = list(inspect.signature(view).parameters)
    return bool(params) and params[0] == "ctx"


def bind(view, *fixed):
    """`view` with the application context (and any other fixed arguments) given first."""
    @functools.wraps(view)
    def bound(*a, **kw):
        return view(*fixed, *a, **kw)
    return bound


class Routes:
    def __init__(self):
        self.rules = []     # (rule, options, view)
        self.hooks = []     # (name of the app's decorator, view)

    def route(self, rule, **options):
        def add(view):
            self.rules.append((rule, options, view))
            return view
        return add

    def get(self, rule, **options):
        return self.route(rule, methods=["GET"], **options)

    def post(self, rule, **options):
        return self.route(rule, methods=["POST"], **options)

    def context_processor(self, view):
        self.hooks.append(("context_processor", view))
        return view

    def install(self, app, ctx):
        for rule, options, view in self.rules:
            endpoint = options.get("endpoint") or view.__name__
            options = {k: v for k, v in options.items() if k != "endpoint"}
            app.add_url_rule(rule, endpoint, bind(view, ctx) if wants_context(view) else view, **options)
        for hook, view in self.hooks:
            getattr(app, hook)(bind(view, ctx) if wants_context(view) else view)


class KindRoutes(Routes):
    """Routes that exist once for each place invoices come from (OneDrive, the server's folder, the mailbox).
    The rule and endpoint carry `{kind}`; a view takes `kind` after `ctx`. `only` and `skip` name the kinds
    that do or don't get a route."""

    def route(self, rule, only=None, skip=(), **options):
        def add(view):
            self.rules.append((rule, dict(options, only=only, skip=skip), view))
            return view
        return add

    def install(self, app, ctx, kinds):
        for rule, options, view in self.rules:
            options = dict(options)
            only, skip = options.pop("only"), options.pop("skip")
            endpoint = options.pop("endpoint", None) or view.__name__
            for kind in kinds:
                if (only and kind not in only) or kind in skip:
                    continue
                parameters = list(inspect.signature(view).parameters)
                fixed = [ctx, kind] if parameters[:2] == ["ctx", "kind"] else [kind]
                app.add_url_rule(rule.format(kind=kind), endpoint.format(kind=kind),
                                 bind(view, *fixed), **options)
