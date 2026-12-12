"""Hand-computed fixtures for the CRSP signal, independent of proprietary data."""
import unittest

import duckdb

from research.fx.crsp_semis import aggregate, resolve_basket


class ChipSpreadTests(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect(config={"threads": 1})
        self.addCleanup(self.db.close)
        self.db.execute("""
            CREATE TABLE history AS
            SELECT permno, ticker, start_date::DATE valid_from, end_date::DATE valid_to,
                   'NS' share_type, 'EQTY' security_type, 'COM' security_subtype,
                   'Y' us_incorporated_flag, 'CORP' issuer_type, 'Q' primary_exchange,
                   'A' trading_status_flag, 'RW' conditional_type
            FROM (VALUES
                (1, 'AAA', '2018-01-01', '2018-12-31'),
                (1, 'AAB', '2019-01-01', NULL),
                (2, 'BBB', '2018-01-01', '2019-01-02'),
                (3, 'AAA', '2019-01-01', NULL),
                (4, 'CCC', '2018-01-01', NULL)
            ) t(permno,ticker,start_date,end_date);
            CREATE TABLE daily AS
            SELECT permno, day::DATE AS date, r::DOUBLE AS ret_total,
                   'NA' ret_missing_flag, 'NO' distribution_return_flag, 'N' delist_flag
            FROM (VALUES
                (1, '2019-01-02', 0.10), (2, '2019-01-02', -0.04),
                (3, '2019-01-02', 0.20), (4, '2019-01-02', 0.02),
                (1, '2019-01-03', 0.03), (2, '2019-01-03', 0.11),
                (3, '2019-01-03', -0.12), (4, '2019-01-03', 0.00)
            ) t(permno,day,r);
        """)

    def test_anchor_follows_permanent_id_and_honors_valid_to(self):
        resolve_basket(self.db, ["AAA", "BBB"])
        first, second = aggregate(self.db)
        self.assertEqual(first[4:6], (2, 4))
        self.assertAlmostEqual(first[1], 0.03)
        self.assertAlmostEqual(first[2], 0.07)
        self.assertAlmostEqual(first[3], -0.04)
        self.assertEqual(second[4:6], (1, 3))
        self.assertAlmostEqual(second[1], 0.03)
        self.assertAlmostEqual(second[2], -0.03)
        self.assertAlmostEqual(second[3], 0.06)

    def test_reject_future_anchor(self):
        with self.assertRaisesRegex(ValueError, "identifier"):
            resolve_basket(self.db, ["AAB"])

    def test_missing_incomplete_and_terminal_are_excluded(self):
        resolve_basket(self.db, ["AAA", "BBB"])
        self.db.execute("""
            UPDATE daily SET ret_total=NULL WHERE permno=2;
            UPDATE daily SET ret_missing_flag='MV' WHERE permno=3;
            UPDATE daily SET delist_flag='Y' WHERE permno=4;
        """)
        for row in aggregate(self.db):
            self.assertEqual(row[4:6], (1, 1))
            self.assertAlmostEqual(row[3], 0.0)
        self.db.execute("UPDATE daily SET distribution_return_flag='?' WHERE permno=1")
        with self.assertRaisesRegex(ValueError, "Empty"):
            aggregate(self.db)

    def test_overlap_after_anchor_fails(self):
        resolve_basket(self.db, ["AAA", "BBB"])
        self.db.execute("INSERT INTO history SELECT * FROM history WHERE ticker='AAB'")
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            aggregate(self.db)

    def test_duplicate_keys_fail(self):
        resolve_basket(self.db, ["AAA", "BBB"])
        self.db.execute("INSERT INTO daily SELECT * FROM daily LIMIT 1")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            aggregate(self.db)


if __name__ == "__main__":
    unittest.main()
