# Decision record

As-of used for every verdict below: `2026-06-17T07:45:00+05:30`.
Pings with `received_at` after that instant are excluded from the verdict.
A second run that ignores the receive clock is quoted only as a flip test.

## Verdict table

| route | name | verdict | note |
|---|---|---|---|
| 9 | Thane → Powai | HOLD | fresh fix P-0003264 is 0.4 min versus the timetable at 99% of the route |
| 11 | Borivali → BKC | CALL_DRIVER | still within 0.30 km of the origin 59 min after scheduled departure; last fix P-0003518 |
| 12 | Mulund → Andheri E | PUSH_LATE 10 min | fresh fix P-0003624 is 10.0 min behind the timetable along the stop polyline |
| 14 | Kandivali → Lower Parel | CALL_DRIVER | last on-route fix P-0003828 is 48 min old at 22% of the route, before scheduled end |
| 17 | Vashi → Worli | CALL_DRIVER | last on-route fix P-0004087 is 17 min old at 71% of the route, before scheduled end |
| 21 | Ghatkopar → BKC | HOLD | fresh fix P-0004162 is -0.3 min versus the timetable at 63% of the route |

Worry order: 11 (CALL_DRIVER) → 14 (CALL_DRIVER) → 17 (CALL_DRIVER) → 12 (PUSH_LATE 10 min) → 9 (HOLD) → 21 (HOLD).

Excluded trips, reported and not used in the route score:

- `TRIP_019` V-09 on route 21: pipeline would have said `HOLD` (late 1.04 min, last ping P-0004323). operator 7 is outside the signed-off telemetry window.

## Late

- **Rule.** Late minutes = (timetable fraction elapsed at the last clean fix − distance fraction along the stop polyline) × scheduled runtime. A fix is clean when speed is at most 90 km/h and the point is within 0.5 km of the polyline. `PUSH_LATE n` fires only when that number is at least 8 and the fix is fresh; `n` is rounded half up. Still within 0.30 km of the origin 10 minutes after departure is `CALL_DRIVER`. A fix older than 10 minutes, before 95% of the route, and before scheduled end, is `CALL_DRIVER`.
- **Where it breaks.** A bus that is 7.9 minutes behind stays `HOLD`, and a 9-minute-old fix can still produce a number because the stale cutoff is 10 minutes. The 0.30 km origin gate is a chosen distance, not a field in the extract.
- **Cost.** A threshold that is too low pushes a wrong minute and riders plan around it. A threshold that is too high leaves people at a stop with no warning. The depot eats a driver call that a push would have covered.
- **What would flip it.** A fresher fix that moves the timetable gap across 8 minutes, or an instruction to change the 8- and 10-minute cutoffs.

## Receive clock

- **Rule.** Event time is `recorded_at`. The ping counts only when `received_at` is also at or before the as-of. Invalid device times are dropped.
- **Where it breaks.** `TRIP_016` on `V-04` has later rows whose device time is before 07:45 and whose ingest time is about 90 minutes later. Using those rows in the standup would pretend ops already had them. Leaving them out makes a bus that is still transmitting look silent.
- **Cost.** Publishing a lateness from pings that had not arrived sends riders a number ops could not have known. Ignoring a 90-minute ingest delay sends the depot to chase a tracker that is buffering. On this extract the live read has 52 clean fixes for `TRIP_016` and the receive-clock override has 197.
- **What would flip it.** If those buffered rows had `received_at` at or before 07:45, `TRIP_016` would be `HOLD` instead of `CALL_DRIVER` (last fix P-0003973, late 0.6 min, stale 0.23 min). That override is not the verdict.

## Junk fixes

- **Rule.** Drop device times that do not parse, speeds above 90 km/h, and fixes more than 0.5 km off the polyline. Keep both rows when `ping_id` collides.
- **Where it breaks.** `TRIP_013` drops 3 speed outliers and 0 off-route fixes, then still finishes at 13.293 km of 13.458 km. A route whose only fixes were the outliers would become `NO_VERDICT` even if a human could repair them.
- **Cost.** Dropping a real fast-but-possible fix understates progress and can invent lateness. Keeping a teleport invents a position and can clear a bus that is actually late.
- **What would flip it.** A speed or off-route cutoff that reclassifies the dropped `V-11` fixes `P-0003148`, `P-0003149`, and `P-0003150` as clean, and a following fix that moves the end-of-route read.

## Operator 7

- **Rule.** Operator 7 is scored, printed, and excluded from the route verdict.
- **Where it breaks.** `TRIP_019` `V-09` is on the polyline and the same rules would say `HOLD` (late 1.04 min, last fix P-0004323). Excluding a healthy second bus hides its riders if the in-scope bus later disagrees.
- **Cost.** Riders booked on the excluded bus get no push. Including unsigned telemetry can push a number from a fleet that is still onboarding.
- **What would flip it.** An instruction to put operator 7 in the route score. On this morning that would not change route 21, because the excluded trip and the in-scope trip are both under the 8-minute push threshold.

## Route 12 contractual zero

- **Rule.** Route 12 uses the same timetable gap as every other route. The contractual on-time note is not applied.
- **Where it breaks.** The note tells the extract to show lateness 0. The observed gap on `TRIP_015` is 10.04 minutes at fix P-0003624, so a forced 0 would be a different number from the rows.
- **Cost.** A forced 0 tells riders the bus is on time while the polyline says it is behind, which is the failure Priya described. Publishing the observed minutes, if the polyline is a bad model of this route, burns trust the other way.
- **What would flip it.** A clean fix that brings the gap under 8 minutes, or an explicit instruction to honour the contractual zero.

## One row per route

- **Rule.** Two in-scope buses on one route produce one row. Severity is `CALL_DRIVER`, then `PUSH_LATE` (larger minute count), then `NO_VERDICT`, then `HOLD`.
- **Where it breaks.** A route with one dark bus and one on-time bus becomes `CALL_DRIVER` for the whole route, so the on-time riders are swept into the driver call.
- **Cost.** The depot may call for a bus that is fine, or a route-level push may warn riders whose own bus is on time.
- **What would flip it.** An instruction to emit one row per trip. This morning only route 21 has two buses, and the second is operator 7, so it does not enter this comparison.

## Route calls

### Route 11 — `CALL_DRIVER`

- **Rule.** `TRIP_014` `V-06`: still within 0.30 km of the origin 59 min after scheduled departure; last fix P-0003518. Max along-route distance is 0.014 km from 177 clean fixes.
- **Where it breaks.** The same last-fix formula, read as timetable lateness, is about 58.8 minutes. That number describes a bus that never left, not a bus that is running late. The receive-clock override is also `CALL_DRIVER` with max along 0.014 km, so the later rows do not show a departure either.
- **Cost.** A `PUSH_LATE` near 59 minutes tells downstream riders their bus is merely late. They wait. A driver call spends depot attention; if the vehicle really is boarding and about to leave, that call is the cheaper miss.
- **What would flip it.** One clean fix at least 0.30 km along route 11, received by the as-of. Monday and Tuesday trips on this vehicle do leave and complete the route; Wednesday does not.

### Route 14 — `CALL_DRIVER`

- **Rule.** `TRIP_016` `V-04`: last on-route fix P-0003828 is 48 min old at 22% of the route, before scheduled end. Clean fixes received by 07:45: 52. Last fix P-0003828 at 2026-06-17T06:56:54+05:30, along 5.044 km of 22.62 km, timetable gap 0.17 min.
- **Where it breaks.** The bus was on time when the tracker went quiet. The unread rows would make this `HOLD` at 19.352 km, gap 0.6 min, last fix P-0003973. Calling the driver is wrong if the only fault is ingest lag and the bus is where those rows say.
- **Cost.** A needless driver call spends the depot. A push, or a hold, would claim a position ops had not received. Riders eat a confident number that was not yet in the building.
- **What would flip it.** The buffered fixes arriving by 07:45. Under that counterfactual the verdict is `HOLD`. It is not the 07:45 verdict.

### Route 17 — `CALL_DRIVER`

- **Rule.** `TRIP_017` `V-05`: last on-route fix P-0004087 is 17 min old at 71% of the route, before scheduled end. Along 14.569 km of 20.63 km. Timetable gap at the last fix is -8.24 min, which would have been a hold if the fix were fresh.
- **Where it breaks.** The receive-clock override is also `CALL_DRIVER` with the same last fix P-0004087. There is no buffered batch sitting in the file after 07:45. The bus may be stopped in traffic at a stop, and a driver call may be early.
- **Cost.** The depot spends a call on a bus that is paused. Holding leaves riders at later stops with no warning if the bus is actually stopped for good. A push of the last gap would say the bus is early, which the silence does not support.
- **What would flip it.** A clean fix received by 07:45 after `P-0004087` that is either within 10 minutes of the as-of, or at 95% or more of the route.

### Route 12 — `PUSH_LATE 10 min`

- **Rule.** `TRIP_015` `V-10`: fresh fix P-0003624 is 10.0 min behind the timetable along the stop polyline. 91 clean fixes, stale 0.15 min.
- **Where it breaks.** Uniform timetable progress treats the corridor as if distance burns at a constant rate. A bus that left late and is now running the usual speed stays late on this rule even when the remaining road is clear.
- **Cost.** Riders on this route get a late notification and may change plans. If the true gap at their stop is under a couple of minutes, that notification is the trust cost Priya named. Suppressing it strands anyone whose stop is still ahead of a bus that left about 10 minutes after the previous mornings.
- **What would flip it.** A later clean fix that puts the gap under 8 minutes, or a return to the roughly 2-minute departure delay seen on 15 and 16 June.

### Routes 9 and 21 — `HOLD` and `HOLD`

- **Rule.** `TRIP_013`: fresh fix P-0003264 is 0.4 min versus the timetable at 99% of the route. `TRIP_018`: fresh fix P-0004162 is -0.3 min versus the timetable at 63% of the route.
- **Where it breaks.** Route 9's scheduled end is the as-of itself, so a bus a few hundred metres short is scored as on time (0.38 min). Route 21's in-scope bus is -0.28 min versus the timetable. A rider boarding at the last stop of route 9 can still miss a connection if arrival slips after the snapshot.
- **Cost.** Holding means no notification and no driver call. The cost lands on a rider only if the next fix, which we do not have, shows the bus stalling short of the stop.
- **What would flip it.** A clean fix that pushes either gap to 8 minutes or more, or a 10-minute silence before the route is 95% complete.

## Worry order

- **Rule.** Chase `CALL_DRIVER` before `PUSH_LATE` before `NO_VERDICT` before `HOLD`. A bus that has not left outranks a stale tracker. Stale trackers are ordered by how old the last fix is. Pushes are ordered by minutes. This morning that produces 11, 14, 17, 12, 9, 21.
- **Where it breaks.** Route 14 has been silent for longer than route 17, so it is chased first, even if route 17's riders are closer to being stranded. Route 12's push is behind the driver calls even though it is the only number Priya can send immediately.
- **Cost.** Priya spends the first minutes of the standup on a depot call and the late notification goes out later. If the ingest delay on route 14 is harmless, route 17 or route 12 waited behind a false alarm.
- **What would flip it.** Route 14's buffered fixes counting as received, which removes that driver call, or a new fix that clears route 11 or route 17.
