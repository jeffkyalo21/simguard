#!/usr/bin/env python3
"""Append extra days to the mock's usage.csv. Used by build-mock-data.sh --extra-usage=FILE.

    python3 append-usage.py MOCK_DATA_DIR EXTRA_CSV

EXTRA_CSV has the header of usage.csv (iccid, date and the 18 daily columns), for example
demo_new_days_1_4_mock.csv from ml-service/scripts/make_demo_days.py, with data dates (the
mock applies MOCK_DATE_SHIFT_DAYS itself). Nothing is written unless every check passes:

    same header as usage.csv; every ICCID is in sims.csv; no (iccid, date) twice;
    the days follow the last day of usage.csv with no gap and no overlap;
    every day has a row for every SIM (a day with a missing SIM would be a gap).

The new rows are added to the end of usage.csv with CRLF line ends. The release pointer
counts distinct dates, so the new days become days 91, 92, ... and stay unreleased until the
pointer reaches them (docs/carrier-feed.md, Demo days). Standard library only.
"""

import csv
import sys
from datetime import date, timedelta
from pathlib import Path


def fail(message: str) -> None:
    sys.exit(f"append-usage: {message}")


def main() -> None:
    if len(sys.argv) != 3:
        fail("usage: append-usage.py MOCK_DATA_DIR EXTRA_CSV")
    folder, extra = Path(sys.argv[1]), Path(sys.argv[2])
    usage = folder / "usage.csv"
    if not usage.is_file() or not (folder / "sims.csv").is_file():
        fail(f"{folder} needs usage.csv and sims.csv")
    if not extra.is_file():
        fail(f"{extra} not found")

    with (folder / "sims.csv").open(newline="", encoding="utf-8") as f:
        sims = {r["iccid"] for r in csv.DictReader(f)}
    with usage.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader)
        last = max(date.fromisoformat(r[1]) for r in reader if r)
    with extra.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        if next(reader, None) != header:
            fail(f"{extra.name} must have the header of usage.csv: {','.join(header)}")
        rows = [r for r in reader if r]
    if not rows:
        fail(f"{extra.name} has no rows")

    seen: set[tuple[str, str]] = set()
    per_day: dict[date, int] = {}
    for n, r in enumerate(rows, start=2):
        if len(r) != len(header):
            fail(f"row {n}: {len(r)} values, expected {len(header)}")
        if r[0] not in sims:
            fail(f"row {n}: ICCID {r[0]} is not in sims.csv")
        if (r[0], r[1]) in seen:
            fail(f"row {n}: {r[0]} on {r[1]} is twice in the file")
        seen.add((r[0], r[1]))
        try:
            d = date.fromisoformat(r[1])
        except ValueError:
            fail(f"row {n}: date {r[1]!r} is not yyyy-mm-dd")
        per_day[d] = per_day.get(d, 0) + 1

    days = sorted(per_day)
    if days != [last + timedelta(days=i + 1) for i in range(len(days))]:
        fail(f"the days must follow the last day of usage.csv ({last}) one by one; got {days[0]} to {days[-1]} ({len(days)} days)")
    short = {d.isoformat(): n for d, n in per_day.items() if n != len(sims)}
    if short:
        fail(f"every day needs a row for each of the {len(sims)} SIMs; got {short}")

    with usage.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\r\n").writerows(rows)
    print(f"Appended {len(rows)} rows, {len(days)} days ({days[0]} to {days[-1]}) to {usage}.")


if __name__ == "__main__":
    main()
