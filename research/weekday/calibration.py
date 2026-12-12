"""Calibrate daily rank models once through 2019, then freeze for 2020–25."""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

if __package__:
    from .pilot import OUTPUT, ROOT, YEARS, hac, output_dir, setup, year_sections
else:
    from pilot import OUTPUT, ROOT, YEARS, hac, output_dir, setup, year_sections


def zrank(x):
    t = pd.DataFrame(x).rank(method="average").to_numpy()
    scale = t.std(axis=0)
    if not np.all(scale > 0):
        raise ValueError("Cannot standardize a constant score")
    return (t - t.mean(axis=0)) / scale


def observations(section):
    # A missing label must not change the signal ranks of any stock.
    x = zrank(np.column_stack([section.base, section.move, section.placebo]))
    observed = np.isfinite(section.target)
    return x[observed], zrank(section.target[observed]).ravel()


def fit(moment, idx):
    # Intercept, baseline, one weekday tilt. Each training date carries the same weight.
    cols = [0, 1, idx]
    return np.linalg.solve(moment[np.ix_(cols, cols)], moment[cols, 4])


def split(sessions):
    first_test = sessions[sessions.year == 2020][0]
    last_fit = sessions[sessions.get_loc(first_test) - 2]
    return last_fit, first_test


def evaluate(date, x, y, match, wrong, check):
    pred_m = match[0] + x[:, [0, 1]] @ match[1:]
    pred_w = wrong[0] + x[:, [0, 2]] @ wrong[1:]
    rank = zrank(np.column_stack([x, pred_m, pred_w]))
    base, move, placebo, m, p = rank.T @ y / len(y)
    if not np.allclose([base, move, placebo], [check.base, check.move, check.placebo], atol=1e-9, rtol=0):
        raise ValueError(f"Pilot rank IC mismatch on {date}")
    corr = rank[:, 0] @ rank[:, 1] / len(y)
    partial = (move - corr * base) / np.sqrt((1 - base**2) * (1 - corr**2))
    return dict(date=date, labels=len(y), base=base, match=m, wrong=p,
                m_base=m-base, p_base=p-base, m_p=m-p, partial=partial)


def run(root, out):
    out = output_dir(root, out)
    ref = pd.read_csv(out / "daily.csv", parse_dates=["date"]).set_index("date")
    c, sessions = setup(root)
    last_fit, first_test = split(sessions)
    stats = np.zeros((5, 5))
    records = []
    n_train = n_labels = 0
    try:
        if not ref.index.equals(sessions[sessions.year >= 2002]):
            raise ValueError("Run pilot.py for the same input first")
        for year in YEARS:
            if year == 2020:
                match = fit(stats, 2)
                wrong = fit(stats, 3)
                print("Fit through", last_fit, "dates", n_train, "labels", n_labels, flush=True)
            for section in year_sections(c, sessions, year):
                date = section.date
                check = ref.loc[date]
                x, y = observations(section)
                if len(section.base) != check.signals or len(y) != check.labels:
                    raise ValueError(f"Pilot coverage mismatch on {date}")
                if date <= last_fit:
                    z = np.column_stack([np.ones(len(y)), x, y])
                    stats += z.T @ z / len(y)
                    n_train += 1
                    n_labels += len(y)
                elif date >= first_test:
                    records.append(evaluate(date, x, y, match, wrong, check))
            print(year, flush=True)
    finally:
        c.close()
    df = pd.DataFrame(records)
    if not np.isfinite(df.iloc[:, 1:]).all().all() or len(df) != (ref.index >= first_test).sum():
        raise ValueError("Invalid calibration evaluation")
    rows = []
    for year in ["2020-25", *range(2020, 2026)]:
        block = df if isinstance(year, str) else df[df.date.dt.year == year]
        for col in df.columns[2:]:
            m = block[col].mean()
            se = hac(block[col].to_numpy())
            rows.append([year, len(block), block.labels.sum(), col, m, se, m-1.96*se, m+1.96*se])
    summary = pd.DataFrame(rows, columns=["period", "days", "labels", "measure", "mean", "hac20_se", "lo95", "hi95"])
    coeff = pd.DataFrame([match, wrong], index=["match", "wrong"], columns=["intercept", "base", "tilt"])
    coeff.to_csv(out / "aux_coefficients.csv")
    df.to_csv(out / "aux_daily.csv", index=False)
    summary.to_csv(out / "aux_summary.csv", index=False)
    print(summary.to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    options = parser.parse_args()
    run(options.root, options.out)
