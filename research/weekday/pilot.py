"""Measure US common stock weekday effects with local CIZ inputs only."""
import argparse
from dataclasses import dataclass
from pathlib import Path

import duckdb
import exchange_calendars as xc
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "output"
ROOT = HERE.parents[1]
YEARS = range(2002, 2026)
PERIODS = [(2002, 2025), (2002, 2009), (2010, 2019), (2020, 2025), (2019, 2025)]


def output_dir(root, out):
    out = Path(out).resolve()
    for tree in (ROOT, Path(root)):
        if out.is_relative_to((tree / "data").resolve()):
            raise ValueError("Choose an output path outside the input data tree")
    out.mkdir(exist_ok=True, parents=True)
    return out


def setup(root):
    c = duckdb.connect(config={"threads": 3, "memory_limit": "640MB", "preserve_insertion_order": False})
    base = (Path(root) / "data/normalized/crsp").resolve()
    c.read_parquet(str(base / "daily/year=*/month=*/*.parquet"), hive_partitioning=True).create_view("d")
    c.read_parquet(str(base / "security_info/**/*.parquet")).create_view("h")
    c.execute("""CREATE TEMP TABLE hist AS
      SELECT permno, valid_from, coalesce(valid_to, DATE '9999-12-31') valid_to,
        (share_type='NS' AND security_type='EQTY' AND security_subtype='COM'
         AND us_incorporated_flag='Y' AND issuer_type IN ('ACOR','CORP')
         AND primary_exchange IN ('N','A','Q') AND trading_status_flag='A'
         AND conditional_type='RW') common_stock FROM h""")
    dates = c.sql("""SELECT DISTINCT date FROM d
                     WHERE date BETWEEN '2000-01-01' AND '2025-12-31' ORDER BY date""").df().date
    sessions = pd.DatetimeIndex(dates)
    expected = xc.get_calendar("XNYS", start="2000-01-01", end="2025-12-31").sessions
    if not sessions.equals(expected):
        raise ValueError(f"Unexpected or missing XNYS sessions: {sessions.symmetric_difference(expected)[:10]}")
    return c, sessions


def panel(c, dates):
    # Only valid nonterminal observations. Do not impose future eligibility on labels.
    df = c.execute("""SELECT d.date, d.permno, d.ret_total::DOUBLE r,
           coalesce(h.common_stock AND d.price_raw>=5 AND d.volume_raw_shares>0, false) eligible
      FROM d LEFT JOIN hist h ON d.permno=h.permno AND d.date BETWEEN h.valid_from AND h.valid_to
      WHERE d.date BETWEEN ? AND ? AND d.year BETWEEN ? AND ?
        AND d.ret_missing_flag='NA' AND d.price_flag='TR' AND d.delist_flag='N'
        AND d.ret_total>=-1 AND isfinite(d.ret_total)
        AND d.distribution_return_flag IN ('C1','C2','CS','F1','M2','MU','N1','NA','NO','O1','P1','S1','S2','T1')
      """, [dates[0].date(), dates[-1].date(), dates[0].year, dates[-1].year]).df()
    if df.duplicated(["date", "permno"]).any() or df.permno.isna().any():
        raise ValueError("Missing or duplicate historical security key")
    # This memory optimization never removes a stock eligible on any signal date.
    df = df[df.permno.isin(df.loc[df.eligible, "permno"].unique())]
    i = dates.get_indexer(df.date)
    # Stable column order also makes floating-point market averages reproducible.
    j, permnos = pd.factorize(df.permno, sort=True)
    if not len(i) or i.min() < 0:
        raise ValueError("Panel and session calendar do not align")
    shape = (len(dates), len(permnos))
    r = np.full(shape, np.nan)
    eligible = np.zeros(shape, bool)
    r[i, j] = df.r
    eligible[i, j] = df.eligible
    return r, eligible


@dataclass
class CrossSection:
    date: pd.Timestamp
    base: np.ndarray
    move: np.ndarray
    placebo: np.ndarray
    direction: np.ndarray
    wrong_direction: np.ndarray
    vol20: np.ndarray
    ret: np.ndarray
    target: np.ndarray


def sections(dates, r, eligible):
    """Yield scores for all eligible stocks before dropping unobserved labels."""
    days = dates.dayofweek.to_numpy()
    market = np.nanmean(np.where(eligible, r, np.nan), axis=1)
    if not np.isfinite(market).all():
        raise ValueError("No eligible market on at least one session")
    observed = np.isfinite(r)
    # Missing data contribute to neither counts nor sums. No return imputation.
    state = np.stack([observed, np.where(observed, np.abs(r), 0.),
                      np.where(observed, r - market[:, None], 0.)], axis=1)
    byday = np.zeros((5, 3, r.shape[1]))
    for i in range(252):
        byday[days[i]] += state[i]
    for s in range(253, len(dates)):
        # Decision after s−1 close. 252 observed calendar sessions end at s−2.
        if s > 253:
            byday[days[s-254]] -= state[s-254]
            byday[days[s-2]] += state[s-2]
        d = days[s]
        wrong = (d + 1) % 5
        n, a, e = byday.sum(axis=0)
        recent = r[s-21:s-1]
        m20 = np.mean(abs(recent), axis=0)
        ok = (eligible[s-2] & (n >= 210) & (a > 0) & (m20 > 0)
              & (byday[d, 0] >= 35) & (byday[wrong, 0] >= 35))
        typical = a[ok] / n[ok]

        def weekday(k):
            count, absolute, excess = byday[k][:, ok]
            return ((absolute / typical - count) / (count + 50),
                    (excess - count * e[ok] / n[ok]) / (count + 50))

        move, direction = weekday(d)
        placebo, wrong_direction = weekday(wrong)
        ret = r[s, ok]
        yield CrossSection(dates[s], typical / m20[ok], move, placebo, direction, wrong_direction,
                           recent[:, ok].std(axis=0, ddof=1), ret, np.abs(ret) / m20[ok])


def year_sections(c, sessions, year):
    loc = np.flatnonzero(sessions.year == year)
    if not len(loc) or loc[0] < 253:
        raise ValueError(f"Missing required history for {year}")
    dates = sessions[loc[0]-253:loc[-1]+1]
    yield from sections(dates, *panel(c, dates))


def evaluate(x):
    use = np.isfinite(x.ret)
    if use.sum() <= 50:
        raise ValueError(f"Insufficient labels on {x.date}")
    scores = np.column_stack([x.target, x.ret, x.move, x.placebo, x.base,
                              x.base * (1 + x.move), x.direction, x.wrong_direction, x.vol20])
    rho = np.corrcoef(pd.DataFrame(scores[use]).rank(method="average").to_numpy().T)
    return dict(date=x.date, dow=x.date.weekday(), signals=len(use), labels=use.sum(),
                move=rho[0, 2], placebo=rho[0, 3], move_delta=rho[0, 2]-rho[0, 3],
                base=rho[0, 4], adjusted=rho[0, 5], adjusted_delta=rho[0, 5]-rho[0, 4],
                direction=rho[1, 6], wrong_direction=rho[1, 7], direction_delta=rho[1, 6]-rho[1, 7],
                vol20_ret=rho[1, 8], cs_median_abs=np.median(abs(x.ret[use])), cs_mean_ret=x.ret[use].mean())


def hac(x, lag=20):
    """Bartlett Newey-West standard error of a daily mean."""
    u = np.asarray(x) - np.mean(x)
    v = u @ u + 2 * sum((1 - k / (lag + 1)) * (u[:-k] @ u[k:]) for k in range(1, min(lag+1, len(u))))
    return np.sqrt(v) / len(u)


def summary(df):
    for lo, hi in PERIODS:
        g = df.loc[df.date.dt.year.between(lo, hi)]
        gap = np.zeros(len(g))
        for key, mask in [("all", g.dow >= 0)] + [(str(k), g.dow == k) for k in range(5)]:
            block = g[mask]
            for name in df.columns[4:]:
                # Retain session spacing when computing uncertainty for a weekday subgroup.
                m = block[name].mean()
                influence = (g[name] - m) * mask / mask.mean()
                if key in ("0", "4") and name == "vol20_ret":
                    gap += (-1 if key == "0" else 1) * influence.to_numpy()
                yield [lo, hi, key, name, len(block), block.signals.sum(), block.labels.sum(), m, hac(influence)]
        yield [lo, hi, "Fri-Mon", "vol20_ret", len(g), None, None,
               g.loc[g.dow == 4, "vol20_ret"].mean() - g.loc[g.dow == 0, "vol20_ret"].mean(), hac(gap)]


def run(root, out):
    out = output_dir(root, out)
    c, sessions = setup(root)
    rows = []
    try:
        for year in YEARS:
            rows.extend(evaluate(x) for x in year_sections(c, sessions, year))
            print(year, len(rows), flush=True)
    finally:
        c.close()
    df = pd.DataFrame(rows)
    if df.isna().any().any():
        raise ValueError("Undefined daily statistics")
    result = pd.DataFrame(summary(df), columns=["lo", "hi", "dow", "measure", "days", "signals",
                                                "labels", "mean", "hac20_se"])
    df.to_csv(out / "daily.csv", index=False)
    result.to_csv(out / "summary.csv", index=False)
    print(result[result.dow.isin(["all", "Fri-Mon"])].to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    options = parser.parse_args()
    run(options.root, options.out)
