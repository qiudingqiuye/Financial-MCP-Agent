import unittest


class SnapshotAnalysisTests(unittest.TestCase):
    def test_build_fundamental_snapshot_analysis_uses_available_financials(self):
        from src.utils.snapshot_analysis import build_fundamental_snapshot_analysis

        snapshot = {
            "financials": {
                "period": "2026Q1",
                "revenue": 1378470645.57,
                "net_profit": 359098469.15,
                "revenue_ttm": 5292000000.0,
                "net_profit_ttm": 1344000000.0,
                "eps": 2.4793,
                "roe": 0.0717,
                "gross_margin": 0.5681,
                "debt_ratio": 0.4942,
                "source": "Baostock financial APIs",
                "revenue_source": "Eastmoney financial statement API",
            }
        }

        result = build_fundamental_snapshot_analysis(snapshot)

        self.assertIn("2026Q1", result)
        self.assertIn("1378470645.57", result)
        self.assertIn("Eastmoney financial statement API", result)
        self.assertNotIn("出现错误", result)

    def test_build_value_snapshot_analysis_uses_fallback_valuation(self):
        from src.utils.snapshot_analysis import build_value_snapshot_analysis

        snapshot = {
            "valuation": {
                "pe_ttm": 96.9623,
                "pb_mrq": 29.9449,
                "ps_ttm": 26.0496,
                "market_cap": 290171372961.2183,
                "source": "Baostock history k data API",
                "calculation_method": "fallback: latest historical PE/PB/PS",
            },
            "finance_model": {
                "price_basis": {"date": "2026-06-17", "price": 260.13},
                "valuation_basis": {"date": "2026-06-16", "close": 240.40},
                "eps_ttm": 2.4793,
                "eps_q": 0.5571,
                "implied_shares": 1207042538.01476,
                "market_cap_at_price_basis": 313987975413.78,
                "pe_ttm_at_price_basis": 104.920146002496,
                "calculation_method": "price adjusted from valuation history close",
            },
        }

        result = build_value_snapshot_analysis(snapshot)

        self.assertIn("96.9623", result)
        self.assertIn("290171372961.2183", result)
        self.assertIn("统一财务模型", result)
        self.assertIn("104.920146002496", result)
        self.assertIn("1207042538.01476", result)
        self.assertIn("fallback", result)
        self.assertNotIn("出现错误", result)

    def test_build_technical_snapshot_analysis_uses_kline_snapshot(self):
        from src.utils.snapshot_analysis import build_technical_snapshot_analysis

        snapshot = {
            "market": {"latest_price": 120.0},
            "kline": {
                "start_date": "2026-01-01",
                "end_date": "2026-01-03",
                "source": "Baostock history k data API",
                "rows": [
                    {"date": "2026-01-01", "close": 100.0, "volume": 1000},
                    {"date": "2026-01-02", "close": 110.0, "volume": 2000},
                    {"date": "2026-01-03", "close": 120.0, "volume": 3000},
                ],
            },
        }

        result = build_technical_snapshot_analysis(snapshot)

        self.assertIn("120.0", result)
        self.assertIn("20.00%", result)
        self.assertIn("Baostock history k data API", result)
        self.assertNotIn("过程中出现错误", result)

    def test_build_news_snapshot_analysis_keeps_auditable_urls(self):
        from src.utils.snapshot_analysis import build_news_snapshot_analysis

        snapshot = {
            "news": [
                {
                    "title": "长川科技新闻",
                    "source": "Google News",
                    "published": "2026-06-17",
                    "url": "https://example.com/news",
                    "summary": "摘要",
                }
            ]
        }

        result = build_news_snapshot_analysis(snapshot)

        self.assertIn("长川科技新闻", result)
        self.assertIn("https://example.com/news", result)
        self.assertIn("snapshot.news", result)
        self.assertNotIn("过程中出现错误", result)


if __name__ == "__main__":
    unittest.main()
