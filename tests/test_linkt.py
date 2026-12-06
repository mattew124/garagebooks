"""Reading a Linkt account history CSV (garagebooks/linkt.py): which rows are costs, their signs, and what is left out.

The fixture is invented; it copies only the layout of a real export.
"""

from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from garagebooks import linkt

FIXTURES = Path(__file__).parent / "fixtures"


def load(name="linkt-history.csv"):
    return linkt.parse((FIXTURES / name).read_bytes())


def by_label(label):
    return next(r for r in load().records if r.label == label)


def test_trips_and_adjustments_are_the_costs_and_everything_else_is_counted_as_left_out():
    export = load()
    assert len(export.records) == 8      # 6 trips, a surcharge and a credit
    assert dict(export.left_out) == {"Payments": 2, "Account status": 1, "unreadable": 1}


def test_a_charge_is_a_positive_cost_and_a_credit_a_negative_one():
    assert by_label("Northgate West").amount == Decimal("3.75")
    assert by_label("VISA Surcharge").amount == Decimal("0.10")
    assert by_label("Video Matching Fee - Credit").amount == Decimal("-1.50")


def test_the_road_is_the_vendor_and_the_gantry_is_what_the_row_says():
    trip = by_label("Northgate West")
    assert (trip.vendor, trip.date, trip.time) == ("Example Motorway", date(2026, 3, 18), time(17, 5))
    assert trip.kind == "trip" and "Northgate West" in trip.notes


def test_a_fee_is_linkts_own():
    fee = by_label("VISA Surcharge")
    assert (fee.vendor, fee.kind) == ("Linkt", "fee")


def test_a_trip_over_several_gantries_says_when_it_ended_and_a_plate_is_named():
    trip = by_label("M7 North Motorway to South Motorway")
    assert "ended 12:19" in trip.notes and "plate ABC123" in trip.notes
    assert "tag" not in trip.notes


def test_the_tag_is_in_the_notes_so_a_swapped_tag_can_be_told_apart():
    assert "tag 10000000001" in by_label("Tunnel East").notes


@pytest.mark.parametrize("data", [b"", b"just some text", b'"Start Date","Type"\n"1/1/2026","Trips"\n',
                                  b"Vehicles\nName\nExample\n"], ids=["empty", "text", "short header", "acar"])
def test_a_file_that_is_not_a_history_is_refused(data):
    with pytest.raises(linkt.NotAnExport):
        linkt.parse(data)


def test_a_byte_order_mark_and_a_utf16_file_are_read():
    text = (FIXTURES / "linkt-history.csv").read_text()
    assert len(linkt.parse(("﻿" + text).encode("utf-8")).records) == 8
    assert len(linkt.parse(text.encode("utf-16")).records) == 8


CARS = [(1, date(2020, 1, 1), date(2024, 6, 30)), (2, date(2024, 7, 1), None), (3, None, None)]


@pytest.mark.parametrize(("day", "cars"), [
    (date(2022, 5, 5), [1, 3]), (date(2024, 6, 30), [1, 3]), (date(2024, 7, 1), [2, 3]), (date(2019, 12, 31), [3])],
    ids=["the first car and an undated one", "its sale day", "the next car's purchase day", "only the undated one"])
def test_the_cars_owned_on_a_day(day, cars):
    assert linkt.owned_on(day, CARS) == cars


@pytest.mark.parametrize(("ids", "candidates", "known", "car"), [
    ((), [4], {}, 4),
    (("tag:1",), [1, 2], {}, None),
    (("tag:1",), [1, 2], {"tag:1": {2}}, 2),
    (("tag:1",), [1, 2], {"tag:1": {9}}, None),
    (("tag:1",), [1, 2], {"tag:1": {1, 2}}, None),
    (("tag:1", "plate:ABC123"), [1, 2], {"tag:1": {1}, "plate:ABC123": {2}}, None),
    (("plate:XYZ789",), [1, 2], {"plate:ABC123": {1}, "plate:XYZ789": {1}}, 1),
    (("tag:1",), [], {"tag:1": {1}}, None),
], ids=["only one car", "two and nothing known", "the tag was confirmed", "confirmed as a car not owned then",
        "the tag has been both", "tag and plate disagree", "a changed plate is learnt as well", "no car owned"])
def test_which_car_a_row_is(ids, candidates, known, car):
    assert linkt.car_for(ids, candidates, known) == car


def test_a_row_carries_its_tag_or_plate():
    assert by_label("Tunnel East").identifiers == ("tag:10000000001",)
    assert by_label("M7 North Motorway to South Motorway").identifiers == ("plate:ABC123",)
    assert by_label("VISA Surcharge").identifiers == ()
