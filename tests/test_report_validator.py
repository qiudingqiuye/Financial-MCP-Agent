import unittest


class ReportValidatorFinanceModelTests(unittest.TestCase):
    def test_validate_report_flags_price_outside_finance_model(self):
        from src.utils.report_validator import validate_report

        snapshot = {
            "finance_model": {
                "price_basis": {"date": "2026-06-17", "price": 260.13},
                "valuation_basis": {"date": "2026-06-16", "close": 240.40},
            }
        }
        report = "截至2026年6月18日收盘，股价报收264.10元，当前PE约106倍。"

        findings = validate_report(report, stock_code="300604", snapshot=snapshot)

        self.assertTrue(
            any(item.level == "冲突" and "价格口径" in item.title for item in findings),
            findings,
        )

    def test_validate_report_flags_target_price_formula_mismatch(self):
        from src.utils.report_validator import validate_report

        snapshot = {
            "finance_model": {
                "price_basis": {"date": "2026-06-17", "price": 260.13},
                "valuation_basis": {"date": "2026-06-16", "close": 240.40},
                "implied_shares": 1207042538.01476,
            }
        }
        report = (
            "## 模型假设与敏感性\n"
            "| 假设项 | 假设值 |\n"
            "|:--|:--|\n"
            "| 2026年全年EPS | 3-4元 |\n"
            "| 目标PE倍数 | 60-80倍 |\n"
            "| 目标价 | 800-960元 |\n"
        )

        findings = validate_report(report, stock_code="300604", snapshot=snapshot)

        self.assertTrue(
            any(item.level == "冲突" and "目标价公式" in item.title for item in findings),
            findings,
        )

    def test_validate_report_flags_share_count_conflict(self):
        from src.utils.report_validator import validate_report

        snapshot = {
            "finance_model": {
                "implied_shares": 1207042538.01476,
            }
        }
        report = "假设股本约6.5亿股，2026年全年EPS约10-12元。"

        findings = validate_report(report, stock_code="300604", snapshot=snapshot)

        self.assertTrue(
            any(item.level == "冲突" and "股本口径" in item.title for item in findings),
            findings,
        )


if __name__ == "__main__":
    unittest.main()
