"""Build a new, local snapshot of the public daily FRED series. Never overwrites."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
from urllib.parse import urlencode
from urllib.request import urlopen

import pandas as pd

if __package__:
    from .prepare import FX, US, fingerprint
else:
    from prepare import FX, US, fingerprint


def parse(raw, key, grid):
    df=pd.read_csv(io.BytesIO(raw),na_values=".")
    if len(df.columns)!=2 or df.columns[0].lower() not in ("date","observation_date") or df.columns[1]!=key:
        raise ValueError(f"Unexpected FRED response for {key}")
    dates=pd.to_datetime(df.iloc[:,0],format="%Y-%m-%d",errors="raise")
    s=pd.Series(pd.to_numeric(df[key],errors="raise").to_numpy(),index=dates,name=key)
    if s.index.has_duplicates or not s.index.is_monotonic_increasing or not grid.isin(s.index).all():
        raise ValueError(f"Incomplete dates for {key}. Choose an end date already published by all sources.")
    return s.reindex(grid)


def pull(folder, start, end):
    grid=pd.bdate_range(start,end,name="date")
    if grid.empty or folder.exists():
        raise ValueError("Use a valid interval and a new snapshot directory")
    folder.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        staging=Path(tmp)/"snapshot"
        files=staging/"source"
        files.mkdir(parents=True)
        meta={"fetched_utc":datetime.now(timezone.utc).isoformat(),"series":{}}
        for kind,keys in (("h10",FX),("us",US)):
            parts=[]
            for key in keys:
                url="https://fred.stlouisfed.org/graph/fredgraph.csv?"+urlencode(
                    {"id":key,"cosd":start,"coed":end})
                with urlopen(url,timeout=45) as response:
                    raw=response.read()
                f=files/f"{key}.csv"
                f.write_bytes(raw)
                series=parse(raw,key,grid)
                parts.append(series)
                meta["series"][key]={"url":url,"sha256":fingerprint(f),"valid":int(series.count())}
            pd.concat(parts,axis=1).to_csv(staging/f"{kind}.csv",index_label="date",na_rep=".")
        (staging/"source.json").write_text(json.dumps(meta,indent=2),encoding="utf-8")
        staging.rename(folder)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",required=True,type=Path)
    p.add_argument("--start",default="2019-01-01")
    p.add_argument("--end",default="2026-12-04")
    opts=p.parse_args()
    pull(opts.out,opts.start,opts.end)
