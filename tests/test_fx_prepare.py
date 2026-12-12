"""Synthetic clock, unit and file-adapter tests. No user or vendor data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd
from research.fx.fetch_fred import parse
from research.fx.prepare import FX, align, import_series, load_frame, read_korean, prior


class FXTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.d=pd.bdate_range("2024-12-02",periods=7,name="date")
        self.h=pd.DataFrame(1.,index=self.d,columns=list(FX))
        self.h["DEXKOUS"]=1400.
        self.h["DEXUSEU"]=[1.,2.,2.,2.,2.,2.,2.]
        self.us=pd.DataFrame(dict(VIXCLS=np.arange(7)+15.,DGS3=[3,4,5,4,3,4,3],
                                  NASDAQSOX=np.arange(7)+100.,SP500=99.),index=self.d)
        self.chips=pd.DataFrame(dict(semi_ret=[0,.1,-.1,0,0,0,0],market_ret=0.,
                                      semi_excess=[0,.1,-.1,0,0,0,0],n_semi=12),index=self.d)
    def test_clock(self):
        a=align(self.h,self.us,self.chips,{})
        self.assertEqual(a.iloc[0].EUR,-5000.)
        self.assertEqual(a.iloc[1].crsp_asof,self.d[1])
        self.assertAlmostEqual(a.iloc[1].chips,1000.)
        self.assertEqual(a.iloc[1].us_rate,100.)
        self.assertEqual(a.iloc[1].KRW,0.)
        self.assertTrue((a.crsp_asof<a.index).all())
        b=align(self.h,self.us,self.chips,{},1)
        self.assertEqual(b.iloc[1].crsp_asof,self.d[0])
        self.assertTrue(np.isnan(b.iloc[1].chips))
        self.assertRaises(ValueError,prior,self.us,self.d,0)
    def test_compound_noon_interval(self):
        self.h.loc[self.d[2],:]=np.nan
        a=align(self.h,self.us,self.chips,{})
        self.assertAlmostEqual(a.loc[self.d[3],"chips"],-100.)
    def test_korean_files_and_spread(self):
        a=self.folder/"a.csv"
        a.write_text("일자,기관 합계,외국인 합계\n2024/12/03,0,\"-14,500\"\n2024/12/02,0,220\n",encoding="cp949")
        b=self.folder/"b.csv"
        b.write_text("통계표,항목,단위,2024/12/02,2024/12/03,2024/12/04\n시장금리,국고채(3년),연%,3.00,3.25,3.40\n")
        feeds={"ecos":import_series([b],"ecos"),"krx":import_series([a,a],"krx")}
        self.assertEqual(len(feeds["krx"]),2)
        r=align(self.h,self.us,None,feeds)
        self.assertAlmostEqual(r.iloc[1].rate_gap,75)
        self.assertEqual(feeds["krx"].iloc[-1],-14500)
        a.write_text("일자,외국인 합계\n2024/12/02,800\n2024/12/03,210\n2024/12/04,190\n")
        r=align(self.h,self.us,None,{"krx":import_series([a],"krx")})
        self.assertEqual(r.iloc[1].flow,210)
        self.assertTrue(r.loc[self.d[5]:,"flow"].isna().all())
    def test_inconsistent_import(self):
        a=self.folder/"a.csv"
        b=self.folder/"b.csv"
        a.write_text("날짜,국고채(3년)\n2024.12.02,3.10\n")
        b.write_text("시점,국고채(3년)\n20241202,3.20\n")
        self.assertRaises(ValueError,import_series,[a,b],"ecos")
        a.write_text("일자,외국인 합계(천주)\n2024-12-02,3000\n")
        self.assertRaises(ValueError,read_korean,a,"krx")
    def test_bad_inputs(self):
        p=self.folder/"data.csv"
        p.write_text("date,FX\n2024-12-02,1\n2024-12-04,1\n")
        self.assertRaises(ValueError,load_frame,p,["FX"])
        self.chips.iloc[3,2]=.45
        self.assertRaises(ValueError,align,self.h,self.us,self.chips,{})
        self.h.iloc[1,2]=0
        self.assertRaises(ValueError,align,self.h,self.us,None,{})

    def test_parse_fred_preserve_missing(self):
        data=b"observation_date,DEXKOUS\n2024-12-02,1400.00\n2024-12-03,.\n"
        x=parse(data,"DEXKOUS",self.d[:2])
        self.assertTrue(pd.isna(x.iloc[1]))
        self.assertRaises(ValueError,parse,data,"DEXKOUS",self.d[:3])
        self.assertRaises(ValueError,parse,data,"DGS3",self.d[:2])

    def test_foreign_rounding_and_totals(self):
        a=self.folder/"a.csv"
        a.write_text('date,foreign_display\n20241202,"-1조 5,000억"\n20241203,"123억 4,500만"\n')
        self.assertEqual(list(read_korean(a,'krx')),[-1500000,12345])
        a.write_text('일자,외국인 합계,전체\n20241202,2,15\n')
        self.assertRaises(ValueError,read_korean,a,'krx')
        a.write_text('일자,외국인,기타외국인,전체\n20241202,2,1,0\n')
        self.assertRaises(ValueError,read_korean,a,'krx')

    def test_flow_clock_and_holiday(self):
        series=pd.Series([10,20,40,50,60,70],index=self.d.delete(2),name='krx')
        x=align(self.h,self.us,None,{'krx':series})
        self.assertEqual(x.iloc[1].flow,20)
        self.assertTrue(np.isnan(x.iloc[1].seoul_flow))
        self.assertTrue(np.isnan(x.iloc[2].flow))
        self.assertEqual(x.iloc[2].seoul_flow,40)
        self.assertTrue((x.seoul_print_date<=x.index).all())
