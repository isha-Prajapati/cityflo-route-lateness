# Cityflo morning lateness

A small Pandas slice that answers one question for the 07:45 IST ops standup: for each route, is the bus late, by how many minutes, and what should ops do?

The graded output is the verdict and the decision record in `output/DECISION_RECORD.md`. `decisions.jsonl` stays in the repository root, next to the code, as the assignment asks.

## Objective

Score every in-scope route as of a timezone-aware timestamp. The default timestamp is 07:45 IST on Wednesday 17 June 2026. The same command accepts a later morning.

Each route gets one verdict:

| Verdict | Meaning |
|---|---|
| `PUSH_LATE n min` | Tell that route's riders the bus is `n` minutes late. |
| `HOLD` | The fresh fix is within the threshold. Do nothing. |
| `CALL_DRIVER` | The bus has not left, or the tracker is too old to support a number. |
| `NO_VERDICT` | The rows cannot support a number. |

## Architecture

One Python package, `lateness`, reads local CSVs and writes files. There is no database, service, dashboard, or model.

| Module | Role |
|---|---|
| `lateness/pipeline.py` | Load, clean, project pings onto the stop polyline, score trips, and collapse trips to one row per route. |
| `lateness/record.py` | Fill `output/DECISION_RECORD.md` from the scored morning. |
| `lateness/__main__.py` | CLI. |
| `tests/test_pipeline.py` | Data-quality and verdict checks. |
| `decisions.jsonl` | Steering ledger. Root of the repo, not under `output/`. |

`output/verdict.md` and `output/verdict.json` are the machine-readable table for the chosen as-of time.

## Data

The extract lives in `data/`. Identifiers are synthetic. Timestamps carry `+05:30`.

| File | Grain | Columns used |
|---|---|---|
| `data/gps_pings.csv` | One GPS fix | `ping_id`, `vehicle_id`, `operator_id`, `lat`, `lon`, `speed_kmph`, `recorded_at`, `received_at` |
| `data/trips.csv` | One scheduled inbound trip | `trip_id`, `route_id`, `vehicle_id`, `service_date`, `scheduled_start`, `scheduled_end`, `direction` |
| `data/routes.csv` | One route | `route_id`, `route_name`, `scheduled_runtime_min`, `stops_count` |
| `data/stops.csv` | One stop, ordered by `seq` | `stop_id`, `stop_name`, `lat`, `lon`, `route_id`, `seq` |
| `data/bookings.csv` | One rider booking | Loaded so the folder matches the extract. The score does not use it. |

`recorded_at` is the device clock. `received_at` is the server ingest clock. Event time is the device clock. A ping counts only after both clocks are valid and the server had already received it.

The Wednesday trips are `TRIP_013` through `TRIP_019`. Monday and Tuesday are the history used to see what a normal departure looks like.

## Cleaning

A ping is eligible when:

- `recorded_at` parses and is at or before the as-of time
- `received_at` parses and is at or before the as-of time

Then, within a trip window of 20 minutes before scheduled start through 40 minutes after scheduled end:

- speeds above 90 km/h are dropped
- fixes more than 0.5 km off the stop polyline are dropped

`ping_id` is not a primary key. Both rows of a duplicated id are kept. `P-0001797` has device time `06:60:23` and is dropped. `P-0003148`, `P-0003149`, and `P-0003150` are the impossible `V-11` speeds and are dropped.

Operator 7 is scored and printed, then left out of the route row. On this extract that is `TRIP_019` / `V-09`.

## Route progress

Stops are already ordered by `seq`. Consecutive stops form the route polyline. Each clean fix is projected onto those segments with a local kilometre approximation of haversine distance. The result is distance along the route and distance off the route.

The polyline runs through the stops. It is not a map-matched road centreline. Sub-100 m detail is not treated as exact.

## Delay

For the last clean fix on a trip:

```text
elapsed fraction = clamp((device time − scheduled start) / scheduled runtime, 0, 1)
progress fraction = along-route km / route km
late minutes = (elapsed fraction − progress fraction) × scheduled runtime
```

Positive means behind the timetable. The published Wednesday gaps are 58.80, 10.04, 0.17, −8.24, 0.38, and −0.28 minutes for routes 11, 12, 14, 17, 9, and 21. Route 11's gap is not pushed, because the bus never leaves the origin.

## Operational rules

Applied in this order:

1. Still under 0.30 km along the route 10 minutes after scheduled departure: `CALL_DRIVER`. The 0.30 km gate is a chosen distance. On this extract the stuck bus stays at 0.014 km and the buses that leave are kilometres down the route.
2. Last clean fix older than 10 minutes, progress under 95%, and the as-of time still before scheduled end: `CALL_DRIVER`.
3. Otherwise, if the fix is fresh and lateness is at least 8 minutes: `PUSH_LATE n min`, with `n` rounded half up.
4. Otherwise, if the fix is fresh: `HOLD`.
5. No clean fix when a number is already due: `NO_VERDICT`.

Two in-scope buses on one route produce one row. Severity is `CALL_DRIVER`, then `PUSH_LATE` (larger minute count), then `NO_VERDICT`, then `HOLD`. Route 12 is scored from the rows. The contractual on-time note is not applied.

The 07:45 worry order is 11, 14, 17, 12, 9, 21.

## Installation

Python 3.12 and pandas are enough. From the repository root:

```text
pip install -r requirements.txt
```

## Run the Wednesday standup

```text
python -m lateness --data data --asof "2026-06-17T07:45:00+05:30" --output output
```

`--asof` must include a timezone offset. The default is the Wednesday 07:45 IST cutoff. The command writes `output/verdict.md`, `output/verdict.json`, and `output/DECISION_RECORD.md`.

## Fourth morning

Point `--data` at a folder that contains the same five CSV names and columns, and pass the new as-of time. Only trips whose scheduled start falls on that timestamp's IST date are scored. Pings received after the timestamp stay out.

```text
python -m lateness --data path\to\fourth-morning --asof "2026-06-18T07:45:00+05:30" --output output
```

Replace the date and time with the timestamp you were given. Adding the new morning's rows to `data/` and passing that morning's `--asof` uses the same filter.

## Tests

```text
python -m unittest discover -s tests -t .
```

The suite covers the invalid device clock, the duplicated `ping_id`, pings received after 07:45, the impossible speeds, operator 7, the route 12 non-zero gap, the driver calls, Monday and Tuesday movement, the as-of switch, and the two-bus severity rule.

## Known limitations

- Lateness is timetable progress along the stop polyline. `promised_eta` in `bookings.csv` is not the baseline.
- A bus 7.9 minutes behind is `HOLD`. A fix that is 9 minutes old can still produce a number, because the stale cutoff is 10 minutes.
- Route 14's later `V-04` pings are in the file and were ingested about 90 minutes after their device time. They are excluded from the 07:45 verdict. Counting them would change that route from `CALL_DRIVER` to `HOLD`. The decision record states that counterfactual and does not use it as the verdict.
- Route 17 has no ping after `P-0004087`. The driver call is the silence rule. The last gap is early.
- `bookings.csv` must be present for the loader, even though the score ignores it.
- The slice expects the column names in the Cityflo extract. It does not start a service or open a network connection.
