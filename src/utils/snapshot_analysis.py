from __future__ import annotations

from typing import Any


def _value(payload: dict[str, Any], key: str) -> Any:
    value = payload.get(key)
    return "数据缺失/无法验证" if value in (None, "", []) else value


def build_fundamental_snapshot_analysis(snapshot: dict[str, Any]) -> str:
    financials = (snapshot or {}).get("financials") or {}
    source = financials.get("source") or "N/A"
    revenue_source = financials.get("revenue_source") or source
    return "\n".join(
        [
            "## 基本面分析（数据快照兜底）",
            "",
            "ReAct 分析未在时限内完成，以下内容基于审计数据快照生成。",
            "",
            f"- 财务期间：{_value(financials, 'period')}",
            f"- 营业收入：{_value(financials, 'revenue')}（来源：{revenue_source}）",
            f"- TTM营业收入：{_value(financials, 'revenue_ttm')}",
            f"- 净利润：{_value(financials, 'net_profit')}",
            f"- TTM净利润：{_value(financials, 'net_profit_ttm')}",
            f"- EPS：{_value(financials, 'eps')}",
            f"- ROE：{_value(financials, 'roe')}",
            f"- 毛利率：{_value(financials, 'gross_margin')}",
            f"- 资产负债率：{_value(financials, 'debt_ratio')}",
            f"- 主要财务来源：{source}",
            "",
            "综合判断：优先采用快照中的可复核财务字段；缺失字段不做推断，需等待公告/XBRL数据源补充。",
        ]
    )


def build_value_snapshot_analysis(snapshot: dict[str, Any]) -> str:
    valuation = (snapshot or {}).get("valuation") or {}
    finance_model = (snapshot or {}).get("finance_model") or {}
    source = valuation.get("source") or "N/A"
    method = valuation.get("calculation_method") or "直接来自估值数据源"
    lines = [
            "## 估值分析（数据快照兜底）",
            "",
            "ReAct 分析未在时限内完成，以下内容基于审计数据快照生成。",
            "",
            f"- PE-TTM：{_value(valuation, 'pe_ttm')}",
            f"- PB-MRQ：{_value(valuation, 'pb_mrq')}",
            f"- PS-TTM：{_value(valuation, 'ps_ttm')}",
            f"- 总市值：{_value(valuation, 'market_cap')}",
            f"- 估值日期：{_value(valuation, 'as_of_date')}",
            f"- 估值来源：{source}",
            f"- 计算方式：{method}",
            "",
    ]
    if finance_model:
        price_basis = finance_model.get("price_basis") or {}
        valuation_basis = finance_model.get("valuation_basis") or {}
        lines.extend(
            [
                "### 统一财务模型口径",
                "",
                f"- 价格基准：{_value(price_basis, 'price')}（{_value(price_basis, 'date')}）",
                f"- 估值基准收盘价：{_value(valuation_basis, 'close')}（{_value(valuation_basis, 'date')}）",
                f"- TTM EPS：{_value(finance_model, 'eps_ttm')}",
                f"- 单季 EPS：{_value(finance_model, 'eps_q')}",
                f"- 隐含股本：{_value(finance_model, 'implied_shares')}",
                f"- 价格基准市值：{_value(finance_model, 'market_cap_at_price_basis')}",
                f"- 价格基准 PE-TTM：{_value(finance_model, 'pe_ttm_at_price_basis')}",
                f"- 统一模型计算方式：{finance_model.get('calculation_method') or 'N/A'}",
                "",
            ]
        )
    lines.append("综合判断：若实时估值接口不可用，优先使用最近历史估值字段，并在可取得TTM利润或TTM收入时派生市值。")
    return "\n".join(lines)


def build_technical_snapshot_analysis(snapshot: dict[str, Any]) -> str:
    market = (snapshot or {}).get("market") or {}
    kline = (snapshot or {}).get("kline") or {}
    rows = kline.get("rows") or []
    latest = rows[-1] if rows else {}
    first = rows[0] if rows else {}
    recent_rows = rows[-20:] if rows else []
    close_values = [row.get("close") for row in recent_rows if isinstance(row.get("close"), (int, float))]
    volume_values = [row.get("volume") for row in recent_rows if isinstance(row.get("volume"), (int, float))]
    support = min(close_values) if close_values else None
    resistance = max(close_values) if close_values else None
    avg_volume = sum(volume_values) / len(volume_values) if volume_values else None
    start_close = first.get("close")
    end_close = latest.get("close") or market.get("latest_price")
    period_change = None
    if isinstance(start_close, (int, float)) and start_close and isinstance(end_close, (int, float)):
        period_change = (end_close / start_close - 1) * 100

    return "\n".join(
        [
            "## 技术分析（数据快照兜底）",
            "",
            "ReAct 技术分析未在时限内完成，以下内容基于审计数据快照中的K线生成。",
            "",
            f"- 最新价格：{_value(market, 'latest_price')}",
            f"- 快照区间：{_value(kline, 'start_date')} 至 {_value(kline, 'end_date')}",
            f"- 区间涨跌幅：{period_change:.2f}%" if period_change is not None else "- 区间涨跌幅：数据缺失/无法验证",
            f"- 近20个交易日收盘支撑参考：{support}" if support is not None else "- 近20个交易日收盘支撑参考：数据缺失/无法验证",
            f"- 近20个交易日收盘压力参考：{resistance}" if resistance is not None else "- 近20个交易日收盘压力参考：数据缺失/无法验证",
            f"- 近20个交易日平均成交量：{avg_volume:.0f}" if avg_volume is not None else "- 近20个交易日平均成交量：数据缺失/无法验证",
            f"- K线来源：{kline.get('source') or market.get('kline_source') or 'N/A'}",
            "",
            "综合判断：只基于快照内价格、成交量和区间高低点做趋势描述；未计算出的指标不做外推。",
        ]
    )


def build_news_snapshot_analysis(snapshot: dict[str, Any]) -> str:
    news_items = ((snapshot or {}).get("news") or [])[:5]
    lines = [
        "## 新闻分析（数据快照兜底）",
        "",
        "ReAct 新闻分析未在时限内完成，以下内容仅使用 snapshot.news 中带URL的新闻快照。",
        "",
    ]
    if not news_items:
        lines.extend(
            [
                "- 新闻快照为空，无法进行可复核新闻情绪分析。",
                "- 建议补充交易所公告、公司公告和权威媒体正文后再做新闻判断。",
            ]
        )
        return "\n".join(lines)

    for index, item in enumerate(news_items, 1):
        title = item.get("title") or "N/A"
        source = item.get("source") or "N/A"
        published = item.get("published") or item.get("published_at") or "N/A"
        url = item.get("url") or "N/A"
        summary = item.get("summary") or item.get("snippet") or ""
        lines.append(f"{index}. {title} | {source} | {published} | {url}")
        if summary:
            lines.append(f"   摘要：{summary}")

    lines.extend(
        [
            "",
            "综合判断：新闻情绪和风险评级需依赖正文与公告复核；快照未收录URL的消息不纳入判断。",
        ]
    )
    return "\n".join(lines)
