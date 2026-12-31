"""Declarations for several cars, by FBT year: when one is due, what it carries on from and what is left alone."""

from datetime import date, datetime, time, timedelta

import pytest

from garagebooks import declarations
from tests.test_declarations import (BRISBANE, NOW, attachments, client, configure, graph,  # noqa: F401
                                     reading, ready, states, values)


@pytest.mark.parametrize(("at", "sends"), [
    pytest.param(datetime(2026, 5, 14, 23, 49), False, id="due-date-before-the-time"),
    pytest.param(datetime(2026, 5, 15, 23, 49), False, id="a-minute-early"),
    pytest.param(datetime(2026, 5, 15, 23, 50), True, id="at-the-moment"),
    pytest.param(datetime(2026, 5, 16, 0, 10), True, id="next-morning"),
    pytest.param(datetime(2026, 5, 20, 10, 0), True, id="days-later"),
])
def test_due_is_a_moment_not_a_time_of_day(ready, admin, graph, monkeypatch, at, sends):
    configure(admin, send_after=time(23, 50))          # due 15 May (1 May + 14 days) at 23:50
    reading(admin, date(2026, 5, 14), 10_400)
    monkeypatch.setattr(declarations, "now_here", lambda _ctx: at.replace(tzinfo=BRISBANE))
    declarations.scheduled(ready)
    assert len(graph.sent) == (1 if sends else 0)
