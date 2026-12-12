"""Generate the historical US chip basket minus market spread for KRW research.

Usage from sigma-data with requirements-research.txt installed:
    python research/fx/crsp_semis.py --root ~/Projects/sigma-data/data --out /tmp/crsp.csv

The normalized CRSP history has no sector codes. Resolve a retrospective list of
chipmakers to the PERMNOs effective on 2018-12-31 once. Include former names
until exit, with no successor substitution. This is a hand-picked proxy, subject
to selection bias, not a sector index or a reconstructed investable portfolio.

Dates are observed US sessions. Returns are equal-weighted across valid daily
observations in each group (US common shares including chips for the market).
The CIZ total return includes distributions. Terminal payouts are not signals.
For New York noon analysis use only earlier US closes, with an extra publication
lag if requested. There are no historical vintage timestamps in the extract.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

import duckdb

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.derive.catalog import parquet_sql, sql_literal
from src.derive.events import DISTRIBUTION_EFFECT_MAP, RETURN_RULES
from src.derive.temporal import SessionCalendar


ANCHOR = date(2018, 12, 31)
CHIPS = tuple("ADI AMD AVGO INTC MCHP MU MXIM NVDA ON QCOM QRVO SWKS TXN XLNX".split())
FIELDS = ("date", "semi_ret", "market_ret", "semi_excess", "n_semi")
ELIGIBLE = """
    h.share_type='NS' AND h.security_type='EQTY' AND h.security_subtype='COM'
    AND h.us_incorporated_flag='Y' AND h.issuer_type IN ('ACOR','CORP')
    AND h.primary_exchange IN ('N','A','Q') AND h.trading_status_flag='A'
    AND h.conditional_type='RW'"""
# Reuse the CIZ signal gate. Numeric MV and invalid distribution codes must
# fail even when ret_total looks plausible. Exclude all terminal rows first.
DIST = ",".join(map(sql_literal, sorted(DISTRIBUTION_EFFECT_MAP)))
BAD_RETURN = " OR ".join(
    "(" + rule.format(d="d", known_dist=DIST) + ")" for _, _, rule in RETURN_RULES
)


def resolve_basket(db, names=CHIPS):
    """Resolve tickers only at the anchor. All remaining joins use PERMNO."""
    db.execute(f"""CREATE TEMP TABLE basket AS
        SELECT h.permno, h.ticker FROM history h WHERE {ELIGIBLE}
        AND ? BETWEEN h.valid_from AND COALESCE(h.valid_to, DATE '9999-12-31')
        AND h.ticker IN (SELECT unnest(?))""", [ANCHOR, list(names)])
    ids = db.execute("SELECT ticker, permno FROM basket").fetchall()
    if (sorted(t for t, _ in ids) != sorted(names) or
            len({i for _, i in ids if i is not None}) != len(names)):
        raise ValueError("Missing or ambiguous chip identifier on anchor date")


def aggregate(db):
    """Return only date-level aggregates. Stop on duplicated keys or joins."""
    if db.execute("""SELECT 1 FROM daily GROUP BY permno,date
                    HAVING permno IS NULL OR date IS NULL OR count(*)>1 LIMIT 1""").fetchone():
        raise ValueError("Missing or duplicate daily key")
    expected = db.execute("SELECT count(*) FROM daily").fetchone()[0]
    records = db.execute(f"""
        WITH pit AS (
            SELECT d.date, b.permno IS NOT NULL AS chip,
                   CASE WHEN {ELIGIBLE} AND d.delist_flag='N' AND NOT ({BAD_RETURN})
                        THEN d.ret_total END AS signal
            FROM daily d
            LEFT JOIN history h ON h.permno=d.permno AND
                d.date BETWEEN h.valid_from AND COALESCE(h.valid_to, DATE '9999-12-31')
            LEFT JOIN basket b ON d.permno=b.permno
        )
        SELECT date, avg(signal) FILTER (WHERE chip) AS semi_ret,
               avg(signal) AS market_ret, semi_ret - market_ret AS semi_excess,
               count(signal) FILTER (WHERE chip) AS n_semi,
               count(signal) AS n_market, count(*) AS n_rows
        FROM pit GROUP BY date ORDER BY date""").fetchall()
    if sum(row[-1] for row in records) != expected:
        raise ValueError("Overlapping effective security history")
    if not records or any(row[4] == 0 or row[5] == 0 for row in records):
        raise ValueError("Empty chip or market sample")
    return records


def source(folder, kind, digest):
    file = folder / "part-000.parquet"
    meta = (folder / "_SUCCESS.json").read_bytes()
    manifest = json.loads(meta)
    if manifest.get("schema_version") != 1 or kind not in Path(manifest["source"]).parts:
        raise ValueError(f"Unknown CRSP lineage in {folder}")
    digest.update(meta)
    with file.open("rb") as stream:
        digest.update(hashlib.file_digest(stream, "sha256").digest())
    return parquet_sql([file]), manifest


def build(root):
    base = Path(root) / "normalized/crsp"
    digest = hashlib.sha256()
    schedule = SessionCalendar("2019-01-01", "2025-12-31").sessions
    rows = []
    with duckdb.connect(config={"threads": 1}) as db:
        query, meta = source(base / "security_info", "stksecurityinfohist", digest)
        db.execute(f"CREATE TEMP TABLE history AS SELECT * FROM {query}")
        if db.execute("SELECT count(*) FROM history").fetchone()[0] != meta["rows"]:
            raise ValueError("Security history row count mismatch")
        resolve_basket(db)
        for year in range(2019, 2026):
            for month in range(1, 13):
                folder = base / f"daily/year={year}/month={month:02}"
                query, meta = source(folder, "stkdlysecurityprimarydata", digest)
                db.execute(f"CREATE OR REPLACE TEMP TABLE daily AS SELECT * FROM {query}")
                block = aggregate(db)
                dates = [r[0] for r in block]
                if (dates != [d for d in schedule if (d.year, d.month) == (year, month)]
                        or sum(r[-1] for r in block) != meta["rows"]
                        or dates[0].isoformat() != meta["min_date"]
                        or dates[-1].isoformat() != meta["max_date"]):
                    raise ValueError(f"Calendar or manifest mismatch in {folder}")
                rows.extend(block)
    return rows, digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="sigma-data data root")
    parser.add_argument("--out", type=Path, required=True, help="New local CSV path")
    args = parser.parse_args()
    out = args.out.resolve()
    if any(out.is_relative_to((args.root / k).resolve()) for k in ("raw", "normalized")):
        parser.error("Choose an output outside raw and normalized source trees")
    rows, source_hash = build(args.root)
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        writer.writerows(row[:len(FIELDS)] for row in rows)
    print(json.dumps(dict(first=rows[0][0], last=rows[-1][0], dates=len(rows),
                          n_chip_range=[min(r[4] for r in rows), max(r[4] for r in rows)],
                          n_market_range=[min(r[5] for r in rows), max(r[5] for r in rows)],
                          input_rows=sum(r[-1] for r in rows), source_sha256=source_hash),
                     default=str))


if __name__ == "__main__":
    main()
