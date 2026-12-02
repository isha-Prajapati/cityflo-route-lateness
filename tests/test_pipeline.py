"""Checks against the extract and the approved verdict rules."""

import unittest
from pathlib import Path

import pandas as pd

from lateness.pipeline import (
    TripScore,
    available_pings,
    historical_departures,
    load_tables,
    score_morning,
)

DATA = Path(__file__).resolve().parents[1] / "data"
ASOF = "2026-06-17T07:45:00+05:30"


def _route(score, route_id):
    return next(row for row in score.routes if row.route_id == route_id)


def _trip(score, trip_id):
    return next(row for row in score.trips if row.trip_id == trip_id)


class AvailablePingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tables = load_tables(DATA)
        cls.available = available_pings(cls.tables["gps"], ASOF)

    def test_invalid_device_time_is_dropped(self):
        raw = self.tables["gps"]
        self.assertTrue(raw.loc[raw["ping_id"] == "P-0001797", "recorded_at"].isna().all())
        self.assertNotIn("P-0001797", set(self.available["ping_id"]))

    def test_duplicate_ping_id_rows_are_both_kept(self):
        raw_hits = self.tables["gps"].loc[self.tables["gps"]["ping_id"] == "P-0002821"]
        kept = self.available.loc[self.available["ping_id"] == "P-0002821"]
        self.assertEqual(len(raw_hits), 2)
        self.assertEqual(len(kept), 2)
        self.assertEqual(set(kept["vehicle_id"]), {"V-05", "V-11"})

    def test_future_received_pings_are_excluded_at_0745(self):
        cutoff = pd.Timestamp(ASOF).tz_convert("UTC")
        future = self.tables["gps"].loc[
            (self.tables["gps"]["vehicle_id"] == "V-04")
            & self.tables["gps"]["received_at"].notna()
            & (self.tables["gps"]["received_at"] > cutoff)
        ]
        self.assertGreater(len(future), 0)
        kept_ids = set(self.available.loc[self.available["vehicle_id"] == "V-04", "ping_id"])
        self.assertTrue(set(future["ping_id"]).isdisjoint(kept_ids))


class VerdictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.score = score_morning(DATA, ASOF)
        cls.peeked = score_morning(DATA, ASOF, require_received=False)

    def test_impossible_speed_fixes_are_not_used(self):
        trip = _trip(self.score, "TRIP_013")
        self.assertGreaterEqual(trip.dropped_speed, 3)
        self.assertNotEqual(trip.last_ping_id, "P-0003148")
        self.assertGreater(trip.along_km, 12.0)

    def test_operator_7_is_reported_and_excluded_from_the_route(self):
        excluded = _trip(self.score, "TRIP_019")
        self.assertEqual(excluded.operator_id, 7)
        self.assertFalse(excluded.in_scope)
        self.assertEqual(self.score.excluded_trips[0].trip_id, "TRIP_019")
        self.assertEqual(_route(self.score, 21).source_trip_id, "TRIP_018")
        self.assertEqual(_route(self.score, 21).verdict, "HOLD")

    def test_route_12_is_not_forced_to_zero(self):
        trip = _trip(self.score, "TRIP_015")
        self.assertGreaterEqual(trip.late_min, 8.0)
        self.assertTrue(_route(self.score, 12).verdict.startswith("PUSH_LATE"))
        self.assertNotIn(" 0 min", _route(self.score, 12).verdict)

    def test_stuck_and_stale_routes_call_the_driver(self):
        self.assertEqual(_route(self.score, 11).verdict, "CALL_DRIVER")
        self.assertLess(_trip(self.score, "TRIP_014").max_along_km, 0.30)
        self.assertEqual(_route(self.score, 14).verdict, "CALL_DRIVER")
        self.assertGreater(_trip(self.score, "TRIP_016").stale_min, 10.0)
        self.assertEqual(_route(self.score, 17).verdict, "CALL_DRIVER")
        self.assertGreater(_trip(self.score, "TRIP_017").stale_min, 10.0)

    def test_route_9_hold_uses_a_fresh_end_of_route_fix(self):
        trip = _trip(self.score, "TRIP_013")
        self.assertEqual(_route(self.score, 9).verdict, "HOLD")
        self.assertLess(trip.stale_min, 10.0)
        self.assertLess(trip.late_min, 8.0)

    def test_receive_clock_override_is_not_the_live_route_14_verdict(self):
        live = _trip(self.score, "TRIP_016")
        peeked = _trip(self.peeked, "TRIP_016")
        self.assertGreater(peeked.clean_pings, live.clean_pings)
        self.assertEqual(live.verdict, "CALL_DRIVER")
        self.assertNotEqual(peeked.verdict, live.verdict)
        self.assertLess(peeked.stale_min, 10.0)

    def test_asof_before_route_12_departure_does_not_push(self):
        early = score_morning(DATA, "2026-06-17T06:50:00+05:30")
        self.assertNotEqual(_route(early, 12).verdict.split()[0], "PUSH_LATE")

    def test_worry_order_puts_driver_calls_ahead_of_the_push(self):
        order = self.score.worry_order
        self.assertLess(order.index(11), order.index(12))
        self.assertLess(order.index(14), order.index(12))
        self.assertLess(order.index(17), order.index(12))
        self.assertLess(order.index(12), order.index(9))
        self.assertLess(order.index(12), order.index(21))


class HistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = historical_departures(DATA)

    def _row(self, trip_id):
        return self.history.loc[self.history["trip_id"] == trip_id].iloc[0]

    def test_route_11_completed_monday_and_tuesday_and_not_wednesday(self):
        self.assertGreater(self._row("TRIP_002").max_along_km, 15)
        self.assertGreater(self._row("TRIP_008").max_along_km, 15)
        self.assertLess(self._row("TRIP_014").max_along_km, 0.30)
        self.assertTrue(pd.isna(self._row("TRIP_014").depart_delay_min))

    def test_route_12_departure_delay_jumps_on_wednesday(self):
        self.assertLess(self._row("TRIP_003").depart_delay_min, 5)
        self.assertLess(self._row("TRIP_009").depart_delay_min, 5)
        self.assertGreater(self._row("TRIP_015").depart_delay_min, 10)


class SeverityTests(unittest.TestCase):
    def test_call_driver_outranks_a_push_on_the_same_route(self):
        from lateness.pipeline import aggregate_routes

        hold = _sample("TRIP_A", 21, "HOLD", late=1.0, along=3.0)
        call = _sample("TRIP_B", 21, "CALL_DRIVER", late=1.0, along=1.0, stale=20.0)
        routes, _order = aggregate_routes([hold, call])
        self.assertEqual(routes[0].verdict, "CALL_DRIVER")
        self.assertEqual(routes[0].source_trip_id, "TRIP_B")


def _sample(trip_id, route_id, verdict, late, along, stale=0.2) -> TripScore:
    return TripScore(
        trip_id=trip_id,
        route_id=route_id,
        route_name="Ghatkopar → BKC",
        vehicle_id="V-TEST",
        operator_id=5,
        in_scope=True,
        exclusion_reason=None,
        scheduled_start="2026-06-17T07:20:00+05:30",
        scheduled_end="2026-06-17T08:00:00+05:30",
        available_pings=10,
        clean_pings=10,
        dropped_speed=0,
        dropped_off_route=0,
        last_ping_id="P-TEST",
        last_recorded_at="2026-06-17T07:44:00+05:30",
        along_km=along,
        route_km=4.8,
        progress_fraction=along / 4.8,
        max_along_km=along,
        late_min=late,
        stale_min=stale,
        verdict=verdict,
        reason="synthetic",
    )


if __name__ == "__main__":
    unittest.main()
