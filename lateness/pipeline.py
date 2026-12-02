"""Ingest the morning extract and score route lateness as of a timestamp.

Event time is the device clock (`recorded_at`). A ping is eligible only when
that clock is valid and the server had already received the ping (`received_at`
<= as-of). Operator 7 is scored for transparency and then left out of the
route table.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_ASOF = "2026-06-17T07:45:00+05:30"
SPEED_MAX_KMPH = 90.0
OFF_ROUTE_MAX_KM = 0.5
PUSH_LATE_MINUTES = 8.0
NOT_DEPARTED_AFTER_MIN = 10.0
NOT_DEPARTED_ALONG_KM = 0.30
STALE_MINUTES = 10.0
ALMOST_DONE_FRACTION = 0.95
PRE_TRIP_BUFFER = pd.Timedelta(minutes=20)
POST_TRIP_BUFFER = pd.Timedelta(minutes=40)
EXCLUDED_OPERATOR = 7

SEVERITY = {"CALL_DRIVER": 3, "PUSH_LATE": 2, "NO_VERDICT": 1, "HOLD": 0}


def _asof_utc(asof: str | pd.Timestamp) -> pd.Timestamp:
    stamp = pd.Timestamp(asof)
    if stamp.tzinfo is None:
        raise ValueError("as-of timestamp must include a timezone offset")
    return stamp.tz_convert("UTC")


def _haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1 = np.radians(lat1)
    p2 = np.radians(lat2)
    dphi = np.radians(np.asarray(lat2) - np.asarray(lat1))
    dl = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dphi / 2.0) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2.0) ** 2
    return 2.0 * radius * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def load_tables(data_dir: str | Path) -> dict[str, pd.DataFrame]:
    root = Path(data_dir)
    routes = pd.read_csv(root / "routes.csv")
    stops = pd.read_csv(root / "stops.csv")
    trips = pd.read_csv(root / "trips.csv")
    bookings = pd.read_csv(root / "bookings.csv")
    gps = pd.read_csv(root / "gps_pings.csv", dtype=str)
    gps["lat"] = gps["lat"].astype(float)
    gps["lon"] = gps["lon"].astype(float)
    gps["speed_kmph"] = gps["speed_kmph"].astype(float)
    gps["operator_id"] = gps["operator_id"].astype(int)
    gps["recorded_at"] = pd.to_datetime(gps["recorded_at"], errors="coerce", utc=True)
    gps["received_at"] = pd.to_datetime(gps["received_at"], errors="coerce", utc=True)
    trips["scheduled_start"] = pd.to_datetime(trips["scheduled_start"], utc=True)
    trips["scheduled_end"] = pd.to_datetime(trips["scheduled_end"], utc=True)
    return {
        "routes": routes,
        "stops": stops,
        "trips": trips,
        "bookings": bookings,
        "gps": gps,
    }


def available_pings(
    gps: pd.DataFrame,
    asof: str | pd.Timestamp,
    require_received: bool = True,
) -> pd.DataFrame:
    """Pings with a valid device time at or before as-of.

    When `require_received` is true, the server must also have ingested the
    ping by as-of. Duplicate `ping_id` values are kept. `ping_id` is not a
    primary key.
    """
    cutoff = _asof_utc(asof)
    keep = gps["recorded_at"].notna() & (gps["recorded_at"] <= cutoff)
    if require_received:
        keep = keep & gps["received_at"].notna() & (gps["received_at"] <= cutoff)
    return gps.loc[keep].copy()


@dataclass
class Polyline:
    route_id: int
    seg_km: np.ndarray
    cum_km: np.ndarray
    lat: np.ndarray
    lon: np.ndarray

    @property
    def total_km(self) -> float:
        return float(self.cum_km[-1])


def build_polylines(stops: pd.DataFrame) -> dict[int, Polyline]:
    polylines: dict[int, Polyline] = {}
    for route_id, group in stops.sort_values("seq").groupby("route_id"):
        frame = group.reset_index(drop=True)
        seg = _haversine_km(
            frame.lat.values[:-1],
            frame.lon.values[:-1],
            frame.lat.values[1:],
            frame.lon.values[1:],
        )
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        polylines[int(route_id)] = Polyline(
            route_id=int(route_id),
            seg_km=np.asarray(seg, dtype=float),
            cum_km=np.asarray(cum, dtype=float),
            lat=frame.lat.to_numpy(dtype=float),
            lon=frame.lon.to_numpy(dtype=float),
        )
    return polylines


def project_onto_route(poly: Polyline, lat: float, lon: float) -> tuple[float, float]:
    """Return (distance along route km, off-route km) for one fix."""
    best_off = 1e9
    best_along = 0.0
    for i in range(len(poly.lat) - 1):
        lat1 = float(poly.lat[i])
        lon1 = float(poly.lon[i])
        lat2 = float(poly.lat[i + 1])
        lon2 = float(poly.lon[i + 1])
        x2 = float(_haversine_km(lat1, lon1, lat1, lon2)) * np.sign(lon2 - lon1)
        y2 = float(_haversine_km(lat1, lon1, lat2, lon1)) * np.sign(lat2 - lat1)
        x = float(_haversine_km(lat1, lon1, lat1, lon)) * np.sign(lon - lon1)
        y = float(_haversine_km(lat1, lon1, lat, lon1)) * np.sign(lat - lat1)
        length_sq = x2 * x2 + y2 * y2
        t = 0.0 if length_sq == 0 else float(np.clip((x * x2 + y * y2) / length_sq, 0.0, 1.0))
        off = float(np.hypot(x - t * x2, y - t * y2))
        along = float(poly.cum_km[i] + t * poly.seg_km[i])
        if off < best_off - 0.01 or (abs(off - best_off) <= 0.01 and along > best_along):
            best_off = off
            best_along = along
    return best_along, best_off


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


def _verdict_kind(verdict: str) -> str:
    if verdict.startswith("PUSH_LATE"):
        return "PUSH_LATE"
    return verdict


def _push_minutes(verdict: str) -> int:
    if not verdict.startswith("PUSH_LATE"):
        return -1
    return int(verdict.split()[1])


@dataclass
class TripScore:
    trip_id: str
    route_id: int
    route_name: str
    vehicle_id: str
    operator_id: int | None
    in_scope: bool
    exclusion_reason: str | None
    scheduled_start: str
    scheduled_end: str
    available_pings: int
    clean_pings: int
    dropped_speed: int
    dropped_off_route: int
    last_ping_id: str | None
    last_recorded_at: str | None
    along_km: float | None
    route_km: float | None
    progress_fraction: float | None
    max_along_km: float | None
    late_min: float | None
    stale_min: float | None
    verdict: str
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RouteVerdict:
    route_id: int
    route_name: str
    verdict: str
    note: str
    source_trip_id: str | None
    late_min: float | None
    stale_min: float | None
    never_departed: bool
    worry_magnitude: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class MorningScore:
    asof: str
    trips: list[TripScore] = field(default_factory=list)
    routes: list[RouteVerdict] = field(default_factory=list)
    excluded_trips: list[TripScore] = field(default_factory=list)
    worry_order: list[int] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "asof": self.asof,
            "worry_order": self.worry_order,
            "routes": [row.to_dict() for row in self.routes],
            "excluded_trips": [row.to_dict() for row in self.excluded_trips],
            "trips": [row.to_dict() for row in self.trips],
        }


def _trip_window_pings(gps: pd.DataFrame, trip: pd.Series) -> pd.DataFrame:
    start = trip["scheduled_start"] - PRE_TRIP_BUFFER
    end = trip["scheduled_end"] + POST_TRIP_BUFFER
    mask = (
        (gps["vehicle_id"] == trip["vehicle_id"])
        & (gps["recorded_at"] >= start)
        & (gps["recorded_at"] <= end)
    )
    return gps.loc[mask]


def _score_one_trip(
    trip: pd.Series,
    route_name: str,
    pings: pd.DataFrame,
    poly: Polyline,
    asof: pd.Timestamp,
    operator_id: int | None,
) -> TripScore:
    window_operators = sorted(set(pings["operator_id"].tolist())) if len(pings) else []
    if len(window_operators) > 1:
        operator_id = None
    elif len(window_operators) == 1:
        operator_id = window_operators[0]
    in_scope = operator_id != EXCLUDED_OPERATOR
    exclusion = None
    if operator_id == EXCLUDED_OPERATOR:
        exclusion = "operator 7 is outside the signed-off telemetry window"
        in_scope = False
    elif operator_id is None and window_operators:
        exclusion = "vehicle reported more than one operator_id"
        in_scope = False

    dropped_speed = 0
    dropped_off = 0
    clean: list[tuple[pd.Timestamp, float, str]] = []
    for row in pings.itertuples(index=False):
        if float(row.speed_kmph) > SPEED_MAX_KMPH:
            dropped_speed += 1
            continue
        along, off = project_onto_route(poly, float(row.lat), float(row.lon))
        if off > OFF_ROUTE_MAX_KM:
            dropped_off += 1
            continue
        clean.append((row.recorded_at, along, row.ping_id))

    start = trip["scheduled_start"]
    end = trip["scheduled_end"]
    sched_min = (end - start).total_seconds() / 60.0
    total_km = poly.total_km

    base = dict(
        trip_id=str(trip["trip_id"]),
        route_id=int(trip["route_id"]),
        route_name=route_name,
        vehicle_id=str(trip["vehicle_id"]),
        operator_id=operator_id,
        in_scope=in_scope,
        exclusion_reason=exclusion,
        scheduled_start=start.tz_convert("Asia/Kolkata").isoformat(),
        scheduled_end=end.tz_convert("Asia/Kolkata").isoformat(),
        available_pings=int(len(pings)),
        clean_pings=len(clean),
        dropped_speed=dropped_speed,
        dropped_off_route=dropped_off,
        route_km=round(total_km, 3),
    )

    if not clean or total_km <= 0 or sched_min <= 0:
        reason = "no on-route fix with a valid device time had been received by the as-of"
        if asof < start:
            verdict = "HOLD"
            reason = "scheduled departure is still in the future and no on-route fix is due"
        elif asof < start + pd.Timedelta(minutes=NOT_DEPARTED_AFTER_MIN):
            verdict = "HOLD"
            reason = "inside the 10-minute departure grace and no on-route fix has arrived"
        else:
            verdict = "NO_VERDICT"
        return TripScore(
            **base,
            last_ping_id=None,
            last_recorded_at=None,
            along_km=None,
            progress_fraction=None,
            max_along_km=None,
            late_min=None,
            stale_min=None,
            verdict=verdict,
            reason=reason,
        )

    clean.sort(key=lambda item: item[0])
    last_at, along, last_id = clean[-1]
    max_along = max(item[1] for item in clean)
    progress = along / total_km
    elapsed_min = (last_at - start).total_seconds() / 60.0
    expected_fraction = float(np.clip(elapsed_min / sched_min, 0.0, 1.0))
    late_min = (expected_fraction - progress) * sched_min
    stale_min = (asof - last_at).total_seconds() / 60.0
    never_departed = max_along < NOT_DEPARTED_ALONG_KM

    if never_departed and asof >= start + pd.Timedelta(minutes=NOT_DEPARTED_AFTER_MIN):
        verdict = "CALL_DRIVER"
        reason = (
            f"still within {NOT_DEPARTED_ALONG_KM:.2f} km of the origin "
            f"{(asof - start).total_seconds() / 60.0:.0f} min after scheduled departure; "
            f"last fix {last_id}"
        )
    elif never_departed and asof < start:
        verdict = "HOLD"
        reason = "before scheduled departure"
    elif never_departed:
        verdict = "HOLD"
        reason = "still at the origin inside the 10-minute departure grace"
    elif (
        stale_min > STALE_MINUTES
        and progress < ALMOST_DONE_FRACTION
        and asof < end
    ):
        verdict = "CALL_DRIVER"
        reason = (
            f"last on-route fix {last_id} is {stale_min:.0f} min old at "
            f"{progress:.0%} of the route, before scheduled end"
        )
    elif stale_min > STALE_MINUTES and progress < ALMOST_DONE_FRACTION:
        verdict = "NO_VERDICT"
        reason = (
            f"scheduled end has passed and the last fix {last_id} is "
            f"{stale_min:.0f} min old at {progress:.0%} of the route"
        )
    elif late_min >= PUSH_LATE_MINUTES:
        minutes = _round_half_up(late_min)
        verdict = f"PUSH_LATE {minutes} min"
        reason = (
            f"fresh fix {last_id} is {late_min:.1f} min behind the timetable "
            f"along the stop polyline"
        )
    else:
        verdict = "HOLD"
        reason = (
            f"fresh fix {last_id} is {late_min:.1f} min versus the timetable "
            f"at {progress:.0%} of the route"
        )

    return TripScore(
        **base,
        last_ping_id=last_id,
        last_recorded_at=last_at.tz_convert("Asia/Kolkata").isoformat(),
        along_km=round(along, 3),
        progress_fraction=round(progress, 4),
        max_along_km=round(max_along, 3),
        late_min=round(late_min, 2),
        stale_min=round(stale_min, 2),
        verdict=verdict,
        reason=reason,
    )


def _worry_magnitude(score: TripScore) -> tuple[bool, float]:
    never = bool(score.max_along_km is not None and score.max_along_km < NOT_DEPARTED_ALONG_KM)
    if score.verdict == "CALL_DRIVER" and never:
        return True, 10_000.0 + max(score.stale_min or 0.0, 0.0)
    if score.verdict == "CALL_DRIVER":
        return False, 1_000.0 + max(score.stale_min or 0.0, 0.0)
    if score.verdict.startswith("PUSH_LATE"):
        return False, float(_push_minutes(score.verdict))
    return False, 0.0


def _more_severe(left: TripScore, right: TripScore) -> TripScore:
    left_kind = _verdict_kind(left.verdict)
    right_kind = _verdict_kind(right.verdict)
    if SEVERITY[left_kind] != SEVERITY[right_kind]:
        return left if SEVERITY[left_kind] > SEVERITY[right_kind] else right
    if left_kind == "PUSH_LATE" and _push_minutes(left.verdict) != _push_minutes(right.verdict):
        return left if _push_minutes(left.verdict) > _push_minutes(right.verdict) else right
    if left_kind == "CALL_DRIVER":
        left_never, left_mag = _worry_magnitude(left)
        right_never, right_mag = _worry_magnitude(right)
        if left_never != right_never:
            return left if left_never else right
        return left if left_mag >= right_mag else right
    return left


def aggregate_routes(trips: list[TripScore]) -> tuple[list[RouteVerdict], list[int]]:
    by_route: dict[int, list[TripScore]] = {}
    names: dict[int, str] = {}
    for trip in trips:
        names[trip.route_id] = trip.route_name
        if trip.in_scope:
            by_route.setdefault(trip.route_id, []).append(trip)
        else:
            by_route.setdefault(trip.route_id, [])

    verdicts: list[RouteVerdict] = []
    for route_id in sorted(names):
        scoped = by_route.get(route_id, [])
        if not scoped:
            verdicts.append(
                RouteVerdict(
                    route_id=route_id,
                    route_name=names[route_id],
                    verdict="NO_VERDICT",
                    note="no in-scope bus; operator 7 is excluded from the route score",
                    source_trip_id=None,
                    late_min=None,
                    stale_min=None,
                    never_departed=False,
                    worry_magnitude=0.0,
                )
            )
            continue
        chosen = scoped[0]
        for candidate in scoped[1:]:
            chosen = _more_severe(chosen, candidate)
        never, magnitude = _worry_magnitude(chosen)
        note = chosen.reason
        if len(scoped) > 1:
            others = ", ".join(f"{item.trip_id} {item.verdict}" for item in scoped)
            note = f"{chosen.reason}. In-scope trips: {others}"
        verdicts.append(
            RouteVerdict(
                route_id=route_id,
                route_name=names[route_id],
                verdict=chosen.verdict,
                note=note,
                source_trip_id=chosen.trip_id,
                late_min=chosen.late_min,
                stale_min=chosen.stale_min,
                never_departed=never and chosen.verdict == "CALL_DRIVER",
                worry_magnitude=magnitude,
            )
        )

    def sort_key(row: RouteVerdict) -> tuple:
        return (-SEVERITY[_verdict_kind(row.verdict)], -row.worry_magnitude, row.route_id)

    ordered = sorted(verdicts, key=sort_key)
    return ordered, [row.route_id for row in ordered]


def score_morning(
    data_dir: str | Path,
    asof: str | pd.Timestamp = DEFAULT_ASOF,
    require_received: bool = True,
) -> MorningScore:
    tables = load_tables(data_dir)
    cutoff = _asof_utc(asof)
    pings = available_pings(tables["gps"], cutoff, require_received=require_received)
    polylines = build_polylines(tables["stops"])
    names = tables["routes"].set_index("route_id")["route_name"].to_dict()
    operator_by_vehicle: dict[str, int | None] = {}
    for vehicle_id, group in pings.groupby("vehicle_id"):
        operators = sorted(set(group["operator_id"].tolist()))
        operator_by_vehicle[str(vehicle_id)] = operators[0] if len(operators) == 1 else None
    live = tables["trips"].loc[
        tables["trips"]["scheduled_start"].dt.tz_convert("Asia/Kolkata").dt.date
        == cutoff.tz_convert("Asia/Kolkata").date()
    ]
    scored: list[TripScore] = []
    for _, trip in live.sort_values(["route_id", "scheduled_start"]).iterrows():
        window = _trip_window_pings(pings, trip)
        scored.append(
            _score_one_trip(
                trip,
                str(names[int(trip["route_id"])]),
                window,
                polylines[int(trip["route_id"])],
                cutoff,
                operator_by_vehicle.get(str(trip["vehicle_id"])),
            )
        )
    routes, worry = aggregate_routes(scored)
    return MorningScore(
        asof=cutoff.tz_convert("Asia/Kolkata").isoformat(),
        trips=scored,
        routes=routes,
        excluded_trips=[trip for trip in scored if not trip.in_scope],
        worry_order=worry,
    )


def historical_departures(data_dir: str | Path) -> pd.DataFrame:
    """Movement summary for every trip, using pings received by that trip's end buffer.

    This is the Monday/Tuesday check. It does not use Wednesday's 07:45 cutoff.
    """
    tables = load_tables(data_dir)
    polylines = build_polylines(tables["stops"])
    rows = []
    for _, trip in tables["trips"].sort_values(["service_date", "route_id"]).iterrows():
        cutoff = trip["scheduled_end"] + POST_TRIP_BUFFER
        pings = available_pings(tables["gps"], cutoff)
        window = _trip_window_pings(pings, trip)
        poly = polylines[int(trip["route_id"])]
        max_along = 0.0
        depart_at = None
        clean = 0
        for row in window.itertuples(index=False):
            if float(row.speed_kmph) > SPEED_MAX_KMPH:
                continue
            along, off = project_onto_route(poly, float(row.lat), float(row.lon))
            if off > OFF_ROUTE_MAX_KM:
                continue
            clean += 1
            max_along = max(max_along, along)
            if depart_at is None and along >= NOT_DEPARTED_ALONG_KM:
                depart_at = row.recorded_at
        depart_delay = None
        if depart_at is not None:
            depart_delay = (depart_at - trip["scheduled_start"]).total_seconds() / 60.0
        rows.append(
            {
                "trip_id": trip["trip_id"],
                "route_id": int(trip["route_id"]),
                "service_date": str(trip["service_date"]),
                "vehicle_id": trip["vehicle_id"],
                "clean_pings": clean,
                "max_along_km": round(max_along, 3),
                "route_km": round(poly.total_km, 3),
                "depart_delay_min": None if depart_delay is None else round(depart_delay, 2),
            }
        )
    return pd.DataFrame(rows)


def format_verdict_table(score: MorningScore) -> str:
    lines = [
        f"As of {score.asof}",
        "",
        "| route | name | verdict | note |",
        "|---|---|---|---|",
    ]
    by_id = {row.route_id: row for row in score.routes}
    for route_id in sorted(by_id):
        row = by_id[route_id]
        note = row.note.replace("|", "/")
        lines.append(f"| {route_id} | {row.route_name} | {row.verdict} | {note} |")
    lines.append("")
    lines.append("Worry order: " + " → ".join(str(route_id) for route_id in score.worry_order))
    if score.excluded_trips:
        lines.append("")
        lines.append("Excluded from the route score:")
        for trip in score.excluded_trips:
            lines.append(
                f"- {trip.trip_id} route {trip.route_id} {trip.vehicle_id} "
                f"operator {trip.operator_id}: would have been {trip.verdict} "
                f"({trip.late_min} min). {trip.exclusion_reason}. {trip.reason}"
            )
    return "\n".join(lines)


def write_outputs(score: MorningScore, output_dir: str | Path) -> None:
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    (root / "verdict.json").write_text(json.dumps(score.to_dict(), indent=2), encoding="utf-8")
    (root / "verdict.md").write_text(format_verdict_table(score), encoding="utf-8")
