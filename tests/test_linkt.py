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


CARS = [(1, date(2020, 1, 1), date(2024, 6, 30)), (2, date(2024, 7, 1), None)]


@pytest.mark.parametrize(("day", "car"), [
    (date(2022, 5, 5), 1), (date(2024, 6, 30), 1), (date(2024, 7, 1), 2), (date(2026, 3, 1), 2),
    (date(2019, 12, 31), None)], ids=["the first car", "its sale day", "the next car's purchase day", "the current car", "before any"])
def test_a_toll_belongs_to_the_car_owned_on_its_day(day, car):
    assert linkt.owner(day, CARS) == car


@pytest.mark.parametrize(("owned", "day", "car"), [
    ([(1, None, None)], date(2026, 1, 1), 1),
    ([(1, None, date(2024, 1, 1)), (2, date(2024, 2, 1), None)], date(2023, 6, 1), 1),
    ([(1, None, None), (2, date(2024, 2, 1), None)], date(2026, 1, 1), 2),
    ([(3, None, None), (4, None, None)], date(2026, 1, 1), 3)],
    ids=["no dates at all", "an old car, then a new one", "an undated car and a later one", "a tie goes to the first"])
def test_a_car_with_no_dates_is_owned_until_another_is_bought(owned, day, car):
    assert linkt.owner(day, owned) == car


def test_no_cars_owns_nothing():
    assert linkt.owner(date(2026, 1, 1), []) is None
