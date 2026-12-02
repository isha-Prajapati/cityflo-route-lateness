"""Decision record filled from a scored morning. Numbers come from the pipeline."""

from __future__ import annotations

from pathlib import Path

from lateness.pipeline import MorningScore, TripScore, score_morning


def _trip(score: MorningScore, trip_id: str) -> TripScore:
    for trip in score.trips:
        if trip.trip_id == trip_id:
            return trip
    raise KeyError(trip_id)


def _route(score: MorningScore, route_id: int):
    for route in score.routes:
        if route.route_id == route_id:
            return route
    raise KeyError(route_id)


def write_decision_record(data_dir: str | Path, output_dir: str | Path, live: MorningScore) -> Path:
    """Write the standup memo. The receive-clock override is a flip test, not the verdict."""
    peeked = score_morning(data_dir, live.asof, require_received=False)
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "DECISION_RECORD.md"
    path.write_text(_render(live, peeked), encoding="utf-8")
    return path


def _render(live: MorningScore, peeked: MorningScore) -> str:
    def line(route_id: int) -> str:
        row = _route(live, route_id)
        return f"| {route_id} | {row.route_name} | {row.verdict} | {row.note} |"

    order = " → ".join(
        f"{route_id} ({_route(live, route_id).verdict})" for route_id in live.worry_order
    )
    excluded = live.excluded_trips
    excluded_block = "\n".join(
        (
            f"- `{trip.trip_id}` {trip.vehicle_id} on route {trip.route_id}: "
            f"pipeline would have said `{trip.verdict}` "
            f"(late {trip.late_min} min, last ping {trip.last_ping_id}). "
            f"{trip.exclusion_reason}."
        )
        for trip in excluded
    ) or "- None."

    sections = [
        "# Decision record",
        "",
        f"As-of used for every verdict below: `{live.asof}`.",
        "Pings with `received_at` after that instant are excluded from the verdict.",
        "A second run that ignores the receive clock is quoted only as a flip test.",
        "",
        "## Verdict table",
        "",
        "| route | name | verdict | note |",
        "|---|---|---|---|",
        *[line(route_id) for route_id in sorted(_route(live, route_id).route_id for route_id in live.worry_order)],
        "",
        f"Worry order: {order}.",
        "",
        "Excluded trips, reported and not used in the route score:",
        "",
        excluded_block,
        "",
        "## Late",
        "",
        _call_late(),
        "",
        "## Receive clock",
        "",
        _call_receive(live, peeked),
        "",
        "## Junk fixes",
        "",
        _call_junk(live),
        "",
        "## Operator 7",
        "",
        _call_operator(live),
        "",
        "## Route 12 contractual zero",
        "",
        _call_route_12(live),
        "",
        "## One row per route",
        "",
        _call_severity(),
        "",
        "## Route calls",
        "",
        _call_route_11(live, peeked),
        "",
        _call_route_14(live, peeked),
        "",
        _call_route_17(live, peeked),
        "",
        _call_route_12_action(live),
        "",
        _call_holds(live),
        "",
        "## Worry order",
        "",
        _call_worry(live),
        "",
    ]
    return "\n".join(sections)


def _call_late() -> str:
    return "\n".join(
        [
            "- **Rule.** Late minutes = (timetable fraction elapsed at the last clean fix − distance fraction along the stop polyline) × scheduled runtime. A fix is clean when speed is at most 90 km/h and the point is within 0.5 km of the polyline. `PUSH_LATE n` fires only when that number is at least 8 and the fix is fresh; `n` is rounded half up. Still within 0.30 km of the origin 10 minutes after departure is `CALL_DRIVER`. A fix older than 10 minutes, before 95% of the route, and before scheduled end, is `CALL_DRIVER`.",
            "- **Where it breaks.** A bus that is 7.9 minutes behind stays `HOLD`, and a 9-minute-old fix can still produce a number because the stale cutoff is 10 minutes. The 0.30 km origin gate is a chosen distance, not a field in the extract.",
            "- **Cost.** A threshold that is too low pushes a wrong minute and riders plan around it. A threshold that is too high leaves people at a stop with no warning. The depot eats a driver call that a push would have covered.",
            "- **What would flip it.** A fresher fix that moves the timetable gap across 8 minutes, or an instruction to change the 8- and 10-minute cutoffs.",
        ]
    )


def _call_receive(live: MorningScore, peeked: MorningScore) -> str:
    live_14 = _trip(live, "TRIP_016")
    peek_14 = _trip(peeked, "TRIP_016")
    return "\n".join(
        [
            "- **Rule.** Event time is `recorded_at`. The ping counts only when `received_at` is also at or before the as-of. Invalid device times are dropped.",
            f"- **Where it breaks.** `{live_14.trip_id}` on `{live_14.vehicle_id}` has later rows whose device time is before 07:45 and whose ingest time is about 90 minutes later. Using those rows in the standup would pretend ops already had them. Leaving them out makes a bus that is still transmitting look silent.",
            f"- **Cost.** Publishing a lateness from pings that had not arrived sends riders a number ops could not have known. Ignoring a 90-minute ingest delay sends the depot to chase a tracker that is buffering. On this extract the live read has {live_14.clean_pings} clean fixes for `{live_14.trip_id}` and the receive-clock override has {peek_14.clean_pings}.",
            f"- **What would flip it.** If those buffered rows had `received_at` at or before 07:45, `{live_14.trip_id}` would be `{peek_14.verdict}` instead of `{live_14.verdict}` (last fix {peek_14.last_ping_id}, late {peek_14.late_min} min, stale {peek_14.stale_min} min). That override is not the verdict.",
        ]
    )


def _call_junk(live: MorningScore) -> str:
    trip = _trip(live, "TRIP_013")
    return "\n".join(
        [
            "- **Rule.** Drop device times that do not parse, speeds above 90 km/h, and fixes more than 0.5 km off the polyline. Keep both rows when `ping_id` collides.",
            f"- **Where it breaks.** `{trip.trip_id}` drops {trip.dropped_speed} speed outliers and {trip.dropped_off_route} off-route fixes, then still finishes at {trip.along_km} km of {trip.route_km} km. A route whose only fixes were the outliers would become `NO_VERDICT` even if a human could repair them.",
            "- **Cost.** Dropping a real fast-but-possible fix understates progress and can invent lateness. Keeping a teleport invents a position and can clear a bus that is actually late.",
            "- **What would flip it.** A speed or off-route cutoff that reclassifies the dropped `V-11` fixes `P-0003148`, `P-0003149`, and `P-0003150` as clean, and a following fix that moves the end-of-route read.",
        ]
    )


def _call_operator(live: MorningScore) -> str:
    trip = _trip(live, "TRIP_019")
    return "\n".join(
        [
            "- **Rule.** Operator 7 is scored, printed, and excluded from the route verdict.",
            f"- **Where it breaks.** `{trip.trip_id}` `{trip.vehicle_id}` is on the polyline and the same rules would say `{trip.verdict}` (late {trip.late_min} min, last fix {trip.last_ping_id}). Excluding a healthy second bus hides its riders if the in-scope bus later disagrees.",
            "- **Cost.** Riders booked on the excluded bus get no push. Including unsigned telemetry can push a number from a fleet that is still onboarding.",
            "- **What would flip it.** An instruction to put operator 7 in the route score. On this morning that would not change route 21, because the excluded trip and the in-scope trip are both under the 8-minute push threshold.",
        ]
    )


def _call_route_12(live: MorningScore) -> str:
    trip = _trip(live, "TRIP_015")
    return "\n".join(
        [
            "- **Rule.** Route 12 uses the same timetable gap as every other route. The contractual on-time note is not applied.",
            f"- **Where it breaks.** The note tells the extract to show lateness 0. The observed gap on `{trip.trip_id}` is {trip.late_min} minutes at fix {trip.last_ping_id}, so a forced 0 would be a different number from the rows.",
            "- **Cost.** A forced 0 tells riders the bus is on time while the polyline says it is behind, which is the failure Priya described. Publishing the observed minutes, if the polyline is a bad model of this route, burns trust the other way.",
            "- **What would flip it.** A clean fix that brings the gap under 8 minutes, or an explicit instruction to honour the contractual zero.",
        ]
    )


def _call_severity() -> str:
    return "\n".join(
        [
            "- **Rule.** Two in-scope buses on one route produce one row. Severity is `CALL_DRIVER`, then `PUSH_LATE` (larger minute count), then `NO_VERDICT`, then `HOLD`.",
            "- **Where it breaks.** A route with one dark bus and one on-time bus becomes `CALL_DRIVER` for the whole route, so the on-time riders are swept into the driver call.",
            "- **Cost.** The depot may call for a bus that is fine, or a route-level push may warn riders whose own bus is on time.",
            "- **What would flip it.** An instruction to emit one row per trip. This morning only route 21 has two buses, and the second is operator 7, so it does not enter this comparison.",
        ]
    )


def _call_route_11(live: MorningScore, peeked: MorningScore) -> str:
    trip = _trip(live, "TRIP_014")
    peek = _trip(peeked, "TRIP_014")
    return "\n".join(
        [
            f"### Route 11 — `{trip.verdict}`",
            "",
            f"- **Rule.** `{trip.trip_id}` `{trip.vehicle_id}`: {trip.reason}. Max along-route distance is {trip.max_along_km} km from {trip.clean_pings} clean fixes.",
            f"- **Where it breaks.** The same last-fix formula, read as timetable lateness, is about {trip.late_min} minutes. That number describes a bus that never left, not a bus that is running late. The receive-clock override is also `{peek.verdict}` with max along {peek.max_along_km} km, so the later rows do not show a departure either.",
            "- **Cost.** A `PUSH_LATE` near 59 minutes tells downstream riders their bus is merely late. They wait. A driver call spends depot attention; if the vehicle really is boarding and about to leave, that call is the cheaper miss.",
            "- **What would flip it.** One clean fix at least 0.30 km along route 11, received by the as-of. Monday and Tuesday trips on this vehicle do leave and complete the route; Wednesday does not.",
        ]
    )


def _call_route_14(live: MorningScore, peeked: MorningScore) -> str:
    trip = _trip(live, "TRIP_016")
    peek = _trip(peeked, "TRIP_016")
    return "\n".join(
        [
            f"### Route 14 — `{trip.verdict}`",
            "",
            f"- **Rule.** `{trip.trip_id}` `{trip.vehicle_id}`: {trip.reason}. Clean fixes received by 07:45: {trip.clean_pings}. Last fix {trip.last_ping_id} at {trip.last_recorded_at}, along {trip.along_km} km of {trip.route_km} km, timetable gap {trip.late_min} min.",
            f"- **Where it breaks.** The bus was on time when the tracker went quiet. The unread rows would make this `{peek.verdict}` at {peek.along_km} km, gap {peek.late_min} min, last fix {peek.last_ping_id}. Calling the driver is wrong if the only fault is ingest lag and the bus is where those rows say.",
            "- **Cost.** A needless driver call spends the depot. A push, or a hold, would claim a position ops had not received. Riders eat a confident number that was not yet in the building.",
            f"- **What would flip it.** The buffered fixes arriving by 07:45. Under that counterfactual the verdict is `{peek.verdict}`. It is not the 07:45 verdict.",
        ]
    )


def _call_route_17(live: MorningScore, peeked: MorningScore) -> str:
    trip = _trip(live, "TRIP_017")
    peek = _trip(peeked, "TRIP_017")
    return "\n".join(
        [
            f"### Route 17 — `{trip.verdict}`",
            "",
            f"- **Rule.** `{trip.trip_id}` `{trip.vehicle_id}`: {trip.reason}. Along {trip.along_km} km of {trip.route_km} km. Timetable gap at the last fix is {trip.late_min} min, which would have been a hold if the fix were fresh.",
            f"- **Where it breaks.** The receive-clock override is also `{peek.verdict}` with the same last fix {peek.last_ping_id}. There is no buffered batch sitting in the file after 07:45. The bus may be stopped in traffic at a stop, and a driver call may be early.",
            "- **Cost.** The depot spends a call on a bus that is paused. Holding leaves riders at later stops with no warning if the bus is actually stopped for good. A push of the last gap would say the bus is early, which the silence does not support.",
            "- **What would flip it.** A clean fix received by 07:45 after `P-0004087` that is either within 10 minutes of the as-of, or at 95% or more of the route.",
        ]
    )


def _call_route_12_action(live: MorningScore) -> str:
    trip = _trip(live, "TRIP_015")
    return "\n".join(
        [
            f"### Route 12 — `{trip.verdict}`",
            "",
            f"- **Rule.** `{trip.trip_id}` `{trip.vehicle_id}`: {trip.reason}. {trip.clean_pings} clean fixes, stale {trip.stale_min} min.",
            "- **Where it breaks.** Uniform timetable progress treats the corridor as if distance burns at a constant rate. A bus that left late and is now running the usual speed stays late on this rule even when the remaining road is clear.",
            "- **Cost.** Riders on this route get a late notification and may change plans. If the true gap at their stop is under a couple of minutes, that notification is the trust cost Priya named. Suppressing it strands anyone whose stop is still ahead of a bus that left about 10 minutes after the previous mornings.",
            "- **What would flip it.** A later clean fix that puts the gap under 8 minutes, or a return to the roughly 2-minute departure delay seen on 15 and 16 June.",
        ]
    )


def _call_holds(live: MorningScore) -> str:
    trip9 = _trip(live, "TRIP_013")
    trip21 = _trip(live, "TRIP_018")
    return "\n".join(
        [
            f"### Routes 9 and 21 — `{_route(live, 9).verdict}` and `{_route(live, 21).verdict}`",
            "",
            f"- **Rule.** `{trip9.trip_id}`: {trip9.reason}. `{trip21.trip_id}`: {trip21.reason}.",
            f"- **Where it breaks.** Route 9's scheduled end is the as-of itself, so a bus a few hundred metres short is scored as on time ({trip9.late_min} min). Route 21's in-scope bus is {trip21.late_min} min versus the timetable. A rider boarding at the last stop of route 9 can still miss a connection if arrival slips after the snapshot.",
            "- **Cost.** Holding means no notification and no driver call. The cost lands on a rider only if the next fix, which we do not have, shows the bus stalling short of the stop.",
            "- **What would flip it.** A clean fix that pushes either gap to 8 minutes or more, or a 10-minute silence before the route is 95% complete.",
        ]
    )


def _call_worry(live: MorningScore) -> str:
    order = ", ".join(str(route_id) for route_id in live.worry_order)
    return "\n".join(
        [
            f"- **Rule.** Chase `CALL_DRIVER` before `PUSH_LATE` before `NO_VERDICT` before `HOLD`. A bus that has not left outranks a stale tracker. Stale trackers are ordered by how old the last fix is. Pushes are ordered by minutes. This morning that produces {order}.",
            "- **Where it breaks.** Route 14 has been silent for longer than route 17, so it is chased first, even if route 17's riders are closer to being stranded. Route 12's push is behind the driver calls even though it is the only number Priya can send immediately.",
            "- **Cost.** Priya spends the first minutes of the standup on a depot call and the late notification goes out later. If the ingest delay on route 14 is harmless, route 17 or route 12 waited behind a false alarm.",
            "- **What would flip it.** Route 14's buffered fixes counting as received, which removes that driver call, or a new fix that clears route 11 or route 17.",
        ]
    )
