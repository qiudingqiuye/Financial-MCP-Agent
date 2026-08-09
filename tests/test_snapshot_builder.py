import unittest
from pathlib import Path
import shutil
import os


class SnapshotBuilderTests(unittest.TestCase):
    def test_fetch_eastmoney_financial_snapshot_extracts_revenue(self):
        import src.utils.snapshot_builder as snapshot_builder

        original_request_json = snapshot_builder._request_json

        def fake_request_json(_url, _params):
            return {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-03-31 00:00:00",
                            "TOTAL_OPERATE_INCOME": "123456789.12",
                            "NETPROFIT": "3456789.01",
                            "BASIC_EPS": "0.12",
                        }
                    ]
                }
            }

        try:
            snapshot_builder._request_json = fake_request_json
            result = snapshot_builder.fetch_eastmoney_financial_snapshot("sz.300604")
        finally:
            snapshot_builder._request_json = original_request_json

        self.assertEqual(result["period"], "2026Q1")
        self.assertEqual(result["revenue"], 123456789.12)
        self.assertEqual(result["net_profit"], 3456789.01)
        self.assertEqual(result["source"], "Eastmoney financial statement API")

    def test_enrich_financial_snapshot_adds_missing_revenue_and_ttm_values(self):
        from src.utils.snapshot_builder import enrich_financial_snapshot

        financials = {
            "period": "2026Q1",
            "revenue": None,
            "net_profit": 35.0,
            "source": "Baostock financial APIs",
        }
        financial_history = {
            "rows": [
                {"period": "2025Q2", "revenue": 20.0, "net_profit": 2.0},
                {"period": "2025Q3", "revenue": 30.0, "net_profit": 3.0},
                {"period": "2025Q4", "revenue": 40.0, "net_profit": 4.0},
                {"period": "2026Q1", "revenue": None, "net_profit": 5.0},
            ]
        }
        eastmoney_financials = {
            "period": "2026Q1",
            "revenue": 50.0,
            "source": "Eastmoney financial statement API",
            "source_url": "https://datacenter-web.eastmoney.com/api/data/v1/get",
        }

        result = enrich_financial_snapshot(financials, financial_history, eastmoney_financials)

        self.assertEqual(result["revenue"], 50.0)
        self.assertEqual(result["revenue_source"], "Eastmoney financial statement API")
        self.assertEqual(result["revenue_ttm"], 140.0)
        self.assertEqual(result["net_profit_ttm"], 14.0)

    def test_derive_valuation_fallback_uses_history_and_ttm_financials(self):
        from src.utils.snapshot_builder import derive_valuation_fallback

        valuation = {"error": "request failed", "source": "Eastmoney quote API"}
        market = {"as_of_date": "2026-06-16"}
        financials = {"net_profit_ttm": 14.0, "revenue_ttm": 140.0}
        valuation_history = {
            "rows": [
                {"date": "2026-06-16", "pe_ttm": 10.0, "pb_mrq": 2.0, "ps_ttm": 1.0}
            ],
            "source": "Baostock history k data API",
            "source_url": "http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3",
        }

        result = derive_valuation_fallback(valuation, market, financials, valuation_history)

        self.assertEqual(result["pe_ttm"], 10.0)
        self.assertEqual(result["pb_mrq"], 2.0)
        self.assertEqual(result["ps_ttm"], 1.0)
        self.assertEqual(result["market_cap"], 140.0)
        self.assertEqual(result["source"], "Baostock history k data API")
        self.assertIn("fallback", result["calculation_method"])

    def test_build_finance_model_unifies_price_valuation_and_eps_basis(self):
        from src.utils.snapshot_builder import build_finance_model

        snapshot = {
            "market": {
                "latest_price": 260.13,
                "as_of_date": "2026-06-17",
                "kline_source": "Eastmoney kline API",
            },
            "financials": {
                "net_profit": 359098469.15,
                "net_profit_ttm": 2992620564.5,
                "eps": 2.4793,
                "period": "2026Q1",
            },
            "eastmoney_financials": {
                "eps": 0.5571,
                "period": "2026Q1",
            },
            "valuation": {
                "pe_ttm": 96.9623,
                "pb_mrq": 29.9449,
                "ps_ttm": 26.0496,
                "market_cap": 290171372961.2183,
                "as_of_date": "2026-06-16",
                "source": "Baostock history k data API",
            },
            "valuation_history": {
                "rows": [
                    {
                        "date": "2026-06-16",
                        "close": 240.40,
                        "pe_ttm": 96.9623,
                        "pb_mrq": 29.9449,
                        "ps_ttm": 26.0496,
                    }
                ]
            },
        }

        result = build_finance_model(snapshot)

        self.assertEqual(result["price_basis"]["price"], 260.13)
        self.assertEqual(result["valuation_basis"]["close"], 240.40)
        self.assertEqual(result["eps_ttm"], 2.4793)
        self.assertEqual(result["eps_q"], 0.5571)
        self.assertAlmostEqual(result["implied_shares"], 1207042538.01476, places=2)
        self.assertAlmostEqual(result["market_cap_at_price_basis"], 313987975413.78, places=2)
        self.assertAlmostEqual(result["pe_ttm_at_price_basis"], 104.920146002496)
        self.assertIn("price adjusted from valuation history close", result["calculation_method"])

    def test_load_latest_cached_snapshot_returns_newest_matching_code(self):
        import src.utils.snapshot_builder as snapshot_builder

        original_dir = snapshot_builder.SNAPSHOT_DIR
        temp_dir = Path.cwd() / "tests" / f"tmp_snapshot_cache_{os.getpid()}"
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        temp_dir.mkdir(exist_ok=True)
        try:
            snapshot_builder.SNAPSHOT_DIR = temp_dir
            older = temp_dir / "300604_20260101_000000.json"
            newer = temp_dir / "300604_20260102_000000.json"
            older.write_text('{"metadata": {"stock_code": "sz.300604"}, "market": {"latest_price": 1}}', encoding="utf-8")
            newer.write_text('{"metadata": {"stock_code": "sz.300604"}, "market": {"latest_price": 2}}', encoding="utf-8")
            result = snapshot_builder.load_latest_cached_snapshot("sz.300604")
        finally:
            snapshot_builder.SNAPSHOT_DIR = original_dir
            shutil.rmtree(temp_dir, ignore_errors=True)

        self.assertEqual(result["market"]["latest_price"], 2)


if __name__ == "__main__":
    unittest.main()
