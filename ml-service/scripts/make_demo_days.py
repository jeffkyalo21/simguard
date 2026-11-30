"""Build new demo days of usage for the existing SIMs.

Usage, from ml-service/:

    venv/Scripts/python scripts/make_demo_days.py --days 4 --seed 2026 --misuse-sims 10 --out DIR
                                                  [--shift-days N] [--sim-offset 0] [--sim-count 700]
                                                  [--misuse-from FILE]

The SIMs are the ones the carrier mock serves and the main organisation holds:
the first 700 sim_ids (offset 0, count 700), the slice built by
deploy/carrier/scripts/build-mock-data.sh. ICCIDs come from make_import_files.py.

Dates continue the day after the last date of the generator data
(synthetic_cdr_daily_agg.csv). Those are data dates, the ones in the mock's
usage.csv. The mock serves day D as D + MOCK_DATE_SHIFT_DAYS, so --shift-days
(default: the MOCK_DATE_SHIFT_DAYS environment variable, else 0) moves the dates
of the CSV import file by the same amount. A shift other than 0 leaves a gap
after the history already in SimGuard, which makes the new days unscorable
(docs/carrier-feed.md, Date shift).

Each SIM gets a normal day built from its own last 30 days and its tier, with
the method of notebooks/synthetic_cdr_generator.ipynb and a new seed:

    baseline   mean of log(total_mb / weekday factor) over its normal days of the
               last 30 (days inside a labelled misuse episode are left out; with
               fewer than 10 left the tier mean is used)
    weekday    0.5 on Saturday and Sunday, 1.0 otherwise
    noise      AR(1), phi 0.4, sigma 0.15, continuing from the SIM's last residual
    sessions   Poisson(5) per day, Dirichlet volume split, Beta(7, 3) download share,
               hours, towers, geo jumps, hotspot, public APN, roaming, voice and SMS
               with the generator's rates; allowances are tracked per month

Misuse: --misuse-sims SIMs (seeded pick among those with no misuse episode in the last 20
days of the history; 3 sharing, 3 reselling, 2 ghost, 2 inactive billing for 10) misuse from
their start day (1 unless pinned) to the last new day, with the generator's own signature per type:

    unauthorized_sharing   volume x 2.5, hotspot on 65% of sessions
    data_reselling         + Uniform(500, 3000) MB on 30% of days, sessions between 20:00 and 02:00
    ghost_usage            5 MB a day
    inactive_billing       0 MB, billed 90% of the bundle / 18 a day

--misuse-from FILE (sim_id,type[,start_day]) pins the SIMs and their start day, to replace one that
does not flag or to start a SIM on day 2 so that its alert appears only after the last day.
The pins of the demo sets are in scripts/demo_days_pins/.

Files written to --out (all with the 20 columns of backend/docs/imports.md, iccid
in place of sim_id, CRLF line ends):

    demo_new_days_1_{N-1}.csv        days 1 to N-1, dates shifted: the CSV import
    demo_new_days_1_{N}_mock.csv     all N days, data dates: appended to the mock's usage.csv
    demo_misuse_sims.csv             the chosen SIMs, their misuse type and start day
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import make_import_files as base  # noqa: E402  (ICCIDs, column names, CSV writer)

LABELS = base.ML_SERVICE_ROOT / "data" / "synthetic_cdr_labels.csv"
MAPPING = base.DEFAULT_OUT / "sim_mapping.csv"

HISTORY_DAYS = 30
MIN_BASELINE_DAYS = 10
RECENT_EPISODE_DAYS = 20  # a SIM with a misuse episode this close to the end is not picked for misuse

# Generator parameters (synthetic_cdr_generator.ipynb, cells 10, 14, 16, 18, 20, 24).
TIER_PARAMS = {
    "field": {"bundle_gb": 100, "mean_mb": 1250},
    "manager": {"bundle_gb": 60, "mean_mb": 750},
    "professional": {"bundle_gb": 40, "mean_mb": 500},
    "support": {"bundle_gb": 20, "mean_mb": 250},
}
VOICE_SMS = {
    "field": {"calls": 6.53, "sms": 5.10, "voice_allow": 500, "sms_allow": 340},
    "manager": {"calls": 3.92, "sms": 3.06, "voice_allow": 300, "sms_allow": 205},
    "professional": {"calls": 2.61, "sms": 2.04, "voice_allow": 200, "sms_allow": 135},
    "support": {"calls": 1.31, "sms": 1.02, "voice_allow": 100, "sms_allow": 70},
}
AR1_PHI, AR1_SIGMA = 0.40, 0.15
AVG_SESSIONS = 5
MEAN_CALL_S = 102.9
TOWERS = [(-1.2921, 36.8219), (-1.3031, 36.7073), (-1.2195, 36.8870), (-1.3667, 36.7667), (-1.2639, 36.8010),
          (-1.2400, 36.9000), (-1.3172, 36.8272), (-1.2833, 36.8167), (-1.1765, 36.9640), (-1.3741, 36.6544)]
VEL_FLAG_KMH = 900.0
P_SAME_TOWER, P_GEO = 0.85, 0.005
Q_EPISODE_LEN = {"unauthorized_sharing": 14, "data_reselling": 10, "ghost_usage": 20, "inactive_billing": 18}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def read_history(sim_ids: set[int]) -> tuple[dict[int, list[dict]], date]:
    by_sim: dict[int, list[dict]] = {s: [] for s in sim_ids}
    last = date.min
    with base.SOURCE.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d = date.fromisoformat(r["date"])
            last = max(last, d)
            sim = int(r["sim_id"])
            if sim in by_sim:
                by_sim[sim].append(r)
    for rows in by_sim.values():
        rows.sort(key=lambda r: r["date"])
    return by_sim, last


def read_episodes(first_date: date) -> dict[int, list[tuple[date, date, str]]]:
    episodes: dict[int, list[tuple[date, date, str]]] = {}
    with LABELS.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            episodes.setdefault(int(r["sim_id"]), []).append(
                (first_date + timedelta(days=int(r["start_day"])), first_date + timedelta(days=int(r["end_day"])), r["category"]))
    return episodes


def weekday_factor(d: date) -> float:
    return 0.5 if d.weekday() >= 5 else 1.0


class Sim:
    """What one SIM carries from day to day."""

    def __init__(self, sim_id: int, tier: str, history: list[dict], episodes: list[tuple[date, date, str]], seed: int):
        self.sim_id, self.tier = sim_id, tier
        self.rng = np.random.default_rng([seed, sim_id])
        last30 = history[-HISTORY_DAYS:]
        misuse = lambda d: any(a <= d <= b for a, b, _ in episodes)  # noqa: E731
        normal = [r for r in last30 if not misuse(date.fromisoformat(r["date"])) and float(r["total_mb"]) > 0]
        if len(normal) >= MIN_BASELINE_DAYS:
            logs = [math.log(float(r["total_mb"]) / weekday_factor(date.fromisoformat(r["date"]))) for r in normal]
            self.baseline = math.exp(sum(logs) / len(logs))
            last = last30[-1]
            ld = date.fromisoformat(last["date"])
            ok = not misuse(ld) and float(last["total_mb"]) > 0
            self.eps = math.log(float(last["total_mb"]) / (weekday_factor(ld) * self.baseline)) if ok else 0.0
        else:
            self.baseline, self.eps = float(TIER_PARAMS[tier]["mean_mb"]), 0.0
        self.towers = [int(t) for t in self.rng.choice(len(TOWERS), size=3, replace=False)]
        self.prev_local = 0
        self.prev_ts: datetime | None = None
        self.last_ts: datetime | None = None  # last data session of the previous day, by time
        self.prev_xy: tuple[float, float] | None = None
        self.voice_cum = 0.0
        self.sms_cum = 0
        self.month = None
        self.history = history

    def month_start(self, d: date) -> None:
        """Month-to-date voice and SMS so far, from the history rows of the same month."""
        if self.month == (d.year, d.month):
            return
        self.month = (d.year, d.month)
        same = [r for r in self.history if r["date"][:7] == f"{d.year:04d}-{d.month:02d}" and date.fromisoformat(r["date"]) < d]
        self.voice_cum = sum(float(r["voice_minutes_used"]) for r in same)
        self.sms_cum = sum(int(r["sms_count"]) for r in same)


def simulate_day(sim: Sim, d: date, misuse: str | None = None) -> dict:
    """One SIM-day, with the generator's session model. misuse is a generator category or None."""
    rng, tier = sim.rng, sim.tier
    eta = float(rng.normal(0, AR1_SIGMA))
    sim.eps = AR1_PHI * sim.eps + eta
    volume = sim.baseline * weekday_factor(d) * math.exp(sim.eps)
    billed = volume
    if misuse == "unauthorized_sharing":
        volume = billed = volume * 2.5
    elif misuse == "data_reselling":
        burst = float(rng.uniform(500, 3000)) if rng.random() < 0.30 else 0.0
        volume = billed = volume + burst
    elif misuse == "ghost_usage":
        volume = billed = 5.0
    elif misuse == "inactive_billing":
        volume = 0.0
        billed = TIER_PARAMS[tier]["bundle_gb"] * 1000 * 0.9 / Q_EPISODE_LEN[misuse]

    n = max(1, int(rng.poisson(AVG_SESSIONS)))
    vols = [volume] if n == 1 else list(volume * rng.dirichlet(np.ones(n)))
    hours = np.sort(rng.uniform(20, 26, n) % 24) if misuse == "data_reselling" else np.sort(rng.uniform(7, 22, n))
    base_ts = datetime(d.year, d.month, d.day)
    hotspot_p = 0.65 if misuse == "unauthorized_sharing" else 0.03

    sessions = []  # (ts, lat, lon, mb, apn_public, hotspot, duration, tower_id)
    for i in range(n):
        scheduled = base_ts + timedelta(hours=float(hours[i]))
        anomaly = i > 0 and sim.prev_ts is not None and bool(rng.random() < P_GEO)
        if anomaly:
            cur = int(rng.choice([k for k in range(3) if k != sim.prev_local]))
            dist = haversine_km(*TOWERS[sim.towers[sim.prev_local]], *TOWERS[sim.towers[cur]])
            ts = min(scheduled, sim.prev_ts + timedelta(hours=dist / (VEL_FLAG_KMH * float(rng.uniform(1.2, 3.0)))))
        else:
            elapsed = float(hours[i]) if sim.prev_ts is None else max((scheduled - sim.prev_ts).total_seconds() / 3600.0, 1 / 3600.0)
            if rng.random() < P_SAME_TOWER or elapsed < 0.5:
                cur = sim.prev_local
            else:
                cur = int(rng.choice([k for k in range(3) if k != sim.prev_local]))
            ts = scheduled
        dl_frac = float(rng.beta(7, 3))
        dl, ul = round(vols[i] * dl_frac, 4), round(vols[i] * (1.0 - dl_frac), 4)
        public = rng.random() < 0.08
        hotspot = int(rng.random() < hotspot_p)
        duration = max(10, int(rng.lognormal(math.log(300), 0.5)))
        roaming = int(rng.random() < 0.005)
        tower = sim.towers[cur]
        sessions.append((ts, *TOWERS[tower], dl, ul, public, hotspot, duration, tower, roaming))
        sim.prev_local, sim.prev_ts = cur, ts

    # Geo flags: velocity between consecutive data sessions by time, as in the generator's daily aggregate.
    flags, prev_ts, prev_xy = 0, sim.last_ts, sim.prev_xy
    for s in sorted(sessions, key=lambda s: s[0]):
        if prev_ts is not None and prev_xy is not None:
            hrs = max((s[0] - prev_ts).total_seconds() / 3600.0, 1 / 3600.0)
            flags += int(haversine_km(*prev_xy, s[1], s[2]) / hrs > VEL_FLAG_KMH)
        prev_ts, prev_xy = s[0], (s[1], s[2])
    sim.last_ts, sim.prev_xy = prev_ts, prev_xy

    peak = sum(s[3] + s[4] for s in sessions if 7 <= s[0].hour <= 19)
    allmb = sum(s[3] + s[4] for s in sessions)
    roaming = sum(s[9] for s in sessions)

    vs = VOICE_SMS[tier]
    calls = [max(1, int(rng.exponential(MEAN_CALL_S))) for _ in range(int(rng.poisson(vs["calls"])))]
    n_sms = int(rng.poisson(vs["sms"]))
    for _ in range(len(calls) + n_sms):  # roaming counts every event type
        rng.integers(0, 3)  # tower pick, keeps the draw order of the generator close
        roaming += int(rng.random() < 0.005)
    sim.month_start(d)
    voice = round(sum(calls) / 60.0, 3)
    sim.voice_cum += voice
    sim.sms_cum += n_sms

    dl_sum, ul_sum = sum(s[3] for s in sessions), sum(s[4] for s in sessions)
    return {
        "total_download_mb": round(dl_sum, 4), "total_upload_mb": round(ul_sum, 4),
        "data_session_count": n, "data_duration_s": sum(s[7] for s in sessions),
        "hotspot_sessions": sum(s[6] for s in sessions), "public_apn_sessions": sum(int(s[5]) for s in sessions),
        "unique_towers": len({s[8] for s in sessions}), "geo_flag_count": flags,
        "peak_mb": round(peak, 4), "offpeak_mb": round(allmb - peak, 4), "total_mb": round(allmb, 4),
        "roaming_sessions": roaming, "billed_mb": round(billed, 4), "tier": tier,
        "voice_minutes_used": voice, "sms_count": n_sms,
        "voice_minutes_remaining": round(vs["voice_allow"] - sim.voice_cum, 2),
        "sms_remaining": int(vs["sms_allow"] - sim.sms_cum),
    }


# 3 sharing, 3 reselling, 2 ghost, 2 inactive billing for 10 SIMs; other counts repeat this order.
MISUSE_ORDER = ["unauthorized_sharing"] * 3 + ["data_reselling"] * 3 + ["ghost_usage"] * 2 + ["inactive_billing"] * 2


def pick_misuse(ids: list[int], episodes, history_end: date, count: int, seed: int) -> dict[int, tuple[str, int]]:
    """Seeded pick of SIMs with no misuse episode in the last RECENT_EPISODE_DAYS days of the history."""
    cutoff = history_end - timedelta(days=RECENT_EPISODE_DAYS - 1)
    clean = [s for s in ids if all(b < cutoff for _, b, _ in episodes.get(s, []))]
    if count > len(clean):
        sys.exit(f"Only {len(clean)} SIMs are free of recent misuse; --misuse-sims {count} is too many.")
    chosen = np.random.default_rng([seed, 99_999]).choice(clean, size=count, replace=False)
    return {int(s): (MISUSE_ORDER[i % len(MISUSE_ORDER)], 1) for i, s in enumerate(chosen)}


def read_plan(path: Path, ids: list[int]) -> dict[int, tuple[str, int]]:
    with path.open(newline="", encoding="utf-8") as f:
        plan = {int(r["sim_id"]): (r["type"], int(r.get("start_day") or 1)) for r in csv.DictReader(f)}
    bad = [s for s in plan if s not in ids] + [t for t, _ in plan.values() if t not in Q_EPISODE_LEN]
    if bad:
        sys.exit(f"{path} has SIMs outside the served set or unknown types: {bad}")
    return plan


def load_mapping(sim_ids: list[int], tiers: dict[int, str]) -> dict[int, dict[str, str]]:
    mapping = base.load_mapping(MAPPING, tiers)  # the saved sim_mapping.csv when it exists, else derived
    return {s: mapping[s] for s in sim_ids}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=4)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--misuse-sims", type=int, default=10)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--shift-days", type=int, default=int(os.environ.get("MOCK_DATE_SHIFT_DAYS") or 0))
    ap.add_argument("--sim-offset", type=int, default=0)
    ap.add_argument("--sim-count", type=int, default=700)
    ap.add_argument("--misuse-from", type=Path, default=None, help="CSV with sim_id,type[,start_day] to use instead of a seeded pick")
    args = ap.parse_args()
    if args.days < 2:
        sys.exit("--days must be at least 2 (days 1 to N-1 go to the CSV, day N to the feed).")
    if args.shift_days % 7:
        sys.exit("--shift-days must be a multiple of 7, as MOCK_DATE_SHIFT_DAYS is.")

    rows_all, tiers = base.read_source()
    ids = sorted(tiers)[args.sim_offset:args.sim_offset + args.sim_count]
    if not ids:
        sys.exit("--sim-offset and --sim-count select no SIMs.")
    history, last = read_history(set(ids))
    mapping = load_mapping(ids, tiers)
    days = [last + timedelta(days=i + 1) for i in range(args.days)]
    first_date = min(date.fromisoformat(r["date"]) for r in rows_all)
    episodes = read_episodes(first_date)

    if args.misuse_from:
        plan = read_plan(args.misuse_from, ids)
    else:
        plan = pick_misuse(ids, episodes, last, args.misuse_sims, args.seed) if args.misuse_sims else {}
    sims = {s: Sim(s, tiers[s], history[s], episodes.get(s, []), args.seed) for s in ids}
    out_rows: list[tuple[int, date, dict]] = []
    for s in ids:
        kind, start = plan.get(s, (None, 1))
        for n, d in enumerate(days, 1):
            out_rows.append((s, d, simulate_day(sims[s], d, kind if n >= start else None)))

    args.out.mkdir(parents=True, exist_ok=True)
    header = ["iccid", "date", *base.USAGE_FIELDS]
    shift = timedelta(days=args.shift_days)

    def line(s: int, d: date, vals: dict, offset: timedelta) -> list:
        return [mapping[s]["iccid"], (d + offset).isoformat(), *(vals[c] for c in base.USAGE_FIELDS)]

    csv_days = set(days[:-1])
    n_csv = base.write_csv(args.out / f"demo_new_days_1_{args.days - 1}.csv", header,
                           (line(s, d, v, shift) for s, d, v in out_rows if d in csv_days))
    n_mock = base.write_csv(args.out / f"demo_new_days_1_{args.days}_mock.csv", header,
                            (line(s, d, v, timedelta(0)) for s, d, v in out_rows))
    n_plan = base.write_csv(args.out / "demo_misuse_sims.csv", ["sim_id", "iccid", "carrier", "tier", "type", "start_day"],
                            ([s, mapping[s]["iccid"], mapping[s]["carrier"], tiers[s], *plan[s]] for s in sorted(plan)))
    print(f"SIMs {ids[0]} to {ids[-1]} ({len(ids)}), seed {args.seed}, history ends {last}")
    print(f"data dates {days[0]} to {days[-1]}; CSV dates {days[0] + shift} to {days[-2] + shift} (shift {args.shift_days})")
    print(f"demo_new_days_1_{args.days - 1}.csv {n_csv} rows; demo_new_days_1_{args.days}_mock.csv {n_mock} rows -> {args.out}")
    print(f"demo_misuse_sims.csv {n_plan} SIMs: " + ", ".join(f"{t} {sum(v[0] == t for v in plan.values())}" for t in Q_EPISODE_LEN))


if __name__ == "__main__":
    main()
