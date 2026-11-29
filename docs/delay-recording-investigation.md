# Delay recording investigation

November 2026. Why the delay graphs for a single service show far fewer samples than expected, what the
production data says, and the set of changes that fix it.

## How delays are recorded today

`litestar recorddelays` runs every minute (`DelaysService.record_all_delays`):

1. Load every static stop time for today's weekday whose **scheduled** arrival is within ±20 minutes of
   now, limited to trips that appear in the GTFS-R feed.
2. Attach the realtime update for each stop: the exact `(trip, stop, sequence)` row, or a delay carried
   forward from the nearest earlier (then later) stop on the trip.
3. Keep only stops whose predicted arrival (`scheduled + delay`) was between 0 and 60 seconds ago, the
   same "Due" rule the live boards use.
4. Skip anything whose Redis key `route:stop:scheduled_time` exists (5 minute TTL), then insert into the
   `ts_stop_times` hypertable.

The read side keys history on `(route short name, stop, exact scheduled_time)`.

## What production shows

Queried read-only on the production Timescale database (last 7 days, about 4.0M rows, 98M in total) and
the Aspire telemetry API.

| Finding | Evidence | Impact |
|---|---|---|
| **History splits on every timetable revision** | Route 15 at stop 8220DB000299 gets a new `scheduled_time` every 2 to 8 weeks (2 Jun, 15 Jun, 6 Jul, 4 Aug, 20 Sep, 27 Oct, 2 Nov). For example, the 21:05:30 series runs 2 Jun to 18 Sep, then the same bus becomes 21:04:15 from 20 Sep | Main reason a "daily" bus shows a handful of samples. The exact time also only exists on one day type (weekday, Saturday or Sunday) |
| **Buses more than 20 minutes late are never recorded** | Maximum recorded delay is 1201 s. 112k rows fall between 15 and 20 minutes, then nothing above the cap | The worst delays are dropped, so averages look better than reality and counts fall on congested routes |
| **Unknown delays are stored as 0** | 425,291 rows at exactly 0 s against about 8k at each of ±1 to ±5 s, so roughly 10% of rows are placeholders. In the sample feed, 6% of stop updates carry an absolute `time` and no `delay` (read as 0), and 18% of trips are a single "stop 1, delay 0" update that gets carried to every later stop | Pads sample counts and pulls averages towards on-time |
| **Duplicates** | 1.9% of rows are a second reading of the same stop on the same day, on average 581 s apart (for example −11.1 min at 20:54, then 0.0 at 21:05) | Minor. Caused by the dedupe key having no trip and expiring after 5 minutes |
| **Midnight wrap** | 79 rows a week with delays around −86,200 s (−24 h) | Minor. Delays measured against the wrong service day |
| **Missed runs** | Every minute from 05:00 to 23:59 has writes, apart from one 55 minute gap | Not a significant cause |

Recording volume is steady at about 4M rows a week, so the job is not silently failing.

### Performance baseline

From Aspire (`/api/telemetry/spans`, 287 runs on 29 Nov): `cli.recorddelays` takes a median of 2.6 s
(p90 2.8 s, max 3.5 s) and runs every 60 s. The static schedule `SELECT` is the largest cost at about 1.1 s,
plus about 0.7 s loading it into ORM objects. There is plenty of headroom for a wider window.

## The plan

Stacked PRs, each reviewable alone and merged together:

1. **This write-up.**
2. **Record each passed stop once.** Replace the 60 second Due window with "predicted arrival passed in
   the last 5 minutes" and dedupe on `(trip_id, stop_sequence)` for 3 hours. Normalise delays that are a
   day out (±86,400 s). Fixes duplicates, the midnight wrap, and stops missed when a prediction jumps
   between polls.
3. **Lift the 20 minute late cap.** Load static stop times by the range of *predicted* arrivals that can
   be passing now: up to 2 hours late and 20 minutes early.
4. **Unknown delays are not zero.** When an update gives an absolute predicted time instead of a delay,
   derive the delay from the static schedule at import. Skip stops with no delay information, and skip
   delays carried forward from a "stop 1, delay 0" placeholder.
5. **Match history across timetable changes.** Read queries match the requested scheduled time within
   ±90 seconds and take the closest reading per day, so a timetable shift no longer starts the history
   from zero.

### Later (not in this stack)

- **Record on pass.** Drive recording from the realtime snapshot: keep the latest prediction per trip
  and stop, and write it when the stop drops out of the feed. That is close to an observed arrival time,
  and the cost scales with the feed rather than the national timetable.
- **Richer rows.** Add `trip_id`, `stop_sequence`, `service_date` and a source flag (exact, carried
  forward, absolute time) to `ts_stop_times`, so data quality can be filtered and audited.
- **Timescale housekeeping.** Add a composite `(route_code, stop_id, scheduled_time, "Timestamp")`
  index, turn on compression, and replace the `DELETE` cleanup with a retention policy.

## Queries used

Production Timescale (read only):

```sql
-- Delay cap and zero spike
SELECT max(delay_in_seconds), count(*) FILTER (WHERE delay_in_seconds = 0)
FROM ts_stop_times WHERE "Timestamp" > now() - interval '7 days';

-- Duplicate readings of the same stop and time on the same day
WITH g AS (
  SELECT route_code, stop_id, scheduled_time, "Timestamp"::date, count(*) AS n
  FROM ts_stop_times WHERE "Timestamp" > now() - interval '7 days' GROUP BY 1, 2, 3, 4)
SELECT sum(n) - count(*) AS extra_rows FROM g;

-- Timetable fragmentation for one stop
SELECT scheduled_time, min("Timestamp")::date, max("Timestamp")::date, count(*)
FROM ts_stop_times
WHERE route_code = '15' AND stop_id = '8220DB000299' AND scheduled_time BETWEEN '20:40' AND '21:20'
GROUP BY 1 ORDER BY 1;
```

Main Postgres, to confirm the feed-side numbers against the live snapshot (not yet run on production):

```sql
SELECT count(*) AS stop_updates,
       round(100.0 * avg((greatest(coalesce(arrival_delay, 0), coalesce(departure_delay, 0)) > 1200)::int), 1)
         AS pct_over_20min,
       round(100.0 * avg((arrival_delay IS NULL AND departure_delay IS NULL
                          AND schedule_relationship <> 'SKIPPED')::int), 1) AS pct_no_delay_field
FROM rt_stop_time;
```
