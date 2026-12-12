"""Normalize public series and align explanatory changes to NY noon observations.

The FX rows are observed, same-day H.10 spot returns, published weekly.
The panel is for historical attribution. It is not an executable PIT feed.
No download, authentication or network operation occurs in this script.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

FX = dict(DEXKOUS="KRW", DEXCHUS="CNY", DEXJPUS="JPY", DEXUSEU="EUR",
          DEXUSUK="GBP", DEXCAUS="CAD", DEXSZUS="CHF", DEXTAUS="TWD", DEXSIUS="SGD")
US = ["DGS3", "VIXCLS", "NASDAQSOX", "SP500"]


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_frame(path, columns, weekdays=True):
    a = pd.read_csv(path, index_col="date", na_values=["."], dtype={"date": str})
    a.index = pd.to_datetime(a.index, format="%Y-%m-%d", errors="raise")
    if list(a) != list(columns) or a.empty or not a.index.is_monotonic_increasing or not a.index.is_unique:
        raise ValueError(f"Unexpected columns, order or duplicate date in {path.name}")
    if weekdays and not a.index.equals(pd.bdate_range(a.index.min(), a.index.max())):
        raise ValueError(f"Missing weekday row (keep holidays as explicit nulls) in {path.name}")
    a = a.astype(float)
    if np.isinf(a.values).any():
        raise ValueError(f"Non-finite observation in {path.name}")
    return a


def sheet_rows(path):
    if path.suffix.lower() == ".csv":
        raw = path.read_bytes()
        try:
            txt = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            txt = raw.decode("cp949")
        return list(csv.reader(io.StringIO(txt), delimiter="\t" if txt.count("\t") > txt.count(",") else ","))
    return pd.read_excel(path, header=None, dtype=str, keep_default_na=False).values.tolist()


def compact(v):
    return re.sub(r"[\s()\[\]_.%-]", "", str(v)).lower()


def day(v):
    s = str(v).strip().replace(" 00:00:00","").rstrip(".")
    if re.fullmatch(r"20\d\d[./-]?\d\d[./-]?\d\d", s):
        return pd.Timestamp(re.sub(r"\D","",s))
    return None


def display_millions(s):
    """Npay's public KRX display is rounded. Never infer missing digits."""
    text = re.sub(r"[\s,원]", "", str(s)).replace("−","-")
    m = re.fullmatch(r"([+-]?)(?:(\d+)조)?(?:(\d+)억)?(?:(\d+)만)?",text)
    if text == "0":
        return 0.
    if not m or not any(m.groups()[1:]):
        raise ValueError(f"Unexpected Korean amount {s!r}")
    sign,jo,eok,man=m.groups()
    return (-1 if sign=="-" else 1)*(int(jo or 0)*1e6+int(eok or 0)*100+int(man or 0)/100)


def read_korean(path, kind):
    """Handle ECOS horizontal or vertical and KRX daily trend exports."""
    rows = sheet_rows(path)
    if kind=="krx" and rows and rows[0]==["date","foreign_display"]:
        data=[(day(r[0]),display_millions(r[1])) for r in rows[1:] if r]
        if not data or any(d is None for d,_ in data):
            raise ValueError("Invalid Npay date")
        return pd.DataFrame(data,columns=["date",kind]).set_index("date")[kind]
    def value_name(cell):
        k = compact(cell)
        if kind=="ecos":
            return ("국고채3년" in k or "국고채권3년" in k or k in ("ktb3","kr3y","datavalue"))
        return k.startswith(("외국인합계","외국인순매수")) or k in ("외국인","foreignnet","foreignnetkrw")
    header = " ".join(str(c) for row in rows[:5] for c in row[:15])
    if kind=="krx" and any(t in header for t in ("거래량","수량","코스닥","KOSDAQ","순매도","천주")):
        raise ValueError(f"Expected KOSPI net trading VALUE in {path.name}")
    pairs = []
    for pos, row in enumerate(rows[:35]):
        choices = [i for i,c in enumerate(row) if value_name(c)]
        dates = [i for i,c in enumerate(row) if compact(c) in ("날짜","일자","시점","거래일자","date","time","기간","통계시점","일시")]
        if kind=="krx" and len(choices)==1 and compact(row[choices[0]])=="외국인":
            if any(compact(c)=="기타외국인" for c in row):
                raise ValueError("Select the KRX foreign total (uncheck 상세보기). "
                                 "The two rounded subgroups may not equal the reported total.")
        if len(choices)==1 and len(dates)==1:
            a,b=dates[0],choices[0]
            if kind=="krx":
                totals = [i for i,c in enumerate(row) if compact(c)=="전체"]
                for r in rows[pos+1:]:
                    if len(r)>a and day(r[a]) is not None:
                        for j in totals:
                            if j>=len(r) or float(str(r[j]).replace(",",""))!=0:
                                raise ValueError(f"Nonzero or missing market total. Check net purchases in {path.name}")
            pairs = [(day(r[a]),r[b]) for r in rows[pos+1:] if len(r)>max(a,b) and day(r[a]) is not None]
            if pairs:
                break
        if kind=="ecos":
            cols = [(i,day(c)) for i,c in enumerate(row) if day(c) is not None]
            if len(cols)>1:
                found = [r for r in rows[pos+1:] if any(value_name(c) for c in r[:cols[0][0]])]
                if len(found)==1:
                    pairs = [(d,found[0][i]) for i,d in cols if i<len(found[0])]
                    break
    if not pairs:
        raise ValueError(f"Unrecognized {kind} export {path.name}. Expected date,kr3y or date,foreign_net.")
    parsed=[]
    for d,v in pairs:
        s=str(v).strip().replace(",","").replace("−","-").rstrip("%")
        if s in ("","-","..",".","…","NA","nan"):
            parsed.append((d,np.nan))
        else:
            value=float(s)
            if not np.isfinite(value) or (kind=="ecos" and not -5<value<35):
                raise ValueError(f"Check unit or missing code for {d} in {path.name}")
            parsed.append((d,value))
    return pd.DataFrame(parsed,columns=["date",kind]).set_index("date")[kind]


def import_series(paths, kind):
    series = pd.concat([read_korean(p,kind) for p in paths]).sort_index()
    if (series.groupby(level=0).nunique(dropna=False)>1).any():
        raise ValueError(f"Conflicting {kind} values on overlapping dates. Check units.")
    return series[~series.index.duplicated()]


def prior(frame, when, lag=1):
    """Strictly earlier dated release proxies. Never carry beyond source end."""
    frame = frame.dropna()
    pos = frame.index.searchsorted(when, side="left")-lag
    if frame.empty or lag<1:
        raise ValueError("Missing source or invalid lag")
    t = frame.iloc[np.maximum(pos,0)].copy()
    t["asof"] = t.index
    t.index = when
    good = (pos>=0) & (when<=frame.index[-1]+pd.Timedelta(days=4)) & (
        (when-t["asof"]).dt.days <= 7+lag)
    return t.where(good, axis=0)


def align(h10, us, chips, kr, extra_lag=0):
    if extra_lag not in (0,1):
        raise ValueError("extra_lag must be 0 or 1")
    px=h10.dropna().rename(columns=FX).copy()
    if (px<=0).any().any() or (us[["SP500","VIXCLS","NASDAQSOX"]]<=0).any().any():
        raise ValueError("Invalid nonpositive quote")
    px[["EUR","GBP"]] = 1.0/px[["EUR","GBP"]]
    out=px.pct_change(fill_method=None)*1e4
    out["prior"]=px.KRW.shift()
    out["spot"]=px.KRW
    lag=1+extra_lag
    def join(df, key):
        z=prior(df,out.index,lag)
        out[key+"_asof"]=z.pop("asof")
        return z
    vix=join(us[["VIXCLS"]],"vix").VIXCLS
    out["risk"]=np.log(vix).diff()*1e4
    rates=join(us[["DGS3"]],"us3").DGS3
    out["us_rate"]=rates.diff()*100
    idx=join(us[["NASDAQSOX","SP500"]],"indices").pct_change(fill_method=None)*1e4
    out["sox_spread"]=idx.NASDAQSOX-idx.SP500
    out["sp500"]=idx.SP500
    if chips is not None:
        if (chips.isna().any().any() or (chips.n_semi<1).any() or
                (chips[["market_ret","semi_ret"]] <= -1).any().any() or
                not np.allclose(chips.semi_ret-chips.market_ret,chips.semi_excess,atol=1e-12,rtol=0)):
            raise ValueError("Invalid CRSP basket")
        # Compound each leg independently over the US closes within a noon-to-noon interval.
        levels = (1+chips[["semi_ret","market_ret"]]).cumprod()
        legs=join(levels,"crsp").pct_change(fill_method=None)*1e4
        out["chips"]=legs.semi_ret-legs.market_ret
        out["market"]=legs.market_ret
        out.loc[out.index>chips.index.max(),["market","chips","crsp_asof"]]=np.nan
    if "ecos" in kr:
        korea=join(kr["ecos"].to_frame(),"kr3").ecos
        out["rate_gap"]=((rates-korea)*100).diff()
        out.loc[out.index>kr["ecos"].index.max()+pd.Timedelta(days=1),"rate_gap"]=np.nan
        # Mask long gaps in partial exports, including a gap in the level at the left endpoint.
    if "krx" in kr:
        # Aggregate only newly observed flows. A missing print is not a new net purchase.
        x=kr["krx"].dropna()
        s=join(x.cumsum().to_frame(),"flow").krx
        out["flow"]=s.diff().where(out.flow_asof.ne(out.flow_asof.shift()))
        out.loc[out.index>x.index.max()+pd.Timedelta(days=1),"flow"]=np.nan
        # Alternative descriptive specification: same-calendar-date Seoul flow.
        # Only pair fresh prints, never fill a market holiday with the previous print.
        same=prior(x.cumsum().to_frame(), out.index+pd.Timedelta(days=1),lag)
        same.index=out.index
        out["seoul_print_date"]=same["asof"]
        out["seoul_flow"]=same.krx.diff().where(same["asof"].ne(same["asof"].shift()))
        out.loc[out.index>x.index.max(),"seoul_flow"]=np.nan
    for col in out.filter(regex="_asof$"):
        if (out[col].dropna().index <= pd.DatetimeIndex(out[col].dropna())).any():
            raise AssertionError("Close leaked into noon observation")
    return out.iloc[1:]


def build(folder, raw, output, extra_lag=0):
    files = [raw/"h10.csv",raw/"us.csv"]
    h10=load_frame(files[0],FX)
    us=load_frame(files[1],US)
    if not h10.index.equals(us.index):
        raise ValueError("FRED snapshots must cover identical dates")
    cp = folder/"derived/crsp/us_chips.csv"
    chips=None
    if cp.is_file():
        files.append(cp)
        chips=load_frame(cp,["semi_ret","market_ret","semi_excess","n_semi"],False)
    kr={}
    for kind in ("ecos","krx"):
        parts=sorted(p for p in (folder/"imports"/kind).glob("*") if p.suffix.lower() in (".csv",".xlsx",".xls") and not p.name.startswith("~"))
        if parts:
            kr[kind]=import_series(parts,kind)
            files.extend(parts)
    panel=align(h10, us, chips, kr, extra_lag)
    if output.resolve().is_relative_to(raw.resolve()):
        raise ValueError("Keep generated files outside raw")
    meta={"purpose":"retrospective attribution, current vintage, no exact release timestamps",
          "prior_close_lag":1+extra_lag, "raw_h10":len(h10),"raw_us":len(us),
          "complete_h10":len(h10.dropna()), "crsp_dates":0 if chips is None else len(chips),
          "domestic":{k:{"rows":len(s),"first":str(s.index.min().date()),"last":str(s.index.max().date())} for k,s in kr.items()},
          "sources":{str(p.relative_to(folder)) if p.is_relative_to(folder) else p.name:fingerprint(p) for p in files},
          "n_nonmissing":panel.count().to_dict()}
    output.mkdir(parents=True,exist_ok=False)
    for name,frame in {"fx":h10,"us":us,**kr}.items():
        frame.to_csv(output/f"normalized_{name}.csv", index_label="date")
    panel.to_csv(output/"aligned.csv",index_label="date")
    meta["panel_sha256"]=fingerprint(output/"aligned.csv")
    (output/"manifest.json").write_text(json.dumps(meta,indent=2,ensure_ascii=False),encoding="utf-8")
    return meta


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder",type=Path,default=Path(__file__).resolve().parents[2]/"data/fx")
    p.add_argument("--snapshot",default="20261212")
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--extra-lag",type=int,default=0,choices=[0,1])
    args=p.parse_args()
    print(json.dumps(build(args.folder,args.folder/"raw"/args.snapshot,args.out,args.extra_lag),
                     ensure_ascii=False,indent=2))
