"""Deterministic checks without licensed inputs, WRDS, or a writable data directory."""
import io
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import patch

import duckdb
import numpy as np
import pandas as pd

from research.weekday import calibration, download_supplement as supplement, pilot


class WeekdayTest(unittest.TestCase):
    def setUp(self):
        # Drop an ordinary weekday to avoid equating weekday and position modulo 5.
        self.days = pd.bdate_range("2018-01-01", periods=258).delete(230)
        self.r = np.random.default_rng(17).normal(0, .02, (len(self.days), 80))
        self.eligible = np.ones_like(self.r, dtype=bool)

    def test_direct_window_and_lag(self):
        for s, x in enumerate(pilot.sections(self.days, self.r, self.eligible), 253):
            hist = self.r[s-253:s-1]
            weekday = self.days[s-253:s-1].weekday == self.days[s].weekday()
            weight = weekday.sum() / (weekday.sum() + 50)
            a = abs(hist).mean(axis=0)
            b = abs(hist[-20:]).mean(axis=0)
            np.testing.assert_allclose(x.move, weight * (abs(hist[weekday]).mean(axis=0) / a - 1))
            np.testing.assert_allclose(x.target, abs(self.r[s]) / b)
            np.testing.assert_allclose(x.base, a / b)
            excess = hist - hist.mean(axis=1, keepdims=True)
            np.testing.assert_allclose(x.direction, weight * (excess[weekday].mean(axis=0) - excess.mean(axis=0)))

    def test_future_mutation_and_missing_label_leave_signal_ranks_unchanged(self):
        x = next(pilot.sections(self.days, self.r, self.eligible))
        self.r[252:] *= 5
        self.r[253, 0] = np.nan
        y = next(pilot.sections(self.days, self.r, self.eligible))
        np.testing.assert_array_equal(x.direction, y.direction)
        np.testing.assert_array_equal(calibration.observations(x)[0][1:], calibration.observations(y)[0])
        self.assertEqual(pilot.evaluate(y)["labels"], 79)

    def test_history_quality_and_eligibility(self):
        self.r[250, 0] = np.nan
        self.r[:43, 1] = np.nan
        self.eligible[251, 2] = False
        self.eligible[253, 3] = False
        self.r[0, 4] = np.nan
        x = next(pilot.sections(self.days, self.r, self.eligible))
        np.testing.assert_array_equal(x.ret, self.r[253, 3:])
        self.assertAlmostEqual(x.base[1], abs(self.r[1:252, 4]).mean() / abs(self.r[232:252, 4]).mean())

    def test_purge_fit_and_hac(self):
        ds = pd.DatetimeIndex(["2019-12-30", "2019-12-31", "2020-01-02"])
        self.assertEqual(calibration.split(ds), (ds[0], ds[2]))
        x = np.column_stack([np.ones(len(self.r)), self.r[:, :3], 1 + 3*self.r[:, 0] - 2*self.r[:, 1]])
        np.testing.assert_allclose(calibration.fit(x.T @ x, 2), [1, 3, -2])
        self.assertAlmostEqual(pilot.hac([1, 2, 3], lag=0), np.sqrt(2) / 3)

    def test_source_directory_protection(self):
        with self.assertRaises(ValueError):
            pilot.output_dir(pilot.ROOT, pilot.ROOT / "data/raw/crsp")


class SupplementTest(unittest.TestCase):
    def test_month_boundary_and_preview(self):
        spans = list(supplement.months(date(2024, 12, 1), date(2025, 2, 1)))
        self.assertEqual(spans[0], (date(2024, 12, 1), date(2025, 1, 1)))
        self.assertEqual(len(spans), 2)
        buf = io.StringIO()
        with patch.dict("sys.modules", {"wrds": None}), redirect_stdout(buf):
            supplement.main(["--start", "2024-12", "--stop", "2025-02"])
        self.assertIn("Preview only", buf.getvalue())

    def test_fetch_must_be_explicit(self):
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            supplement.main(["--start", "2025-01", "--stop", "2025-02", "--f"])
        self.assertEqual(raised.exception.code, 2)

    def test_query_against_mock_ciz(self):
        schema = pd.read_csv(pilot.ROOT / "metadata/schema/crsp__stkdlysecuritydata.csv")
        self.assertTrue(set(supplement.COLUMNS) <= set(schema.name))
        with duckdb.connect() as conn:
            conn.execute("CREATE SCHEMA crsp")
            columns = ", ".join("dlycaldt DATE" if col == "dlycaldt" else f"{col} INTEGER"
                                for col in supplement.COLUMNS)
            conn.execute(f"CREATE TABLE crsp.stkdlysecuritydata ({columns})")
            conn.execute("""INSERT INTO crsp.stkdlysecuritydata (permno, dlycaldt) VALUES
                          (1,'2024-12-31'),(1,'2025-01-01'),(2,'2025-01-31'),(2,'2025-02-01')""")
            q = supplement.SQL.replace("%(start)s", "?").replace("%(stop)s", "?")
            a, b = date(2025, 1, 1), date(2025, 2, 1)
            rows = conn.execute(q, [a, b]).df()
        self.assertEqual(rows.permno.to_list(), [1, 2])
        supplement.validate(rows, a, b)
        with self.assertRaises(ValueError):
            supplement.validate(pd.concat([rows, rows]), a, b)
        with self.assertRaises(ValueError):
            supplement.validate(rows, date(2025, 1, 2), b)
