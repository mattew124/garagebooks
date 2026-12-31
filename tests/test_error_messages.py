"""The JSON routes answer a refusal with the message written for the user, and never with the text of an error a
library (or a bug) raised."""

import io

import pytest

from garagebooks import validation

from tests.test_app import ORIGIN, client  # noqa: F401 - the fixture

INTERNAL = "internal detail from /srv/garagebooks"


def _raise(*args, **kwargs):
    raise ValueError(INTERNAL)


@pytest.mark.parametrize("function,call", [
    pytest.param("parse_local_datetime", lambda c: c.get("/api/odometer?car_id=1&date=2026-01-10&time=09:00"),
                 id="odometer"),
    pytest.param("parse_local_datetime", lambda c: c.get("/api/duplicates?car_id=1&date=2026-01-10&time=09:00&amount=5"),
                 id="duplicates"),
    pytest.param("parse_invoice_upload", lambda c: c.post(
        "/api/prefill", data={"invoice_file": (io.BytesIO(b"%PDF-1.4"), "a.pdf")}, headers=ORIGIN), id="prefill"),
    pytest.param("parse_invoice_pdf", lambda c: c.post(
        "/api/lease-prefill", data={"form_file": (io.BytesIO(b"%PDF-1.4"), "a.pdf")}, headers=ORIGIN), id="lease prefill"),
    pytest.param("parse_service_item_name", lambda c: c.post("/api/service-items", json={"name": "x"}, headers=ORIGIN),
                 id="service item"),
])
def test_an_unexpected_errors_text_is_never_sent_to_the_browser(client, monkeypatch, function, call):  # noqa: F811
    client.application.testing = False                       # answer with a 500 page, as in production
    monkeypatch.setattr(validation, function, _raise)
    response = call(client)
    assert response.status_code == 500
    assert INTERNAL not in response.get_data(as_text=True)
