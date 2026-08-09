"""Report quality checks for generated stock analysis markdown reports."""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Fact:
    label: str
    value: float
    unit: str
    source_name: str
    source_url: str
    tolerance: float = 0.05


@dataclass(frozen=True)
class Finding:
    level: str
    title: str
    detail: str


OFFICIAL_FACTS: dict[str, list[Fact]] = {
    "600519": [
        Fact("2025 营业收入", 1688.38, "亿元", "贵州茅台 2025 年年度报告", "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-17/600519_20260417_9QS4.pdf", 0.10),
        Fact("2025 净利润", 823.20, "亿元", "贵州茅台 2025 年年度报告", "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-17/600519_20260417_9QS4.pdf", 0.10),
        Fact("2025 加权 ROE", 32.53, "%", "贵州茅台 2025 年年度报告", "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-17/600519_20260417_9QS4.pdf", 0.05),
        Fact("2024 营业收入", 1708.99, "亿元", "贵州茅台 2025 年年度报告", "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-17/600519_20260417_9QS4.pdf", 0.10),
        Fact("2024 净利润", 862.28, "亿元", "贵州茅台 2025 年年度报告", "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-17/600519_20260417_9QS4.pdf", 0.10),
        Fact("2024 加权 ROE", 36.02, "%", "贵州茅台 2025 年年度报告", "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-17/600519_20260417_9QS4.pdf", 0.05),
        Fact("2026Q1 营业收入", 539.09, "亿元", "贵州茅台 2026 年一季报", "https://finance.sina.com.cn/roll/2026-04-24/doc-inhvrhts4290578.shtml", 0.10),
        Fact("2026Q1 净利润", 272.43, "亿元", "贵州茅台 2026 年一季报", "https://finance.sina.com.cn/roll/2026-04-24/doc-inhvrhts4290578.shtml", 0.10),
        Fact("2026Q1 每股收益", 21.76, "元", "贵州茅台 2026 年一季报", "https://finance.sina.com.cn/roll/2026-04-24/doc-inhvrhts4290578.shtml", 0.02),
    ]
}


KNOWN_WRONG_VALUES: dict[str, dict[str, float]] = {
    "600519": {
        "2025 净利润": 853.10,
        "2024 净利润": 893.35,
        "2025 营业收入": 1720.54,
        "2025 加权 ROE": 34.46,
    }
}


def _number_pattern(value: float) -> str:
    fixed = f"{value:.2f}"
    stripped = fixed.rstrip("0").rstrip(".")
    integer_part, _, decimal_part = fixed.partition(".")
    comma_fixed = f"{int(integer_part):,}.{decimal_part}"
    comma_stripped = comma_fixed.rstrip("0").rstrip(".")
    variants = sorted({fixed, stripped, comma_fixed, comma_stripped}, key=len, reverse=True)
    escaped_variants = [re.escape(item).replace(r"\.", r"[.,]") for item in variants]
    return "(?:" + "|".join(escaped_variants) + ")"


def _contains_value(text: str, value: float) -> bool:
    return re.search(rf"(?<!\d){_number_pattern(value)}(?!\d)", text) is not None


def _nearby_context(text: str, value: float, radius: int = 80) -> str:
    match = re.search(rf"(?<!\d){_number_pattern(value)}(?!\d)", text)
    if not match:
        return ""
    start = max(match.start() - radius, 0)
    end = min(match.end() + radius, len(text))
    return text[start:end].replace("\n", " ").strip()


def _find_source_urls(text: str) -> list[str]:
    return re.findall(r"https?://[^\s)>\]]+", text)


def _find_markdown_images(text: str) -> list[str]:
    return re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text)


def _resolve_report_link(report_path: Path | None, link: str) -> Path:
    raw = link.strip().strip("<>").replace("/", "\\")
    path = Path(raw)
    if path.is_absolute():
        return path
    if report_path:
        return (report_path.parent / raw).resolve()
    return path.resolve()


def _chart_metadata_candidates(report_text: str, image_paths: list[Path]) -> list[Path]:
    candidates = [Path(match.strip()) for match in re.findall(r"图表元数据：`([^`]+)`", report_text)]
    for image_path in image_paths:
        if image_path.name.endswith("_daily_kline.png"):
            candidates.append(image_path.with_name(image_path.name.replace("_daily_kline.png", "_charts.json")))
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def _section_text(report_text: str, heading: str) -> str:
    pattern = rf"## {re.escape(heading)}[\s\S]*?(?=\n## |\Z)"
    match = re.search(pattern, report_text)
    return match.group(0) if match else ""


def _finance_model_numbers(finance_model: dict) -> dict[str, float]:
    price_basis = finance_model.get("price_basis") or {}
    valuation_basis = finance_model.get("valuation_basis") or {}
    values = {
        "finance_model.price_basis.price": price_basis.get("price"),
        "finance_model.valuation_basis.close": valuation_basis.get("close"),
        "finance_model.eps_ttm": finance_model.get("eps_ttm"),
        "finance_model.eps_q": finance_model.get("eps_q"),
        "finance_model.implied_shares": finance_model.get("implied_shares"),
        "finance_model.market_cap_at_price_basis": finance_model.get("market_cap_at_price_basis"),
        "finance_model.pe_ttm_at_price_basis": finance_model.get("pe_ttm_at_price_basis"),
        "finance_model.pb_mrq_at_price_basis": finance_model.get("pb_mrq_at_price_basis"),
        "finance_model.ps_ttm_at_price_basis": finance_model.get("ps_ttm_at_price_basis"),
    }
    return {label: float(value) for label, value in values.items() if isinstance(value, (int, float))}


def _close_enough(value: float, expected: float, tolerance: float = 0.01) -> bool:
    if expected == 0:
        return abs(value) <= tolerance
    return abs(value - expected) / abs(expected) <= tolerance


def _extract_numeric_range(pattern: str, text: str) -> tuple[float, float] | None:
    match = re.search(pattern, text, re.IGNORECASE)
    if not match:
        return None
    first = float(match.group(1).replace(",", ""))
    second = float(match.group(2).replace(",", ""))
    return (min(first, second), max(first, second))


def _validate_finance_model_consistency(report_text: str, finance_model: dict) -> list[Finding]:
    findings: list[Finding] = []
    if not finance_model:
        return findings

    allowed_prices = []
    price = ((finance_model.get("price_basis") or {}).get("price"))
    valuation_close = ((finance_model.get("valuation_basis") or {}).get("close"))
    for value in (price, valuation_close):
        if isinstance(value, (int, float)):
            allowed_prices.append(float(value))

    price_context_pattern = (
        r"(?:股价报收|收盘价|最新价|当前价|当前股价|价格基准|估值基准收盘价)"
        r"[^\n。；，,]{0,30}?(\d{2,4}(?:,\d{3})*(?:\.\d+)?)\s*元"
    )
    seen_price_conflicts: set[float] = set()
    for match in re.finditer(price_context_pattern, report_text):
        value = float(match.group(1).replace(",", ""))
        if allowed_prices and not any(_close_enough(value, expected, 0.002) for expected in allowed_prices):
            if round(value, 2) in seen_price_conflicts:
                continue
            seen_price_conflicts.add(round(value, 2))
            findings.append(Finding(
                "冲突",
                "价格口径不在统一财务模型中",
                f"报告出现价格 {value:.2f} 元，但 finance_model 仅确认："
                + "、".join(f"{item:.2f}" for item in allowed_prices),
            ))

    implied_shares = finance_model.get("implied_shares")
    if isinstance(implied_shares, (int, float)):
        expected_yi_shares = float(implied_shares) / 100000000
        for match in re.finditer(r"股本[^\n。；，,]{0,12}?(\d+(?:\.\d+)?)\s*亿股", report_text):
            value = float(match.group(1))
            if not _close_enough(value, expected_yi_shares, 0.05):
                findings.append(Finding(
                    "冲突",
                    "股本口径与统一财务模型不一致",
                    f"报告写股本约 {value:.2f} 亿股，finance_model 隐含股本约 {expected_yi_shares:.2f} 亿股。",
                ))

    eps_range = _extract_numeric_range(
        r"(?:EPS|每股收益)[^\n]{0,50}?(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*元",
        report_text,
    )
    pe_range = _extract_numeric_range(
        r"(?:目标PE|PE倍数|市盈率)[^\n]{0,50}?(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*倍",
        report_text,
    )
    target_range = _extract_numeric_range(
        r"(?:目标价|目标价格)[^\n]{0,50}?(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*元",
        report_text,
    )
    if eps_range and pe_range and target_range:
        expected_low = eps_range[0] * pe_range[0]
        expected_high = eps_range[1] * pe_range[1]
        if target_range[0] < expected_low * 0.90 or target_range[1] > expected_high * 1.10:
            findings.append(Finding(
                "冲突",
                "目标价公式与EPS/PE假设不一致",
                f"EPS {eps_range[0]:.2f}-{eps_range[1]:.2f} 元、PE {pe_range[0]:.2f}-{pe_range[1]:.2f} 倍"
                f"对应目标价约 {expected_low:.2f}-{expected_high:.2f} 元，报告写 {target_range[0]:.2f}-{target_range[1]:.2f} 元。",
            ))
    return findings


def _format_findings(findings: Iterable[Finding]) -> str:
    rows = ["| 级别 | 问题 | 说明 |", "| --- | --- | --- |"]
    for finding in findings:
        detail = finding.detail.replace("\n", "<br>")
        rows.append(f"| {finding.level} | {finding.title} | {detail} |")
    return "\n".join(rows)


def validate_report(
    report_text: str,
    stock_code: str | None = None,
    latest_price: float | None = None,
    latest_price_date: str | None = None,
    previous_close: float | None = None,
    snapshot: dict | None = None,
    report_path: Path | None = None,
) -> list[Finding]:
    """Validate a generated report and return human-readable findings."""
    normalized_code = (stock_code or "").replace("sh.", "").replace("sz.", "")
    findings: list[Finding] = []

    facts = OFFICIAL_FACTS.get(normalized_code, [])
    wrong_values = KNOWN_WRONG_VALUES.get(normalized_code, {})

    if snapshot:
        market = snapshot.get("market") or {}
        financials = snapshot.get("financials") or {}
        valuation = snapshot.get("valuation") or {}
        finance_model = snapshot.get("finance_model") or {}
        snapshot_numbers = {
            "market.latest_price": market.get("latest_price"),
            "market.previous_close": market.get("previous_close"),
            "market.high": market.get("high"),
            "market.low": market.get("low"),
            "financials.revenue": financials.get("revenue"),
            "financials.net_profit": financials.get("net_profit"),
            "financials.eps": financials.get("eps"),
            "financials.roe": financials.get("roe"),
            "financials.gross_margin": financials.get("gross_margin"),
            "financials.debt_ratio": financials.get("debt_ratio"),
            "valuation.pe_ttm": valuation.get("pe_ttm"),
            "valuation.pb_mrq": valuation.get("pb_mrq"),
            "valuation.ps_ttm": valuation.get("ps_ttm"),
        }
        snapshot_numbers.update(_finance_model_numbers(finance_model))
        for label, value in snapshot_numbers.items():
            if isinstance(value, (int, float)) and _contains_value(report_text, float(value)):
                findings.append(Finding("准确", f"{label} 命中快照口径", f"报告数字与 snapshot 一致：{value}"))

        findings.extend(_validate_finance_model_consistency(report_text, finance_model))

        report_numbers = {
            float(match.group(1).replace(",", ""))
            for match in re.finditer(r"(?<!\d)(\d{2,4}(?:,\d{3})*(?:\.\d+)?)(?:元|亿元|倍|%)", report_text)
        }
        known_numbers = {
            round(float(value), 2)
            for value in snapshot_numbers.values()
            if isinstance(value, (int, float))
        }
        suspicious = sorted(
            value for value in report_numbers
            if 10 <= value <= 100000 and round(value, 2) not in known_numbers
        )[:8]
        if suspicious:
            findings.append(Finding(
                "提醒",
                "报告存在未在 snapshot 中确认的数字",
                "示例：" + "、".join(str(value) for value in suspicious),
            ))

        news_items = snapshot.get("news") or []
        if news_items and not any(item.get("url") and item.get("url") in report_text for item in news_items):
            findings.append(Finding(
                "缺源",
                "新闻来源未在报告中保留 URL",
                "snapshot 中存在新闻 URL，但最终报告没有保留可复核链接。",
            ))
        if not news_items:
            news_section = _section_text(report_text, "新闻分析")
            unsupported_news_terms = [
                "基于对市场公开信息的理解",
                "市场情绪",
                "关键事件",
                "正面新闻",
                "负面消息",
                "媒体报道",
                "传闻",
                "新闻面均",
                "新闻面",
            ]
            has_clear_missing_statement = "新闻数据缺失/无法验证" in news_section and "不纳入" in news_section
            if any(term in news_section for term in unsupported_news_terms) and not has_clear_missing_statement:
                findings.append(Finding(
                    "缺源",
                    "新闻快照为空但报告给出了新闻面结论",
                    "snapshot.news 为空时，报告只能说明新闻数据缺失/无法验证，不应基于未列明 URL 的公开信息或市场理解生成新闻判断。",
                ))

        image_links = _find_markdown_images(report_text)
        technical_terms = ["放量", "缩量", "均线", "突破", "支撑", "阻力", "K线", "日K", "MA20", "MA60"]
        if not image_links and any(term in report_text for term in technical_terms):
            findings.append(Finding(
                "缺图",
                "技术图表缺失/建议补充",
                "报告包含技术分析表述，但没有引用可复核的技术图表。",
            ))
        resolved_images: list[Path] = []
        for image_link in image_links:
            image_path = _resolve_report_link(report_path, image_link)
            resolved_images.append(image_path)
            if image_path.exists():
                findings.append(Finding("准确", "技术图表文件存在", f"图表路径：{image_path}"))
            else:
                findings.append(Finding("缺图", "技术图表文件不存在", f"报告引用了 `{image_link}`，但无法在本地找到对应文件。"))

        kline = snapshot.get("kline") or {}
        kline_rows = kline.get("rows") or []
        if kline_rows:
            expected_start = kline.get("start_date") or kline_rows[0].get("date")
            expected_end = kline.get("end_date") or kline_rows[-1].get("date")
            metadata_checked = False
            for candidate in _chart_metadata_candidates(report_text, resolved_images):
                metadata_path = candidate if candidate.is_absolute() else _resolve_report_link(report_path, str(candidate))
                if not metadata_path.exists():
                    continue
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                except Exception:
                    findings.append(Finding("提醒", "图表元数据无法读取", f"元数据路径：{metadata_path}"))
                    continue
                for chart in metadata.get("charts", []):
                    if chart.get("type") != "daily_kline":
                        continue
                    metadata_checked = True
                    if chart.get("start_date") == expected_start and chart.get("end_date") == expected_end:
                        findings.append(Finding(
                            "准确",
                            "图表数据区间与 snapshot 一致",
                            f"{expected_start} 至 {expected_end}，行数：{chart.get('row_count')}",
                        ))
                    else:
                        findings.append(Finding(
                            "冲突",
                            "图表数据区间与 snapshot 不一致",
                            f"snapshot: {expected_start} 至 {expected_end}; chart: {chart.get('start_date')} 至 {chart.get('end_date')}",
                        ))
            if image_links and not metadata_checked:
                findings.append(Finding("提醒", "图表元数据缺失", "报告引用了图表，但没有找到可读取的图表元数据 JSON。"))

    for label, wrong_value in wrong_values.items():
        if _contains_value(report_text, wrong_value):
            official = next((fact for fact in facts if fact.label == label), None)
            expected = f"官方口径为 {official.value:.2f}{official.unit}" if official else "需要回到官方公告复核"
            findings.append(Finding(
                "冲突",
                f"{label} 数字疑似错误",
                f"报告出现 {wrong_value:.2f}，{expected}。上下文：{_nearby_context(report_text, wrong_value)}",
            ))

    for fact in facts:
        if _contains_value(report_text, fact.value):
            findings.append(Finding(
                "准确",
                f"{fact.label} 命中官方口径",
                f"{fact.value:.2f}{fact.unit}，来源：{fact.source_name} {fact.source_url}",
            ))
            continue

        if fact.label.startswith("2026Q1"):
            findings.append(Finding(
                "提醒",
                f"{fact.label} 未在报告中明确命中",
                f"官方口径为 {fact.value:.2f}{fact.unit}，如报告提到一季报应优先使用该数字。",
            ))

    urls = _find_source_urls(report_text)
    if not urls:
        findings.append(Finding(
            "缺源",
            "报告正文缺少可点击来源链接",
            "最终报告应保留公告、行情、新闻原始链接，否则读者无法复核关键数字。",
        ))
    elif len(urls) < 3:
        findings.append(Finding(
            "提醒",
            "来源链接偏少",
            f"报告仅检测到 {len(urls)} 个链接，建议每类关键数据至少保留一个来源。",
        ))

    if previous_close is not None and _contains_value(report_text, previous_close):
        if latest_price is not None and _contains_value(report_text, latest_price):
            findings.append(Finding(
                "提醒",
                "报告同时出现上一收盘价和最新价",
                f"检测到 {previous_close:.2f} 与 {latest_price:.2f}。应明确标注 {previous_close:.2f} 是上一交易日收盘价，{latest_price:.2f} 是 {latest_price_date or '最新'} 价格。",
            ))
        elif latest_price is not None:
            findings.append(Finding(
                "提醒",
                "价格可能不是最新口径",
                f"报告出现 {previous_close:.2f}，但最新参考价为 {latest_price:.2f}（{latest_price_date or '未注明日期'}）。需要在报告中说明价格时点。",
            ))

    hypothesis_terms = ["目标价", "上涨空间", "内在价值", "合理区间", "预测", "假设"]
    has_target = any(term in report_text for term in hypothesis_terms[:4])
    has_assumption = "## 模型假设与敏感性" in report_text and any(term in report_text for term in hypothesis_terms[4:])
    if has_target and not has_assumption:
        findings.append(Finding(
            "假设",
            "估值结论缺少假设说明",
            "目标价、内在价值和上涨空间都应说明盈利预测、估值倍数、折现率或敏感性区间。",
        ))

    if not findings:
        findings.append(Finding("准确", "未发现内置规则可识别的问题", "仍建议人工复核原始公告、行情源和新闻源。"))

    return findings


def findings_to_json(findings: list[Finding], report_path: Path, stock_code: str | None = None) -> dict:
    conflict_count = sum(1 for item in findings if item.level == "冲突")
    missing_count = sum(1 for item in findings if item.level == "缺源")
    missing_chart_count = sum(1 for item in findings if item.level == "缺图")
    warning_count = sum(1 for item in findings if item.level in {"提醒", "假设"})
    return {
        "report_path": str(report_path),
        "stock_code": stock_code or "unknown",
        "validated_at": datetime.now().isoformat(timespec="seconds"),
        "reliable": not (conflict_count or missing_count or missing_chart_count),
        "summary": {
            "conflicts": conflict_count,
            "missing_sources": missing_count,
            "missing_charts": missing_chart_count,
            "warnings": warning_count,
        },
        "findings": [
            {"level": item.level, "title": item.title, "detail": item.detail}
            for item in findings
        ],
    }


def render_validation_markdown(
    report_path: Path,
    findings: list[Finding],
    stock_code: str | None = None,
) -> str:
    conflict_count = sum(1 for item in findings if item.level == "冲突")
    missing_count = sum(1 for item in findings if item.level == "缺源")
    missing_chart_count = sum(1 for item in findings if item.level == "缺图")
    warning_count = sum(1 for item in findings if item.level in {"提醒", "假设"})
    reliable = "不建议直接用于投资判断" if conflict_count or missing_count or missing_chart_count else "可作为初筛材料，仍需人工复核"

    return "\n".join([
        "# 报告质量校验结果",
        "",
        f"- 原报告：`{report_path}`",
        f"- 股票代码：`{stock_code or 'unknown'}`",
        f"- 校验时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 结论：{reliable}",
        f"- 统计：冲突 {conflict_count}，缺源 {missing_count}，缺图 {missing_chart_count}，提醒/假设 {warning_count}",
        "",
        "## 校验明细",
        "",
        _format_findings(findings),
        "",
        "## 后续动作",
        "",
        "- 把冲突数字改为官方公告口径，或在报告中明确说明不同口径。",
        "- 给行情、财报、新闻分别保留来源 URL 和数据时间。",
        "- 把目标价、上涨空间、投资评级从事实区移到模型假设区。",
    ])


def validate_report_file(
    report_path: str | Path,
    output_path: str | Path | None = None,
    stock_code: str | None = None,
    latest_price: float | None = None,
    latest_price_date: str | None = None,
    previous_close: float | None = None,
    snapshot_path: str | Path | None = None,
) -> Path:
    path = Path(report_path)
    report_text = path.read_text(encoding="utf-8")
    snapshot = None
    if snapshot_path and Path(snapshot_path).exists():
        snapshot = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    findings = validate_report(
        report_text,
        stock_code=stock_code,
        latest_price=latest_price,
        latest_price_date=latest_price_date,
        previous_close=previous_close,
        snapshot=snapshot,
        report_path=path,
    )
    target = Path(output_path) if output_path else path.with_name(f"{path.stem}_validation.md")
    content = render_validation_markdown(path, findings, stock_code=stock_code)
    try:
        target.write_text(content, encoding="utf-8")
    except PermissionError:
        fallback_dir = Path("docs") / "validations"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        target = fallback_dir / f"{path.stem}_validation.md"
        target.write_text(content, encoding="utf-8")
    json_target = target.with_suffix(".json")
    json_target.write_text(
        json.dumps(findings_to_json(findings, path, stock_code=stock_code), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate a generated stock analysis report.")
    parser.add_argument("report", help="Path to the Markdown report")
    parser.add_argument("--out", help="Output Markdown path")
    parser.add_argument("--stock-code", help="Stock code, for example 600519")
    parser.add_argument("--latest-price", type=float, help="Latest reference price")
    parser.add_argument("--latest-price-date", help="Date for latest reference price")
    parser.add_argument("--previous-close", type=float, help="Previous close price")
    parser.add_argument("--snapshot", help="Path to data snapshot JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    output = validate_report_file(
        args.report,
        output_path=args.out,
        stock_code=args.stock_code,
        latest_price=args.latest_price,
        latest_price_date=args.latest_price_date,
        previous_close=args.previous_close,
        snapshot_path=args.snapshot,
    )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
