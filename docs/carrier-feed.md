# Carrier usage feed

Each carrier in Settings can be connected to a usage feed. SimGuard pulls
daily usage from it automatically, matches it to your SIMs and starts scoring.
Real carriers are not connected yet: a small mock service stands in for them.

```
Settings > Carriers > Usage feed
        |  save / test / sync now          daily background service
        v                                          |
SimGuard API  ---- GET /v1/usage/summary --->  carrier feed (mock today)
        |             X-Api-Key
        v
daily_usage  ->  import history ("carrier feed")  ->  scoring run (trigger "import")
```

## The feed contract

This is what a carrier must offer (the mock implements it). Everything is
JSON over HTTPS.

**Authentication.** Every request carries `X-Api-Key: <key>`. A missing or
wrong key is `401`. Each carrier has its own key and sees only its own SIMs.

### `GET /v1/usage/summary?date=YYYY-MM-DD&page=1&pageSize=500`

One row per ICCID for one day, paged (`pageSize` 1 to 1000, default 500).

```json
{
  "date": "2025-02-01",
  "page": 1,
  "pageSize": 500,
  "total": 334,
  "items": [
    {
      "iccid": "8925400000000000006",
      "date": "2025-02-01",
      "dataMb": 491.13,
      "voiceMinutes": 3.867,
      "sms": 4,
      "roamingMb": 0,
      "billedMb": 491.13,
      "downloadMb": 263.72,
      "uploadMb": 227.41,
      "dataSessionCount": 2,
      "dataDurationS": 478,
      "hotspotSessions": 0,
      "publicApnSessions": 0,
      "uniqueTowers": 1,
      "geoFlagCount": 0,
      "peakMb": 184.76,
      "offpeakMb": 306.37,
      "roamingSessions": 0,
      "tier": "professional",
      "voiceMinutesRemaining": 196.13,
      "smsRemaining": 131
    }
  ]
}
```

The first five fields (`dataMb`, `voiceMinutes`, `sms`, `roamingMb`,
`billedMb`) are the summary. The rest are the other columns of the daily usage
contract that scoring reads (`ml-service/docs/daily_usage_schema.md`). SimGuard
needs `iccid` and `dataMb`; any other field that is missing is stored as 0
(`downloadMb` and `billedMb` default to `dataMb`, `tier` to the SIM's tier).
The more of them a carrier supplies, the better the scores. `roamingMb` is
shown for completeness; SimGuard stores `roamingSessions` and `billedMb`.

A date the carrier has not published yet must be `404` with the body
`{ "code": "date_not_available", "message": "..." }`. SimGuard treats exactly
that as "caught up". Any other `404` is reported as a wrong address.

### `GET /v1/usage/sessions?iccid=&date=&page=&pageSize=`

Per-session rows for one SIM and day (`sessionId`, `startedAt`, `durationS`,
`type`, `downloadMb`, `uploadMb`, `apn`, `hotspot`, `cellTowerId`,
`callDestination`, `roaming`), paged like the summary. SimGuard does not call
it yet; the mock serves it so the drill-down can be built later. An ICCID of
another carrier returns an empty page.

### Errors SimGuard handles

| Answer | SimGuard does |
| ------ | ------------- |
| `401` | stops at once: "The carrier rejected the API key (401)." The cursor does not move. |
| `429` | waits `Retry-After` (or backs off 2, 4, 8 seconds), retries up to 4 times, then fails with the reason. |
| `5xx`, timeout, no connection | same retries, then fails with the reason. |
| `404 date_not_available` | the run ends successfully: caught up. |
| other `4xx` | fails with the status. |
| a day with no rows | the run ends without moving the cursor; the day is tried again next run. |

## The mock carrier service

Project: `backend/SimGuard.CarrierMock` (separate from the API, no database).
It reads the demo data from files and serves it with the carrier assignment of
`backend/scripts/import-demo-data.ps1`:

| File (in `CarrierMock:DataDir`) | Used for |
| ------------------------------- | -------- |
| `sims.csv` | ICCID and carrier of each SIM (each carrier gets its own slice) |
| `usage.csv` | the daily usage rows |
| `sim_mapping.csv` (optional) | `sim_id` to ICCID, for sessions |
| `../synthetic_cdr_sessions.csv` (optional, `CarrierMock:SessionsFile`) | session rows |

The default folder is `ml-service/data/import_samples`. Create the files first:
`venv/Scripts/python scripts/make_import_files.py` from `ml-service/`.

### Run it

```powershell
$env:CarrierMock__Keys__Safaricom = '<a key>'
$env:CarrierMock__Keys__Airtel    = '<another key>'
$env:CarrierMock__Keys__Telkom    = '<another key>'
dotnet run --project backend/SimGuard.CarrierMock --urls http://127.0.0.1:5391
```

A carrier without a configured key gets a random one, printed once at start.
Other settings: `CarrierMock__DataDir`, `CarrierMock__SessionsFile`, and the
release settings below. `CarrierMock__StartDate` still works (`last` releases
every day, a date releases the days up to it) but `MOCK_START_DAY` replaces it.

In Settings, Carriers, Usage feed, use the address `http://127.0.0.1:5391`
(plain http is accepted for localhost only) and the key of that carrier. The
hosted demo feed is `https://carrier.sim-guard.app` ([carrier-server.md](carrier-server.md)).

### Nightly release

The mock does not serve all of its data at once. A pointer,
`released_through_day`, says how many days of the data are released: day 1 is
the first date in `usage.csv`. A date after the pointer answers `404`
`date_not_available`, exactly what SimGuard treats as "the carrier has no data
for that day yet". Every night at `MOCK_RELEASE_TIME` in `MOCK_TIMEZONE` the
pointer moves on by one day.

| Setting (environment, mock.env) | Default | Meaning |
| ------------------------------- | ------- | ------- |
| `MOCK_START_DAY` | `80` (capped at the number of days) | days released at the very first start (80 of 90: 2025-01-01 to 2025-03-21) |
| `MOCK_RELEASE_TIME` | `01:00` | local time of the nightly release, `HH:mm` |
| `MOCK_TIMEZONE` | `Africa/Nairobi` | IANA zone of the release time |
| `MOCK_DATE_SHIFT_DAYS` | `0` | moves every served date forward by this many days; a multiple of 7, see Date shift |
| `MOCK_STATE_FILE` | `<data folder>/release-state.json` | where the pointer is kept; `/srv/carrier/state/release-state.json` on the carrier server |
| `MOCK_SCHEDULER_ENABLED` | `true` | `false` stops the nightly release (manual releases still work) |
| `MOCK_ADMIN_KEY` | none | key for the admin routes; without it any carrier key is accepted there |

A setting with a wrong value stops the mock at start with a message naming it.

**Persistence.** The pointer, the last nightly release and whether the end of
the data was logged are written to the state file after every change (to a
temporary file, then renamed). A restart or redeploy continues from it;
`MOCK_START_DAY` is used only when there is no state file yet.

**Missed nights.** If the mock was stopped over one or more release times, the
next start releases one day (for the most recent night), logs a warning with
the number of nights skipped, and continues with one day per night. It never
releases more than one day per night and never catches up several days at
once. The very first start releases nothing extra: it starts at
`MOCK_START_DAY` and waits for the next release time.

**End of the data.** When the last day is released the status becomes
`no more days`. The pointer stays on the last day (no loop back to day 1), a
later date answers `404` with the message "no more days, the data ends at ...",
and the mock logs "No more days ..." once (remembered in the state file).
`reset-pointer` starts it again.

**Date shift.** The demo data covers 2025-01-01 to 2025-03-31.
`MOCK_DATE_SHIFT_DAYS=N` serves day D as D + N: in the `date` query, the `date`
field of the rows and the session start times; the data itself is unchanged.
A multiple of 7 keeps the weekday of every row, which the weekend features of
the model depend on. `GET /admin/status` shows `suggestedDateShiftDays`, the
multiple of 7 that makes the newest released day yesterday.
Effect on SimGuard, checked against the importer and the scorer (not run end
to end): the shifted days import like any others, but SimGuard already holds
the unshifted history (2025-01-01 to 2025-03-21), so the first shifted day
starts a new run of consecutive days. Scoring needs 15 consecutive days per SIM
(`MlLimits.ScoreLookbackDays`), so the first 14 shifted days are imported but
not scored, unless the feed start date in Settings is set to the shifted first
day so the sync backfills the whole shifted history (at most 31 days per run,
so three runs for 80 days). The sync also stops at today in UTC, so a shift
that pushes released days into the future hides them until that date. Leave
the shift at 0 unless the demo needs current dates.

### Demo controls

Admin routes need the header `X-Admin-Key: <MOCK_ADMIN_KEY>` (or, when
`MOCK_ADMIN_KEY` is not set, `X-Api-Key` with any carrier key); otherwise `401`
`invalid_admin_key`. On the carrier server Caddy blocks `/admin` from outside,
so use the host scripts in `deploy/carrier/scripts/` ([carrier-server.md](carrier-server.md#release-pointer-and-demo-controls)).

| Call | Does |
| ---- | ---- |
| `GET /admin/status` | status (`releasing` or `no more days`), released days and dates, days left, next release (local and UTC), shift |
| `POST /admin/release-next-day` | releases one more day now; the nightly schedule is unchanged |
| `POST /admin/reset-pointer` `{ "day": 85 }` | sets the pointer (no body: back to `MOCK_START_DAY`) |
| `POST /admin/advance-day` | same as `release-next-day` (older name) |
| `POST /admin/set-date` `{ "date": "2025-02-10" }` | releases the days up to that data date |
| `POST /admin/fault` `{ "fault": "rate_limit", "count": 2 }` | turns a fault on |
| `POST /admin/reset` | turns every fault off |
| `GET /admin/state` | release status and faults |

Faults are off by default: `slow` (`delayMs`, default 3000), `server_error`
(500), `empty_day` (summary has no rows), `rate_limit` (429 with
`Retry-After: 1`). `count` makes a fault switch itself off after that many
requests, so a client that retries recovers; leave it out to keep the fault on
until `reset`.

### Demo script

On the carrier server (Session Manager), then in SimGuard as a SecurityOfficer:

1. `sudo deploy/carrier/scripts/status.sh`: note `releasedThroughDate` (2025-03-21 after the first start) and `nextReleaseAt`.
2. SimGuard, Settings, Carriers, Usage feed: Sync now. Expected: "Caught up: the carrier has no data for 2025-03-22 yet." (nothing imported, nothing scored).
3. `sudo deploy/carrier/scripts/release-next-day.sh`: `"status": "released"`, `releasedThroughDate` one day later.
4. Sync now again: one day imported; scoring for that day is queued at once (trigger `import`), so new alerts can appear within minutes.
5. Outage: stop the mock ([carrier-server.md](carrier-server.md#stopping-it-for-an-outage-demo)); Sync now shows the failure; start it again; Sync now recovers.
6. After the demo, only to replay the same days: `sudo deploy/carrier/scripts/reset-pointer.sh` (SimGuard keeps the imported days; re-imported rows are upserted, never doubled).

### Demo days

Four extra days after the demo data (2025-04-01 to 2025-04-04) for the 700 SIMs
the carrier serves. Ten SIMs misuse (3 sharing, 3 reselling, 2 ghost, 2 inactive
billing), so their alerts show in the demo: seven from day 1 and three from day 2.
Days 1 to 3 go in by CSV import, day 4 comes through the feed. The alert rule
needs 3 flagged or escalated days out of the last 5, so the seven alert after the
import and the three, which are bad on days 2, 3 and 4 only, get their alert when
day 4 is synced. Those three have no flagged or escalated day in the last two
history days nor on day 1.

From `ml-service/` (the output folder is git-ignored). The ten SIMs, their types
and start days are pinned in `scripts/demo_days_pins/`, so the sets are the same
on every run:

```powershell
venv/Scripts/python scripts/make_demo_days.py --days 4 --seed 2026 --misuse-from scripts/demo_days_pins/rehearsal-2026.csv --out ../deploy/data-pack-demo-days/rehearsal-2026
venv/Scripts/python scripts/make_demo_days.py --days 4 --seed 2027 --misuse-from scripts/demo_days_pins/defense-2027.csv --out ../deploy/data-pack-demo-days/defense-2027
```

| File | Use |
| ---- | --- |
| `demo_new_days_1_3.csv` | days 1 to 3, Imports, type usage |
| `demo_new_days_1_4_mock.csv` | all four days, appended to the mock's `usage.csv` |
| `demo_misuse_sims.csv` | the ten SIMs (ICCID, carrier, tier), their misuse type and start day |

Seed 2026 is the rehearsal set and seed 2027 the defense set. Both use the same
dates, so load only one set into a database; the other stays unloaded. With
`MOCK_DATE_SHIFT_DAYS` other than 0, pass the same number as `--shift-days`
(the CSV gets the served dates, the mock file keeps the data dates). The
history in SimGuard has to carry the same shift, which it does when it was
imported from the shifted feed (it then ends on 2025-03-31 plus the shift).
Then the new days are scored like unshifted ones; see "With a date shift" below.

**With a date shift (84 days on the carrier server).** The server serves the last data
day 2025-03-31 as 2025-06-23, SimGuard holds usage up to 2025-06-23 and the feed's next
request is 2025-06-24. Rebuild both sets with the same pins and seeds and `--shift-days 84`
(a multiple of 7, equal to `MOCK_DATE_SHIFT_DAYS`), from `ml-service/`:

```powershell
venv/Scripts/python scripts/make_demo_days.py --days 4 --seed 2026 --misuse-from scripts/demo_days_pins/rehearsal-2026.csv --shift-days 84 --out ../deploy/data-pack-demo-days/rehearsal-2026
venv/Scripts/python scripts/make_demo_days.py --days 4 --seed 2027 --misuse-from scripts/demo_days_pins/defense-2027.csv --shift-days 84 --out ../deploy/data-pack-demo-days/defense-2027
```

The CSV (`demo_new_days_1_3.csv`) then has 2025-06-24 to 2025-06-26, and the mock serves day 4
as 2025-06-27, with no gap after 2025-06-23. `demo_new_days_1_4_mock.csv` keeps the data dates
(2025-04-01 to 2025-04-04) and does not change with the shift. All `detected_on` dates below
move by the same 84 days (2025-04-01 is 2025-06-24, 2025-04-04 is 2025-06-27).

Does scoring depend on the date? Only on the order and the gaps of the days, not on the
calendar date. The features use row windows (past 7 and 14 rows, a 14 row slope; no weekday or
month feature in `feature_engineering.py` or `risk_scoring.py`), and the backend scores a SIM-day
only when the SIM has 15 consecutive usage days ending on it. So the history must be shifted as
a whole (it is: it ends on 2025-06-23). New days on a shifted calendar over unshifted history leave
a gap, and that is what stops scoring.

Checked on a throwaway database (Postgres 16 container, API, ML service on the Postgres reader,
mock with `MOCK_DATE_SHIFT_DAYS=84`) with the 700 SIM history imported with every date moved by
84 days (90 days, 2025-03-26 to 2025-06-23; scoring starts on the 15th day, 2025-04-09): 53200
scores and 107 alerts, the same as unshifted. All 56000 scores equal the offline unshifted scores of
the same data (largest difference 0.00005, no bucket differs), and the chosen SIMs have the same
bands as `evaluation.json`:

| Set | CSV days 1 to 3 (2025-06-24 to 06-26) | Sync, day 4 (2025-06-27) |
| --- | --- | --- |
| rehearsal 2026 | 8 new alerts, ids 108 to 115: the seven day-1 SIMs (25, 39, 126, 136, 137, 142, 300) and normal SIM 492, `detected_on` 2025-06-24 | 3 new alerts: id 116 SIM 180, id 117 SIM 481, id 118 SIM 20, `detected_on` 2025-06-27 |
| defense 2027 | 8 new alerts, ids 108 to 115: the seven day-1 SIMs and normal SIM 166; `detected_on` 2025-06-24 (SIMs 76, 132, 282), 2025-06-25 (5, 547), 2025-06-26 (48, 166, 386) | 3 new alerts: id 116 SIM 380, id 117 SIM 409, id 118 SIM 521, `detected_on` 2025-06-27 |

History alert ids 1 to 107 stayed, only `last_detected_on` moved (12 then 13 of them for the
defense set, 11 then 14 for rehearsal). The day-4 ids follow the order in which the three carrier
syncs were scored, so the order of ids 116 to 118 can differ between runs.

**Load them into the mock.** On the carrier server, then restart the mock (it
reads the files at start; the pointer file is kept):

```bash
sudo deploy/carrier/scripts/build-mock-data.sh --replace --extra-usage=/path/demo_new_days_1_4_mock.csv
```

The script refuses the file unless it has the header of `usage.csv`, only known
ICCIDs, no repeated (ICCID, date), a row for every SIM on every day, and dates
that follow the last day with no gap. The new days are days 91 to 94.

**Hold the pointer before the demo.** The nightly release walks into the new
days one per night, and SimGuard's own sync (01:30 Nairobi) would pull any
released day it has not got, so days 1 to 3 would arrive from the feed before the
CSV. Keep the new days hidden until the CSV is imported:

1. Switch the nightly release off. In `/srv/carrier/mock.env` set
   `MOCK_SCHEDULER_ENABLED=false` (the file is root only; never print it):

   ```bash
   grep -q '^MOCK_SCHEDULER_ENABLED=' /srv/carrier/mock.env \
     && sudo sed -i 's/^MOCK_SCHEDULER_ENABLED=.*/MOCK_SCHEDULER_ENABLED=false/' /srv/carrier/mock.env \
     || echo 'MOCK_SCHEDULER_ENABLED=false' | sudo tee -a /srv/carrier/mock.env >/dev/null
   sudo docker compose -p simguard-carrier -f /opt/simguard-carrier/deploy/carrier/docker-compose.yml up -d --force-recreate mock
   sudo /opt/simguard-carrier/deploy/carrier/scripts/status.sh   # "schedulerEnabled": false, "nextReleaseAt": null
   ```

   A disabled scheduler also skips the catch-up release at start. Caddy is not
   touched; the pointer file and the data are kept.
2. After loading the days (below), hold the pointer at day 90, the old end of the
   data (2025-03-31, served as 2025-06-23 with shift 84):
   `sudo deploy/carrier/scripts/reset-pointer.sh 90`. Day 93 also works, but then
   days 1 to 3 are visible to a sync before the CSV is in; use it only when
   SimGuard's feed is off or no 01:30 sync can happen before the import.
3. After the CSV import, show day 4: `sudo deploy/carrier/scripts/reset-pointer.sh 94`
   (with the pointer held at 93, `release-next-day.sh` does the same).

**Demo order.**

1. Imports: preview, then commit `demo_new_days_1_3.csv` as usage. Scoring starts by
   itself and the alerts of the seven SIMs that misuse from day 1 appear within minutes.
2. Tier recommendations, Run now (see "Tier recommendations in the demo" below). Optional.
3. `sudo deploy/carrier/scripts/reset-pointer.sh 94` (or `release-next-day.sh` from 93) releases day 94.
4. Settings, Carriers, Usage feed, Sync now, for each carrier.

Expected at step 4: days 1 to 3 are read again and counted `unchanged` (nothing
inserted or updated), day 4 is `inserted`, the scoring run covers 2025-06-27
only and three new alerts appear, the SIMs that start on day 2 (`detected_on`
2025-06-27). The alerts from the import keep their ids; only their
`last_detected_on` moves to 2025-06-27. The sync resumes after the carrier's last
synced date, so a cursor far behind re-reads older days too (31 days per run at
most).

**Tier recommendations in the demo.** Checked on a throwaway database with the defense set (history
shifted by 84, then CSV days 1 to 3), calling the real run (`POST /api/tier-recommendations/run`) and the ML
`/v1/recommend-tier` for the ten SIMs. Nothing was run on the live system, and the run after day 4 (the
feed) was not tried.

Before the demo: the Tier recommendations page (or `GET /api/tier-recommendations/status`) must show no last
run, or a next allowed date that is today or past. A run refuses to start (409) for 90 days after the last
run that did not fail, and the date counts from the server's clock, not the data dates. Do not run it on
history only in the live demo: that run leaves an open recommendation for almost every SIM, a run skips SIMs
that have one (132 of 700 were evaluated in the test), and it blocks the next run. A lone run is removed by
hand, `delete from tier_recommendation_runs where id = <id>;` (its recommendations go with it; undo an
applied tier by hand), because Option 2 above stops when it finds no CSV import.

Run it after step 1, once the scoring of the CSV has finished: about 30 seconds for 700 SIMs on the test
machine. It uses billing cycle 5 (2025-05-31 to 2025-06-29), which holds the history end and all four demo
days. On the test data, after the CSV: 700 SIMs evaluated, 565 recommendations (564 downgrades, 1 upgrade);
on history only: 568 (566 and 2). The ten SIMs, by their number in `demo_misuse_sims.csv` (the SIM ids in
the database differ). Forecast is the model's total for the cycle, in GB. A tier covers the forecast when
its bundle does: support 20 GB, professional 40, manager 60, field 100; the recommended tier is the
cheapest that covers it.

| SIM | Misuse | Tier | History only | After CSV days 1 to 3 | Why |
| --- | --- | --- | --- | --- | --- |
| 5 | sharing | support | no change, 4.7 GB | no change, 5.3 GB | already the cheapest tier |
| 48 | ghost | professional | downgrade to support, 5.3 | downgrade to support, 5.5 | forecast 5.5 GB fits 20 GB |
| 76 | inactive billing | field | downgrade to manager, 41.4 | downgrade to manager, 41.3 | 41.3 GB is over 40, fits 60 |
| 132 | reselling | professional | no change, 21.7 | no change, 20.3 | 20.3 GB is over 20, needs 40 |
| 282 | ghost | support | no change, 7.4 | no change, 7.0 | already the cheapest tier |
| 380 | inactive billing | support | no change, 5.9 | no change, 6.5 | already the cheapest tier |
| 386 | sharing | manager | downgrade to support, 16.0 | downgrade to support, 17.3 | 17.3 GB fits 20 GB |
| 409 | sharing | field | downgrade to professional, 29.8 | downgrade to professional, 30.5 | 30.5 GB fits 40 GB |
| 521 | reselling | manager | downgrade to support, 14.4 | downgrade to support, 15.1 | 15.1 GB fits 20 GB |
| 547 | reselling | manager | downgrade to support, 9.6 | downgrade to support, 9.7 | 9.7 GB fits 20 GB |

Six downgrades and four no change, with the same answer before and after the CSV for every one; no upgrade
and no insufficient history (every SIM has a full cycle of usage). The misuse does not move the forecast:
it is 1 to 3 days in a 30 day cycle, and from 2025-06-24 the run uses the day 25 checkpoint, which fits
days 0 to 24 of the cycle, so only demo day 1 (2025-06-24) enters it (from the code comment, not checked
after day 4). The forecasts move by 1.4 GB at most.

No SIM is "held because of an active misuse flag": that result does not exist. Neither the backend run nor
the ML service reads alerts. The kinds are upgrade, downgrade, no change and insufficient history; the last
two create nothing. So a SIM with an open alert still gets a recommendation: after day 3, SIMs 48, 76,
386 and 547 have an open downgrade next to their open alert. If the demo needs a held SIM, that is a new
rule, not a setting.

**What `detected_on` shows.** It is the day the alert rule first held, not the
first bad day. The rule needs at least 3 of the last 5 scored days flagged or
escalated, today included, and one of them flagged. Escalated normal days count,
so a SIM with two escalated days just before 2025-04-01 and a flagged day 1
already satisfies it on 2025-04-01. In the rehearsal set that is the case for all
seven SIMs that start on day 1 (and for one normal SIM), so the alerts of the
import show 2025-04-01 and those of the sync show 2025-04-04. Nothing in the
feed or the import changes this date later.

Checked on a throwaway database with the rehearsal set, the API, the ML service
(Postgres reader) and the mock (Safaricom, Airtel, Telkom), after importing the
700 SIM history (107 alerts): the import of days 1 to 3 inserted 2100 rows and
scored 2025-04-01 to 2025-04-03 (8 alerts created: the seven SIMs and one normal
SIM, alert ids 108 to 115, 39 updated). After releasing day 94 the sync (start
date 2025-04-01) gave `inserted` 234, 233, 233, `unchanged` 702, 699, 699,
`updated` 0; the two scoring runs it queued scored 2025-04-04 only, created 3
alerts (ids 116 to 118, `detected_on` 2025-04-04) and updated 14, ids 1 to 115
unchanged. The defense set was not loaded anywhere. Not run on the carrier
server.

**Reset after a demo run (back to history only).** After days 1 to 4 are in (CSV, then feed), SimGuard
can go back to "data up to 2025-06-23" to run the demo again. Nothing here was run on the live
system. Both options were run on a throwaway database; the backup and restore used the same
`pg_dump -Fc` and `pg_restore --no-owner --clean --if-exists --exit-on-error` commands as
`backup.sh` and `restore.sh`, but through plain Postgres, not through those scripts or the live
compose stack.

Which is safer. Option 1 (backup, restore) is safer for getting exactly the old state: it needs no
knowledge of which tables the demo touches, and `test-restore.sh` can prove the dump restores before the
demo. Its costs: it overwrites everything done in SimGuard since the dump (sign-ins, audit rows, any
other edit), the app is down while it runs, and if `pg_restore` stops half way the database is left
half rebuilt and you restore again. Option 2 (delete the rows) keeps everything else and is one
transaction (an error changes nothing), but it is only as complete as its list of tables and it rebuilds
`last_detected_on` by rule, so use it when Option 1 is not possible. Take a backup before either one.

Option 1, backup before, restore after (SimGuard server, from `/opt/simguard/deploy`; with several
organisations set `SIMGUARD_ORG=<slug>` first):

```bash
# Before the demo, while SimGuard is history only
scripts/backup.sh                               # prints "Backup written: <db>_<stamp>.dump"
scripts/test-restore.sh                         # proves the newest dump restores (throwaway db, dropped after)
source scripts/lib.sh
# a copy the daily rotation (newest 7 of <db>_*.dump) cannot delete:
dc exec -T postgres cp /backups/<that dump> /backups/history_only_2025-06-23.dump

# After the demo run: stop the app, restore over the live database, start it again
dc stop backend frontend ml
scripts/restore.sh history_only_2025-06-23.dump "$DB_NAME" --replace
dc up -d                                        # also re-applies the ML role grants (dbgrants)
```

The dump holds the accounts and the carrier feed settings, so both come back as they were (including
the feed's last synced date). It does not hold the Data Protection keys (volume `dpkeys`), which stay.
The ML role's grants after a restore (`dbgrants` on `up`) were not run.

Option 2, delete only what the demo added (same place; the app stopped so no sync or scoring runs):

```bash
cd /opt/simguard/deploy && source scripts/lib.sh
scripts/backup.sh
dc stop backend frontend ml
cat > /tmp/reset-history-only.sql <<'SQL'
\set ON_ERROR_STOP on
select min(started_at) as demo_start from import_runs where file_name = 'demo_new_days_1_3.csv' \gset
\if :{?demo_start}
\else
  \echo 'No import of demo_new_days_1_3.csv found: nothing to reset.'
  \quit
\endif
-- tier recommendation runs from the demo on: the CSV import time, or -v tier_since=2026-11-30T09:00:00Z
-- to also remove a run made earlier (for example one on history only, before the CSV)
\if :{?tier_since}
select :'tier_since'::timestamptz as tier_start \gset
\else
select :'demo_start'::timestamptz as tier_start \gset
\endif
begin;
-- 1. alerts opened by the demo
delete from alerts where detected_on > '2025-06-23';
-- 1b. tier recommendations: a tier applied since then goes back (the recommendation holds the old
--     tier), older recommendations applied or dismissed since then are open again, and the runs
--     since then are deleted (their recommendations go with them). No foreign key points at these.
update sims s set tier = r.current_tier
from (select distinct on (sim_id) sim_id, current_tier from tier_recommendations
      where status = 'applied' and applied_at >= :'tier_start' order by sim_id, id) r
where s.id = r.sim_id and s.tier <> r.current_tier;
update tier_recommendations set status = 'open', applied_at = null, applied_by_user_id = null,
       dismissed_at = null, dismissed_by_user_id = null
where status in ('applied', 'dismissed') and created_at < :'tier_start'
  and coalesce(applied_at, dismissed_at) >= :'tier_start';
delete from tier_recommendation_runs where started_at >= :'tier_start';
-- 2. older alerts the demo kept alive: last_detected_on back to the last day up to 2025-06-23 on which
--    the alert rule held (3 of the last 5 scored days not clear, one flag, the day itself not clear).
--    Needs risk_scores up to 2025-06-23, so it runs before step 3.
update alerts a set last_detected_on = r.d
from (
  select sim_id, max(date) as d from (
    select sim_id, date, bucket,
           count(*) filter (where bucket <> 'clear') over w as nc,
           count(*) filter (where bucket = 'flag') over w as fl
    from risk_scores where date <= '2025-06-23'
    window w as (partition by sim_id order by date rows between 4 preceding and current row)
  ) x
  where bucket <> 'clear' and nc >= 3 and fl >= 1
  group by sim_id
) r
where a.sim_id = r.sim_id and a.detected_on <= '2025-06-23' and a.last_detected_on > '2025-06-23';
-- 3. scores, then usage, after 2025-06-23
delete from risk_scores where date > '2025-06-23';
delete from daily_usage where date > '2025-06-23';
-- 4. the runs the demo made, and the feed's last synced date
delete from scoring_runs where requested_at >= :'demo_start';
delete from import_runs where started_at >= :'demo_start';
update carriers set last_sync_date = '2025-06-23' where last_sync_date > '2025-06-23';
-- 4b. next ids start again where the history ends, so a replay shows the same alert ids
select setval(pg_get_serial_sequence('alerts', 'id'), (select max(id) from alerts));
select setval(pg_get_serial_sequence('scoring_runs', 'id'), (select max(id) from scoring_runs));
select setval(pg_get_serial_sequence('import_runs', 'id'), (select max(id) from import_runs));
-- 5. all five counts must be 0 and newest_usage 2025-06-23, then commit
select (select count(*) from daily_usage where date > '2025-06-23') as usage_after,
       (select count(*) from risk_scores where date > '2025-06-23') as scores_after,
       (select count(*) from alerts where detected_on > '2025-06-23' or last_detected_on > '2025-06-23') as alerts_after,
       (select count(*) from carriers where last_sync_date > '2025-06-23') as carriers_after,
       (select count(*) from tier_recommendation_runs where started_at >= :'tier_start') as tier_runs_after,
       (select max(date) from daily_usage) as newest_usage;
commit;
SQL
psql_owner -d "$DB_NAME" < /tmp/reset-history-only.sql
rm /tmp/reset-history-only.sql
dc start backend frontend ml
```

Order and why: alerts first (nothing points at them), the `last_detected_on` repair before the
scores are deleted (it reads them), then scores and usage, then the runs, then the feed cursor. No
foreign key points at these tables. `audit_logs` and `auth_events` are not deleted (they record what
happened), so their counts stay higher than before the demo. The run rows are found by the upload of
`demo_new_days_1_3.csv`; keep that file name.

Tier recommendations are part of the reset. A tier run stores a run and one open recommendation per
SIM, and Apply changes `sims.tier`. Step 1b puts back the tier of every SIM whose recommendation was
applied since the CSV import, opens again any older recommendation applied or dismissed since then, and
deletes the runs started since then (their recommendations go with them). The cut is the time of the CSV
import. A run made before the import (for example one on history only, to compare) is older and stays; to
remove it too, add `-v tier_since=<UTC time before that run>` to the `psql_owner` command, for example
`psql_owner -d "$DB_NAME" -v tier_since=2026-11-30T09:00:00Z < /tmp/reset-history-only.sql`. A tier
changed by hand (`PATCH /api/sims/{id}/tier`) is not put back. Option 1 puts everything back as it was in
the dump, tier tables and `sims.tier` included.

`nextAllowedRunDate` (`GET /api/tier-recommendations/status`) is the start of the last run that did not
fail plus the interval (90 days or more), on the server's own clock, not the data dates. After Option 2 it
is empty when no earlier run is left, so Run now works again. If an older run is left (before the cut) it
stays at that run's start plus 90 days and Run now answers 409 until that run is removed with
`tier_since`. After Option 1 it is whatever the dump held: empty if no run existed when the backup was
taken. The `?force=true` shortcut works in Development only, so before a demo check that the status shows
no next date, or a past one.

Checked on the throwaway database after a defense run and again after a rehearsal run: the md5 of
every alert, risk score and usage row, and the row count of every data table, equal the history-only
state, and the replay gave the same alert ids 108 to 118. Only the audit and sign-in tables and the feed
settings and keys the test itself had added differed. Restoring the dump taken before the demo gave
the same counts and md5 values (one extra sign-in row, made between the counts and the dump).

Tier tables, checked on another throwaway database (defense set, history shifted by 84). Option 2 with the
default cut, after a run on history only, the CSV, a second run, and one recommendation applied from each
run plus one dismissed: the second run and its recommendation are gone, the two applied SIMs have their
old tier again, the older recommendations applied and dismissed are open again, the history run stays,
and `nextAllowedRunDate` stays 2027-02-28 (that run's start, 2026-11-30 on the test clock, plus 90 days)
with Run now answering 409. With `tier_since` before that run: no runs, no recommendations,
`nextAllowedRunDate` empty. After a clean run and one applied recommendation, the default cut leaves 0
runs, 0 recommendations, the tier back and `nextAllowedRunDate` empty. Option 1, restoring a dump taken
at history only after the CSV, a run and an apply: 0 runs, 0 recommendations, tier back, date empty. The
test scripts, not `restore.sh`, did the restore.

**Carrier mock reset and switching sets.** Back to the held state after a run:
`sudo deploy/carrier/scripts/reset-pointer.sh 90` (or `93`, see above). To go from the rehearsal set
to the defense set (or back), rebuild the mock data from the other set's file and restart the mock
(the pointer file is kept), then reset the pointer and reset SimGuard as above; the CSV to import is the
other set's `demo_new_days_1_3.csv`:

```bash
cd /opt/simguard-carrier
sudo deploy/carrier/scripts/build-mock-data.sh --replace --extra-usage=/tmp/demo_new_days_1_4_mock.csv
sudo docker compose -p simguard-carrier -f deploy/carrier/docker-compose.yml restart mock
sudo deploy/carrier/scripts/reset-pointer.sh 90
sudo deploy/carrier/scripts/status.sh      # dateShiftDays 84, schedulerEnabled false, releasedThroughDate 2025-06-23
```

`--replace` rebuilds `usage.csv` from the history, so the old set is gone. The two sets use the same
dates: load one at a time, and keep the defense set out of any database until the defense.

**Get the demo days onto the carrier server** (needed for `build-mock-data.sh --extra-usage`):

- From the repository: `deploy/carrier/scripts/build-mock-data.sh` (the `--extra-usage` option) and
  `deploy/carrier/scripts/append-usage.py` (new), both from commit `e6ff202`. Nothing else on the
  server changes (`prepare-data.py` and `lib.sh` are as on main).
- Not in the repository: the data file (`deploy/data-pack-demo-days/` is git-ignored).
- The deploy workflow only builds `main` (`git fetch origin main`, and the job runs on `main` only), so
  commits on a feature branch reach the server by merging to `main`, or by hand (last step below).
  `feat/delete-sim` is `main` plus six demo commits (compared with the local `origin/main`; run
  `git fetch` first), so a merge brings nothing else. A merge also triggers `deploy-simguard`, because
  `backend/` (a test file) and `ml-service/` (the demo script) change: it waits for approval in the
  `production` environment, and the code that runs does not change.

Cleanest way:

1. Push the branch, open a pull request to `main`, check that it lists only the demo files (seven),
   and merge it.
2. In Actions, approve or reject the `deploy-simguard` run (no functional change) and watch
   `deploy-carrier` go green. On the server: `git -C /opt/simguard-carrier log -1 --oneline` and
   `grep -c extra-usage /opt/simguard-carrier/deploy/carrier/scripts/build-mock-data.sh` (not 0).
3. Switch the nightly release off (see "Hold the pointer").
4. Put the data file on the server through Session Manager. On the laptop, in Git Bash:
   `gzip -9c deploy/data-pack-demo-days/rehearsal-2026/demo_new_days_1_4_mock.csv | base64 -w0 | split -b 30000 -d - part_`
   and `sha256sum` of the CSV. On the server, for each part in order:
   `cat >> /tmp/demo.b64 <<'EOF'`, paste the part, `EOF`. Then
   `base64 -d /tmp/demo.b64 | gunzip > /tmp/demo_new_days_1_4_mock.csv` and compare its `sha256sum`.
   The file is 357 KB, 112 KB gzipped. Run Command carries about 48 KB in this repository's helper
   and the instance role has no S3 access, so pasting is the way that needs no change. Pasting was
   not tried.
5. `sudo deploy/carrier/scripts/build-mock-data.sh --replace --extra-usage=/tmp/demo_new_days_1_4_mock.csv`,
   restart the mock, `reset-pointer.sh 90`, `status.sh` (see above), then
   `rm /tmp/demo.b64 /tmp/demo_new_days_1_4_mock.csv`.
6. Without merging: push the branch, then on the server
   `sudo git -C /opt/simguard-carrier fetch origin feat/delete-sim` and
   `sudo git -C /opt/simguard-carrier checkout FETCH_HEAD -- deploy/carrier/scripts/build-mock-data.sh deploy/carrier/scripts/append-usage.py`.
   The next deploy from `main` replaces them again (it checks `main` out with `--force`), so do
   steps 3 to 5 in the same sitting.

### Release time and SimGuard's schedule

Checked against `CarrierFeedWorker`, `CarrierFeedSync` and `ScoringScheduler`:

- The mock releases a day at 01:00 Nairobi time.
- SimGuard syncs every enabled feed once a day at `CarrierFeed:DailySyncTime`
  (default `01:30`) in `CarrierFeed:TimeZone` (default `Africa/Nairobi`), not
  in the server's clock zone. So a day released at 01:00 is imported at 01:30,
  before the 02:00 scoring run.
- The sync queues scoring (trigger `import`) for the SIMs and days it
  imported, right after the import. The daily scoring run at 02:00 Nairobi
  (`Scoring:DailyRunTimeNairobi`) does not sync, but it scores every SIM-day
  that is scorable and not scored yet, so it also covers a synced day whose
  import-triggered run failed or was not queued. A SIM-day is never scored
  twice (tested: `CarrierFeedScheduleDbTests`).
- One sync per slot: a feed is synced for a slot only if it has not synced
  since that slot. A Sync now after 01:30 counts as that night's sync; one
  before 01:30 does not.
- API down at 01:30: the first check after start (`StartupDelaySeconds`, 60
  seconds) runs one catch-up sync for every feed that has not synced since the
  last slot. Several missed nights still give one run, which continues from
  the last synced day (at most `MaxDaysPerRun` days). A restart after the
  slot's sync runs nothing again.
- A slot run that fails is not retried until the next slot (or Sync now).
- What Sync now does today:
  - **No new day** (the next date is after the pointer): the carrier answers
    `404` `date_not_available`; the run ends as succeeded with "Caught up: the
    carrier has no data for <date> yet."; no import history row, no scoring
    queued, and the last synced date stays where it was.
  - **The same day twice**: does not happen by itself, because a sync resumes
    at the day after the last synced date. If the start date is moved back so
    a day is pulled again, its rows are upserted (counted as unchanged when
    equal, never duplicated) and scoring is queued for that day again.

## SimGuard side

### Settings

On `GET /api/carriers` each carrier has additive fields: `feedBaseUrl`,
`feedEnabled`, `feedKeySet`, `feedStartDate`, `lastSyncDate`, `lastSyncStatus`
(`running`, `succeeded`, `failed`), `lastSyncAt`, `lastSyncMessage`.

| Endpoint | Policy | Does |
| -------- | ------ | ---- |
| `PUT /api/carriers/{id}/feed` | `OrgWrite` | saves `baseUrl`, `enabled`, `startDate` and optionally `apiKey` (left out: keep the saved key). Returns the carrier. 400 on a bad address, key or date. |
| `POST /api/carriers/{id}/feed/test` | `OrgWrite` | calls the summary for the last synced day (or the start day, or yesterday). Optional body `baseUrl`, `apiKey` tries unsaved values. Always 200 when the call was made: `{ ok, message, date }`. |
| `POST /api/carriers/{id}/feed/sync` | `OrgWrite` | starts a run in the background: 202 with the carrier (`lastSyncStatus: running`). 409 when one is running, 400 when no address or key is saved. |

Only the Security Officer can call them; the Auditor reads the status and gets
403 on the three writes.

**The key is write-only.** It is encrypted with ASP.NET Data Protection and
stored in `carrier_secrets`, behind `ICarrierSecretStore` (so AWS SSM
Parameter Store can replace it by registering another implementation). No
response, audit row or log line contains it; the API returns only
`feedKeySet`. The HTTP client does not follow redirects and logs no header
values. In production, persist and share the Data Protection key ring
(`DataProtection:KeysPath`, or your platform's store); without it a saved key
cannot be read after a restart or on a second instance; the sync then fails
with "The feed is not set up" until the key is saved again.

The address must be `https://` (no user info or query string); `http://` is
accepted only for loopback, or everywhere with `CarrierFeed:AllowInsecureHttp`.

### The importer

- Resumes the day after `lastSyncDate` per carrier. With no cursor it starts
  at `feedStartDate`, else 7 days ago. It goes day by day up to today (UTC),
  at most `MaxDaysPerRun` (31) days per run.
- Each day is saved in one transaction together with the cursor. A failure on
  day N leaves days before N imported and the cursor on the last good day.
- Rows are matched to the carrier's SIMs by ICCID. Unknown ICCIDs, and ICCIDs
  of SIMs that belong to another carrier, are counted as rejected, not as
  errors. Rows with no `dataMb`, a negative value, another date than asked, or
  no usable tier are rejected too.
- Upserts by (SIM, date): running a day twice adds no rows and changes nothing.
  Choosing a start date at or before the last synced day makes the next sync
  pull again from that day (a backfill or re-pull).
- One run per carrier at a time, across Sync now and the daily service.
- After rows are imported, a scoring run is queued (trigger `import`) for the
  imported SIMs and days, like a CSV usage import.
- Each run with new days, and every failed run, is a row in the import history
  (`GET /api/imports?source=carrier%20feed`): `source` "carrier feed",
  `carrierName`, `totalRows`, `validRows` (imported), `invalidRows` (rejected),
  `inserted`, `updated`, `unchanged`, and `message` for a failure. A run with
  nothing new is not recorded; the carrier's `lastSyncMessage` says "Caught up".
- A run left `running` by an API restart is marked failed at the next start.

### Settings (`CarrierFeed:` section)

| Key | Default | Meaning |
| --- | ------- | ------- |
| `Enabled` | true | runs the daily background service |
| `DailySyncTime` | 01:30 | local time (`HH:mm`) of the daily sync of every enabled feed; keep it before `Scoring:DailyRunTimeNairobi` (02:00) |
| `TimeZone` | Africa/Nairobi | IANA zone of `DailySyncTime`; the server's clock zone is not used; a wrong value (or a wrong `DailySyncTime`) stops the API at start with a message |
| `StartupDelaySeconds` | 60 | wait after start before the first check, which runs the catch-up sync if the last slot was missed |
| `RequestTimeoutSeconds` | 30 | per request |
| `MaxAttempts` | 4 | tries for 429, 5xx and timeouts |
| `RetryBaseDelayMs` | 2000 | first backoff, doubled each time |
| `MaxRetryDelaySeconds` | 30 | cap on any wait, also on `Retry-After` |
| `MaxDaysPerRun` | 31 | days pulled by one run |
| `PageSize` | 500 | summary page size |
| `DefaultLookbackDays` | 7 | first sync with no start date |
| `AllowInsecureHttp` | false | accept `http://` for non-loopback hosts |

Audit rows (category `organisation`, never the key): `carrier.feed_saved`
(`baseUrl`, `enabled`, `startDate`, `lastSyncDate`, `keySet`, `keyChanged`),
`carrier.feed_tested` (`ok`, `date`) and `carrier.feed_sync_requested`.

## Checklist for a real carrier

- [ ] The carrier offers a daily per-ICCID usage API (or file drop) and tells you
      when a day is final. Pick the sync time after that.
- [ ] Map its fields to the summary row: at least `iccid` and total MB. Ask for
      download, upload, session counts, towers, hotspot, roaming sessions and the
      remaining voice/SMS: scoring is better with them.
- [ ] Its API key arrives through a secure channel, is read-only, and can be
      rotated. Save it in Settings; never in the repo, chat or a ticket.
- [ ] The carrier signals "not published yet" and rate limits in a way that maps
      to `404 date_not_available` and `429` + `Retry-After`. If not, adapt
      `CarrierFeedClient`.
- [ ] If the real API differs from the contract above, add an adapter that
      produces `FeedRow`; keep the importer unchanged.
- [ ] Time zone: confirm which time zone the carrier uses for "a day".
- [ ] ICCID format matches yours (19 digits, no spaces or check digit differences).
- [ ] The feed address is `https://`, allowed through your firewall, and resolves
      from the API host. Consider restricting outgoing calls to known carrier hosts.
- [ ] Production: persist and share the Data Protection key ring, or move keys to
      SSM Parameter Store behind `ICarrierSecretStore`.
- [ ] Run one carrier with a start date a few days back, check the import history
      and the rejected count, then turn the daily switch on.
- [ ] Watch the first week: failed runs show in Settings and Imports with the reason.

## Smoke test

`backend/docs/carrier-feed-smoke.ps1` starts the mock itself and drives a
running Development API. See its header for the API settings and the accounts it
needs. Run it on a throwaway database, never on `simguard`.
