"""Preview a monthly CIZ query. Only --fetch connects to WRDS and saves new local files."""
import argparse
import hashlib
import json
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SQL = (HERE / "weekday_supplement.sql").read_text(encoding="utf-8").strip()
COLUMNS = [x.strip() for x in SQL.split("SELECT ", 1)[1].split("FROM crsp.", 1)[0].split(",")]


def month(x):
    return datetime.strptime(x, "%Y-%m").date()


def months(start, stop):
    while start < stop:
        end = date(start.year + start.month // 12, start.month % 12 + 1, 1)
        yield start, end
        start = end


def validate(df, start, stop):
    if df.empty or list(df.columns) != COLUMNS:
        raise ValueError("Empty or unexpected result")
    key = ["permno", "dlycaldt"]
    if df[key].isna().any().any() or df.duplicated(key).any():
        raise ValueError("Invalid primary key")
    dates = df.dlycaldt.dt.date
    if not ((dates >= start) & (dates < stop)).all():
        raise ValueError("Outside request")


def fetch(db, jobs, out):
    import pandas as pd

    schema = db.describe_table(library="crsp", table="stkdlysecuritydata")
    missing = set(COLUMNS) - set(schema["name"].str.lower())
    if missing:
        raise ValueError(f"WRDS columns not found: {sorted(missing)}")
    latest = db.raw_sql("SELECT MAX(dlycaldt) AS latest FROM crsp.stkdlysecuritydata").iloc[0, 0]
    if pd.isna(latest):
        raise ValueError("Source coverage unknown")
    print("Latest WRDS date in this account:", latest)
    for start, stop in jobs:
        dst = out / f"year={start.year}" / f"month={start.month:02d}"
        if dst.exists():
            raise FileExistsError(f"Will not overwrite {dst}")
        if start > pd.Timestamp(latest).date():
            raise ValueError("Requested month beyond source coverage")
        df = db.raw_sql(SQL, params={"start": start.isoformat(), "stop": stop.isoformat()},
                        date_cols=["dlycaldt", "dlyprevdt"], coerce_float=False)
        validate(df, start, stop)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dst.parent) as td:
            stage = Path(td) / "part"
            stage.mkdir()
            file = stage / "part-000.parquet"
            df.to_parquet(file, index=False, engine="pyarrow")
            info = {
                "source": "crsp.stkdlysecuritydata", "start": str(start), "stop_exclusive": str(stop),
                "n_rows": len(df), "observed_min": str(df.dlycaldt.min()), "observed_max": str(df.dlycaldt.max()),
                "source_latest": str(latest), "download_utc": datetime.now(timezone.utc).isoformat(),
                "sql_sha256": hashlib.sha256(SQL.encode()).hexdigest(),
                "parquet_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                "status": "extracted_pending_calendar_and_primary_reconciliation",
            }
            (stage / "manifest.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
            stage.rename(dst)
            print(dst, len(df))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--start", type=month, required=True)
    parser.add_argument("--stop", type=month, required=True)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args(argv)
    if args.stop <= args.start:
        parser.error("stop must exceed start")
    jobs = list(months(args.start, args.stop))
    print("Months:", len(jobs), "from", args.start, "to", args.stop, "(exclusive)")
    if not args.fetch:
        print("Preview only. No WRDS session or file created.")
        print(SQL)
        return
    import wrds

    db = wrds.Connection()
    try:
        fetch(db, jobs, HERE / "output/ciz_supplement")
    finally:
        db.close()


if __name__ == "__main__":
    main()
