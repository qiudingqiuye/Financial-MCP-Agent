"""Build auditable data snapshots before report generation.

The snapshot is intentionally conservative: every field includes a source or is
recorded as missing in the quality section. The first version reuses existing
market data sources instead of official announcement parsing.
"""
from __future__ import annotations

import json
import importlib.util
import os
import re
import sys
import time
import types
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "snapshots"
MCP_NEWS_TOOL_PATH = (
    PROJECT_ROOT
    / "src"
    / "tools"
    / "a-share-mcp-is-just-i-need"
    / "src"
    / "tools"
    / "news.py"
)
EASTMONEY_TIMEOUT_SECONDS = float(os.getenv("EASTMONEY_TIMEOUT_SECONDS", "8"))
EASTMONEY_RETRIES = int(os.getenv("EASTMONEY_RETRIES", "2"))
NON_NEWS_HOSTS = {
    "quote.eastmoney.com",
    "stockpage.10jqka.com.cn",
    "xueqiu.com",
    "finance.sina.com.cn",
    "cn.investing.com",
}
NON_NEWS_TITLE_TERMS = ("最新 价格", "股价行情", "实时走势图", "资金流向查询", "个股行情", "财报_数据报告")


def normalize_stock_code(code: str) -> str:
    code = (code or "").strip().lower()
    if code.startswith(("sh.", "sz.")):
        return code
    digits = "".join(ch for ch in code if ch.isdigit())
    if len(digits) == 6 and digits.startswith("6"):
        return f"sh.{digits}"
    if len(digits) == 6 and digits.startswith(("0", "3")):
        return f"sz.{digits}"
    return code


def plain_stock_code(code: str) -> str:
    return normalize_stock_code(code).replace("sh.", "").replace("sz.", "")


def load_latest_cached_snapshot(code: str) -> dict[str, Any] | None:
    plain_code = plain_stock_code(code)
    if not plain_code or not SNAPSHOT_DIR.exists():
        return None
    for path in sorted(SNAPSHOT_DIR.glob(f"{plain_code}_*.json"), key=lambda item: item.name, reverse=True):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
    return None


def _eastmoney_secid(code: str) -> str:
    code = normalize_stock_code(code)
    if code.startswith("sh."):
        return f"1.{code.split('.', 1)[1]}"
    if code.startswith("sz."):
        return f"0.{code.split('.', 1)[1]}"
    return f"0.{code}"


def _session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            )
        }
    )
    return session


def _to_float(value: Any, scale: float = 1.0) -> float | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        return round(float(value) / scale, 4)
    except (TypeError, ValueError):
        return None


def _period_from_report_date(value: str | None) -> str:
    if not value:
        return ""
    try:
        report_date = datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    quarter = (report_date.month - 1) // 3 + 1
    return f"{report_date.year}Q{quarter}"


def _period_sort_key(period: str | None) -> tuple[int, int]:
    match = re.match(r"^(\d{4})Q([1-4])$", period or "")
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2)))


def _request_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(1, EASTMONEY_RETRIES + 1):
        try:
            with _session() as session:
                response = session.get(url, params=params, timeout=EASTMONEY_TIMEOUT_SECONDS)
                response.raise_for_status()
                return response.json()
        except Exception as exc:
            last_error = exc
            if attempt < EASTMONEY_RETRIES:
                time.sleep(0.4 * attempt)
    raise RuntimeError(f"request failed: {last_error}")


def fetch_eastmoney_financial_snapshot(code: str) -> dict[str, Any]:
    plain_code = plain_stock_code(code)
    secucode_suffix = "SH" if normalize_stock_code(code).startswith("sh.") else "SZ"
    payload = _request_json(
        "https://datacenter.eastmoney.com/securities/api/data/v1/get",
        {
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
            "pageSize": "8",
            "pageNumber": "1",
            "reportName": "RPT_F10_FINANCE_GINCOMEQC",
            "columns": (
                "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,"
                "TOTAL_OPERATE_INCOME,OPERATE_INCOME,NETPROFIT,BASIC_EPS"
            ),
            "filter": f'(SECUCODE="{plain_code}.{secucode_suffix}")',
        },
    )
    rows = ((payload.get("result") or {}).get("data") or [])
    if not rows:
        raise RuntimeError("no Eastmoney financial statement data returned")

    item = rows[0]
    revenue = _to_float(item.get("TOTAL_OPERATE_INCOME") or item.get("OPERATE_INCOME"))
    return {
        "revenue": revenue,
        "net_profit": _to_float(item.get("NETPROFIT")),
        "eps": _to_float(item.get("BASIC_EPS")),
        "period": _period_from_report_date(item.get("REPORT_DATE")),
        "source": "Eastmoney financial statement API",
        "source_url": "https://datacenter.eastmoney.com/securities/api/data/v1/get",
    }


def _rows_with_fallback_period(
    financial_history: dict[str, Any],
    eastmoney_financials: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    rows = [dict(row) for row in (financial_history or {}).get("rows", [])]
    fallback_period = (eastmoney_financials or {}).get("period")
    if fallback_period:
        for row in rows:
            if row.get("period") == fallback_period:
                if row.get("revenue") in (None, "", []):
                    row["revenue"] = eastmoney_financials.get("revenue")
                if row.get("net_profit") in (None, "", []):
                    row["net_profit"] = eastmoney_financials.get("net_profit")
                break
        else:
            rows.append(
                {
                    "period": fallback_period,
                    "revenue": eastmoney_financials.get("revenue"),
                    "net_profit": eastmoney_financials.get("net_profit"),
                }
            )
    return sorted(rows, key=lambda row: _period_sort_key(row.get("period")))


def _sum_recent_quarters(rows: list[dict[str, Any]], field: str, count: int = 4) -> float | None:
    values: list[float] = []
    for row in reversed(rows):
        value = row.get(field)
        if value is None:
            return None
        values.append(value)
        if len(values) == count:
            return round(sum(values), 4)
    return None


def enrich_financial_snapshot(
    financials: dict[str, Any],
    financial_history: dict[str, Any],
    eastmoney_financials: dict[str, Any] | None,
) -> dict[str, Any]:
    enriched = dict(financials or {})
    eastmoney_financials = eastmoney_financials or {}

    if (
        enriched.get("revenue") in (None, "", [])
        and eastmoney_financials.get("revenue") is not None
        and (
            not enriched.get("period")
            or eastmoney_financials.get("period") == enriched.get("period")
        )
    ):
        enriched["revenue"] = eastmoney_financials["revenue"]
        enriched["revenue_source"] = eastmoney_financials.get("source")
        enriched["revenue_source_url"] = eastmoney_financials.get("source_url")

    rows = _rows_with_fallback_period(financial_history, eastmoney_financials)
    revenue_ttm = _sum_recent_quarters(rows, "revenue")
    net_profit_ttm = _sum_recent_quarters(rows, "net_profit")
    if revenue_ttm is not None:
        enriched["revenue_ttm"] = revenue_ttm
    if net_profit_ttm is not None:
        enriched["net_profit_ttm"] = net_profit_ttm
    return enriched


def derive_valuation_fallback(
    valuation: dict[str, Any],
    market: dict[str, Any],
    financials: dict[str, Any],
    valuation_history: dict[str, Any],
) -> dict[str, Any]:
    result = dict(valuation or {})
    rows = (valuation_history or {}).get("rows") or []
    latest = rows[-1] if rows else {}

    for field in ("pe_ttm", "pb_mrq", "ps_ttm"):
        if result.get(field) in (None, "", []) and latest.get(field) is not None:
            result[field] = latest[field]

    if result.get("market_cap") in (None, "", []):
        if result.get("pe_ttm") is not None and financials.get("net_profit_ttm") is not None:
            result["market_cap"] = round(result["pe_ttm"] * financials["net_profit_ttm"], 4)
        elif result.get("ps_ttm") is not None and financials.get("revenue_ttm") is not None:
            result["market_cap"] = round(result["ps_ttm"] * financials["revenue_ttm"], 4)

    if latest and (valuation or {}).get("error"):
        result["source"] = valuation_history.get("source") or "Baostock history k data API"
        result["source_url"] = valuation_history.get("source_url")
        result["as_of_date"] = latest.get("date") or market.get("as_of_date")
        result["calculation_method"] = (
            "fallback: latest historical PE/PB/PS; market_cap derived from "
            "PE_TTM * net_profit_ttm or PS_TTM * revenue_ttm"
        )
    elif latest and result != (valuation or {}):
        result["fallback_source"] = valuation_history.get("source")
        result["fallback_source_url"] = valuation_history.get("source_url")
    return result


def build_finance_model(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build one canonical set of valuation inputs shared by all report agents."""
    market = snapshot.get("market") or {}
    financials = snapshot.get("financials") or {}
    eastmoney_financials = snapshot.get("eastmoney_financials") or {}
    valuation = snapshot.get("valuation") or {}
    valuation_rows = ((snapshot.get("valuation_history") or {}).get("rows") or [])
    latest_valuation_row = valuation_rows[-1] if valuation_rows else {}

    price = _to_float(market.get("latest_price"))
    price_date = market.get("as_of_date")
    price_source = market.get("kline_source") or market.get("source") or "snapshot.market"

    valuation_close = _to_float(latest_valuation_row.get("close"))
    valuation_date = latest_valuation_row.get("date") or valuation.get("as_of_date")
    if price is None and valuation_close is not None:
        price = valuation_close
        price_date = valuation_date
        price_source = (snapshot.get("valuation_history") or {}).get("source") or valuation.get("source")

    pe_ttm = _to_float(latest_valuation_row.get("pe_ttm") if latest_valuation_row else valuation.get("pe_ttm"))
    pb_mrq = _to_float(latest_valuation_row.get("pb_mrq") if latest_valuation_row else valuation.get("pb_mrq"))
    ps_ttm = _to_float(latest_valuation_row.get("ps_ttm") if latest_valuation_row else valuation.get("ps_ttm"))
    if valuation_close is None and price is not None:
        valuation_close = price

    net_profit_ttm = _to_float(financials.get("net_profit_ttm"))
    eps_ttm = _to_float(financials.get("eps_ttm") or financials.get("eps"))
    eps_q = _to_float(eastmoney_financials.get("eps"))

    implied_shares = None
    if net_profit_ttm not in (None, 0) and eps_ttm not in (None, 0):
        implied_shares = net_profit_ttm / eps_ttm
    elif valuation.get("market_cap") not in (None, 0) and valuation_close not in (None, 0):
        implied_shares = _to_float(valuation.get("market_cap")) / valuation_close

    model: dict[str, Any] = {
        "price_basis": {
            "date": price_date,
            "price": price,
            "source": price_source,
        },
        "valuation_basis": {
            "date": valuation_date,
            "close": valuation_close,
            "pe_ttm": pe_ttm,
            "pb_mrq": pb_mrq,
            "ps_ttm": ps_ttm,
            "source": (snapshot.get("valuation_history") or {}).get("source") or valuation.get("source"),
        },
        "net_profit_ttm": net_profit_ttm,
        "net_profit_q": _to_float(financials.get("net_profit")),
        "eps_ttm": eps_ttm,
        "eps_q": eps_q,
        "implied_shares": implied_shares,
        "calculation_method": "derived from snapshot financials, market price and valuation history",
    }

    if price is not None and implied_shares is not None:
        model["market_cap_at_price_basis"] = implied_shares * price
    if price not in (None, 0) and valuation_close not in (None, 0):
        price_ratio = price / valuation_close
        if pe_ttm is not None:
            model["pe_ttm_at_price_basis"] = pe_ttm * price_ratio
        if pb_mrq is not None:
            model["pb_mrq_at_price_basis"] = pb_mrq * price_ratio
        if ps_ttm is not None:
            model["ps_ttm_at_price_basis"] = ps_ttm * price_ratio
        if valuation_date != price_date:
            model["calculation_method"] = (
                "price adjusted from valuation history close; "
                "PE/PB/PS are scaled by price_basis.price / valuation_basis.close"
            )
    return model


def _kline_row(values: list[str]) -> dict[str, Any]:
    return {
        "date": values[0],
        "open": _to_float(values[1]),
        "close": _to_float(values[2]),
        "high": _to_float(values[3]),
        "low": _to_float(values[4]),
        "volume": _to_float(values[5]),
        "turnover": _to_float(values[6]),
        "amplitude": _to_float(values[7]),
        "pct_chg": _to_float(values[8]),
        "change": _to_float(values[9]),
        "turnover_rate": _to_float(values[10]) if len(values) > 10 else None,
    }


def fetch_market_snapshot(code: str, end_date: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    start_date = (datetime.strptime(end_date, "%Y-%m-%d") - timedelta(days=120)).strftime("%Y-%m-%d")
    payload = _request_json(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        {
            "secid": _eastmoney_secid(code),
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": "101",
            "fqt": "0",
            "beg": start_date.replace("-", ""),
            "end": end_date.replace("-", ""),
        },
    )
    klines = ((payload.get("data") or {}).get("klines") or [])
    if not klines:
        raise RuntimeError("no kline data returned")

    rows = [line.split(",") for line in klines if line]
    kline_rows = [_kline_row(row) for row in rows if len(row) >= 10]
    latest = rows[-1]
    previous = rows[-2] if len(rows) >= 2 else None
    market = {
        "latest_price": _to_float(latest[2]),
        "previous_close": _to_float(previous[2]) if previous else _to_float(latest[1]),
        "high": _to_float(latest[3]),
        "low": _to_float(latest[4]),
        "volume": _to_float(latest[5]),
        "turnover": _to_float(latest[6]),
        "pct_chg": _to_float(latest[8]),
        "kline_source": "Eastmoney kline API",
        "source_url": "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        "as_of_date": latest[0],
    }
    kline = {
        "period": "daily",
        "start_date": kline_rows[0]["date"] if kline_rows else "",
        "end_date": kline_rows[-1]["date"] if kline_rows else "",
        "source": "Eastmoney kline API",
        "source_url": "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        "rows": kline_rows,
    }

    quote_payload = _request_json(
        "https://push2.eastmoney.com/api/qt/stock/get",
        {
            "secid": _eastmoney_secid(code),
            "fields": "f57,f58,f43,f60,f116,f117,f162,f167,f168",
        },
    )
    quote = quote_payload.get("data") or {}
    valuation = {
        "pe_ttm": _to_float(quote.get("f162"), 100),
        "pb_mrq": _to_float(quote.get("f167"), 100),
        "ps_ttm": _to_float(quote.get("f168"), 100),
        "market_cap": _to_float(quote.get("f116")),
        "calculation_time": datetime.now().isoformat(timespec="seconds"),
        "source": "Eastmoney quote API",
        "source_url": "https://push2.eastmoney.com/api/qt/stock/get",
    }
    if quote.get("f58"):
        market["code_name"] = quote.get("f58")
    return market, valuation, kline


def _baostock_login():
    import baostock as bs
    import socket

    try:
        import baostock.common.contants as bs_constants

        bs_constants.BAOSTOCK_SERVER_IP = os.getenv("BAOSTOCK_SERVER_IP", "114.94.20.73")
    except Exception:
        pass
    socket.setdefaulttimeout(float(os.getenv("BAOSTOCK_SOCKET_TIMEOUT_SECONDS", "8")))
    lg = bs.login()
    if getattr(lg, "error_code", "0") != "0":
        raise RuntimeError(getattr(lg, "error_msg", "baostock login failed"))
    return bs


def fetch_baostock_market_snapshot(code: str, end_date: str) -> tuple[dict[str, Any], dict[str, Any]]:
    start_date = (datetime.strptime(end_date, "%Y-%m-%d") - timedelta(days=180)).strftime("%Y-%m-%d")
    bs = None
    try:
        bs = _baostock_login()
        fields = "date,open,high,low,close,volume,amount,pctChg"
        rs = bs.query_history_k_data_plus(
            code,
            fields,
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag="3",
        )
        rows: list[dict[str, Any]] = []
        while rs.next():
            item = dict(zip(rs.fields, rs.get_row_data()))
            rows.append(
                {
                    "date": item.get("date"),
                    "open": _to_float(item.get("open")),
                    "close": _to_float(item.get("close")),
                    "high": _to_float(item.get("high")),
                    "low": _to_float(item.get("low")),
                    "volume": _to_float(item.get("volume")),
                    "turnover": _to_float(item.get("amount")),
                    "pct_chg": _to_float(item.get("pctChg")),
                }
            )
        rows = [row for row in rows if row.get("date") and row.get("close") is not None]
        if not rows:
            raise RuntimeError("no baostock kline data returned")
        latest = rows[-1]
        previous = rows[-2] if len(rows) >= 2 else None
        market = {
            "latest_price": latest.get("close"),
            "previous_close": previous.get("close") if previous else latest.get("open"),
            "high": latest.get("high"),
            "low": latest.get("low"),
            "volume": latest.get("volume"),
            "turnover": latest.get("turnover"),
            "pct_chg": latest.get("pct_chg"),
            "kline_source": "Baostock history k data API",
            "source_url": "http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3",
            "as_of_date": latest.get("date"),
        }
        kline = {
            "period": "daily",
            "start_date": rows[0]["date"],
            "end_date": rows[-1]["date"],
            "source": "Baostock history k data API",
            "source_url": "http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3",
            "rows": rows,
        }
        return market, kline
    finally:
        if bs:
            try:
                bs.logout()
            except Exception:
                pass


def fetch_valuation_history_snapshot(code: str, end_date: str) -> dict[str, Any]:
    start_date = (datetime.strptime(end_date, "%Y-%m-%d") - timedelta(days=380)).strftime("%Y-%m-%d")
    payload = {
        "period": "daily",
        "start_date": start_date,
        "end_date": end_date,
        "source": "Baostock history k data API",
        "source_url": "http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3",
        "rows": [],
    }
    bs = None
    try:
        bs = _baostock_login()
        fields = "date,close,peTTM,pbMRQ,psTTM"
        rs = bs.query_history_k_data_plus(
            code,
            fields,
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag="3",
        )
        rows: list[dict[str, Any]] = []
        while rs.next():
            item = dict(zip(rs.fields, rs.get_row_data()))
            rows.append(
                {
                    "date": item.get("date"),
                    "close": _to_float(item.get("close")),
                    "pe_ttm": _to_float(item.get("peTTM")),
                    "pb_mrq": _to_float(item.get("pbMRQ")),
                    "ps_ttm": _to_float(item.get("psTTM")),
                }
            )
        payload["rows"] = [row for row in rows if row.get("date")]
        if payload["rows"]:
            payload["start_date"] = payload["rows"][0]["date"]
            payload["end_date"] = payload["rows"][-1]["date"]
    except Exception as exc:
        payload["error"] = str(exc)
    finally:
        if bs:
            try:
                bs.logout()
            except Exception:
                pass
    return payload


def _quarter_candidates(trading_date: str, count: int = 12) -> list[tuple[int, int]]:
    current = datetime.strptime(trading_date, "%Y-%m-%d")
    quarter = (current.month - 1) // 3 + 1
    year = current.year
    items: list[tuple[int, int]] = []
    while len(items) < count:
        items.append((year, quarter))
        quarter -= 1
        if quarter == 0:
            year -= 1
            quarter = 4
    return items


def fetch_financial_history_snapshot(code: str, trading_date: str) -> dict[str, Any]:
    payload = {
        "period": "quarterly",
        "source": "Baostock financial APIs",
        "source_url": "http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3",
        "rows": [],
    }
    bs = None
    try:
        bs = _baostock_login()
        rows: list[dict[str, Any]] = []
        for item_year, quarter in _quarter_candidates(trading_date):
            rs = bs.query_profit_data(code=code, year=item_year, quarter=quarter)
            if getattr(rs, "error_code", "0") != "0":
                continue
            while rs.next():
                item = dict(zip(rs.fields, rs.get_row_data()))
                rows.append(
                    {
                        "period": f"{item_year}Q{quarter}",
                        "pub_date": item.get("pubDate"),
                        "stat_date": item.get("statDate"),
                        "revenue": _to_float(item.get("MBRevenue")),
                        "net_profit": _to_float(item.get("netProfit")),
                        "roe": _to_float(item.get("roeAvg")),
                        "gross_margin": _to_float(item.get("gpMargin")),
                        "net_margin": _to_float(item.get("npMargin")),
                        "eps_ttm": _to_float(item.get("epsTTM")),
                    }
                )
        payload["rows"] = sorted(
            {row["period"]: row for row in rows if row.get("period")}.values(),
            key=lambda row: row["period"],
        )
        if payload["rows"]:
            payload["start_period"] = payload["rows"][0]["period"]
            payload["end_period"] = payload["rows"][-1]["period"]
    except Exception as exc:
        payload["error"] = str(exc)
    finally:
        if bs:
            try:
                bs.logout()
            except Exception:
                pass
    return payload


def fetch_financial_snapshot(code: str, trading_date: str) -> dict[str, Any]:
    financials = {
        "revenue": None,
        "net_profit": None,
        "eps": None,
        "roe": None,
        "gross_margin": None,
        "debt_ratio": None,
        "period": "",
        "source": "Baostock financial APIs",
        "source_url": "http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3",
    }
    year = int(trading_date[:4])
    candidates = [(year, 1), (year - 1, 4), (year - 1, 3), (year - 1, 2)]
    bs = None
    try:
        bs = _baostock_login()
        for item_year, quarter in candidates:
            profit = bs.query_profit_data(code=code, year=item_year, quarter=quarter)
            if getattr(profit, "error_code", "0") != "0":
                continue
            rows = []
            while profit.next():
                rows.append(profit.get_row_data())
            if not rows:
                continue
            fields = list(profit.fields)
            row = dict(zip(fields, rows[0]))
            financials.update(
                {
                    "revenue": _to_float(row.get("MBRevenue") or row.get("totalRevenue")),
                    "net_profit": _to_float(row.get("netProfit")),
                    "eps": _to_float(row.get("epsTTM") or row.get("eps")),
                    "roe": _to_float(row.get("roeAvg")),
                    "gross_margin": _to_float(row.get("gpMargin")),
                    "period": f"{item_year}Q{quarter}",
                }
            )
            try:
                balance = bs.query_balance_data(code=code, year=item_year, quarter=quarter)
                if getattr(balance, "error_code", "0") == "0" and balance.next():
                    balance_row = dict(zip(balance.fields, balance.get_row_data()))
                    financials["debt_ratio"] = _to_float(
                        balance_row.get("liabilityToAsset") or balance_row.get("assetLiabilityRatio")
                    )
            except Exception:
                pass
            break
    except Exception as exc:
        financials["error"] = str(exc)
    finally:
        if bs is not None:
            try:
                bs.logout()
            except Exception:
                pass
    return financials


def _load_mcp_news_tool():
    if not MCP_NEWS_TOOL_PATH.exists():
        return None
    prior_services = sys.modules.get("src.services")
    prior_tool_runner = sys.modules.get("src.services.tool_runner")
    try:
        if "src.services.tool_runner" not in sys.modules:
            services_module = types.ModuleType("src.services")
            tool_runner_module = types.ModuleType("src.services.tool_runner")

            def run_tool_with_handling(action, context):
                return action()

            tool_runner_module.run_tool_with_handling = run_tool_with_handling
            sys.modules["src.services"] = services_module
            sys.modules["src.services.tool_runner"] = tool_runner_module

        spec = importlib.util.spec_from_file_location("financial_mcp_news_tool", MCP_NEWS_TOOL_PATH)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None
    finally:
        if prior_services is not None:
            sys.modules["src.services"] = prior_services
        else:
            sys.modules.pop("src.services", None)
        if prior_tool_runner is not None:
            sys.modules["src.services.tool_runner"] = prior_tool_runner
        else:
            sys.modules.pop("src.services.tool_runner", None)


def _parse_crawl_news_markdown(markdown: str) -> list[dict[str, Any]]:
    if not markdown or "No news search results were found" in markdown:
        return []

    source_match = re.search(r"Data source:\s*(.+?)\s+crawled at runtime", markdown, flags=re.I)
    default_source = source_match.group(1).strip() if source_match else "MCP crawl_news"
    sections = re.split(r"\n##\s+\d+\.\s+", "\n" + markdown)
    news: list[dict[str, Any]] = []

    for section in sections[1:]:
        lines = section.strip().splitlines()
        if not lines:
            continue
        title = re.sub(r"\s+", " ", lines[0]).strip()
        url_match = re.search(r"(?m)^-\s*URL:\s*(.+?)\s*$", section)
        url = (url_match.group(1).strip() if url_match else "").strip()
        if url.upper() == "N/A" or not url.startswith(("http://", "https://")):
            continue

        source_match = re.search(r"(?m)^-\s*Source:\s*(.+?)\s*$", section)
        published_match = re.search(r"(?m)^-\s*Published:\s*(.+?)\s*$", section)
        excerpt_match = re.search(r"(?m)^-\s*Article excerpt:\s*(.+?)(?:\n-|$)", section, flags=re.S)
        summary = excerpt_match.group(1).strip() if excerpt_match else ""
        if summary.lower() == "unavailable":
            summary = ""
        publisher = source_match.group(1).strip() if source_match else default_source
        published_at = published_match.group(1).strip() if published_match else ""
        if _is_non_news_page(title, url, summary, published_at):
            continue

        news.append(
            {
                "title": title,
                "url": url,
                "publisher": publisher,
                "published_at": published_at,
                "sentiment": "unknown",
                "summary": re.sub(r"\s+", " ", summary).strip()[:300],
            }
        )
        if len(news) >= 5:
            break
    return news


def _is_non_news_page(title: str, url: str, summary: str, published_at: str) -> bool:
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host in NON_NEWS_HOSTS:
        return True
    if not published_at and not summary and any(term in title for term in NON_NEWS_TITLE_TERMS):
        return True
    return False


def fetch_mcp_news_snapshot(company_name: str, stock_code: str) -> list[dict[str, Any]]:
    module = _load_mcp_news_tool()
    crawl_news_impl = getattr(module, "crawl_news_impl", None) if module else None
    if crawl_news_impl is None:
        return []

    name = company_name or plain_stock_code(stock_code)
    code = plain_stock_code(stock_code)
    queries = [
        " ".join(part for part in [name, code, "最新新闻"] if part).strip(),
        " ".join(part for part in [name, "公司新闻"] if part).strip(),
        " ".join(part for part in [name, "公告"] if part).strip(),
        " ".join(part for part in [name, "半导体"] if part).strip(),
    ]
    queries = [query for index, query in enumerate(queries) if query and query not in queries[:index]]
    if not queries:
        return []

    merged: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for query in queries:
        try:
            markdown = crawl_news_impl(query=query, top_k=5)
        except Exception:
            continue
        for item in _parse_crawl_news_markdown(markdown):
            url = item.get("url") or ""
            if url in seen_urls:
                continue
            seen_urls.add(url)
            merged.append(item)
            if len(merged) >= 5:
                return merged
    return merged


def fetch_google_news_snapshot(company_name: str, stock_code: str) -> list[dict[str, Any]]:
    news: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    name = company_name or stock_code
    for query in (
        f"{name} {plain_stock_code(stock_code)} 股票",
        f"{name} 最新新闻",
        f"{name} 公司新闻",
        f"{name} 公告",
    ):
        rss_url = f"https://news.google.com/rss/search?q={quote(query)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
        try:
            with _session() as session:
                response = session.get(rss_url, timeout=8)
                response.raise_for_status()
            root = ET.fromstring(response.text)
        except Exception:
            continue

        for item in root.findall(".//channel/item")[:5]:
            title = re.sub(r"\s+", " ", item.findtext("title") or "").strip()
            url = (item.findtext("link") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            published = re.sub(r"\s+", " ", item.findtext("pubDate") or "").strip()
            summary = re.sub(r"<[^>]+>", " ", item.findtext("description") or "")
            news.append(
                {
                    "title": title,
                    "url": url,
                    "publisher": "Google News RSS",
                    "published_at": published,
                    "sentiment": "unknown",
                    "summary": re.sub(r"\s+", " ", summary).strip()[:300],
                }
            )
            if len(news) >= 5:
                return news
    return news


def fetch_news_snapshot(company_name: str, stock_code: str) -> list[dict[str, Any]]:
    news = fetch_mcp_news_snapshot(company_name, stock_code)
    if news:
        return news
    return fetch_google_news_snapshot(company_name, stock_code)


def build_quality(snapshot: dict[str, Any]) -> dict[str, Any]:
    missing: list[str] = []
    for section, fields in {
        "market": ["latest_price", "previous_close", "high", "low", "volume", "turnover"],
        "financials": ["revenue", "net_profit", "eps", "roe", "gross_margin", "debt_ratio"],
        "valuation": ["pe_ttm", "pb_mrq", "ps_ttm", "market_cap"],
        "finance_model": ["price_basis", "valuation_basis", "eps_ttm", "implied_shares"],
    }.items():
        payload = snapshot.get(section) or {}
        for field in fields:
            if payload.get(field) in (None, "", []):
                missing.append(f"{section}.{field}")
    source_count = 0
    for section in ("market", "financials", "valuation"):
        if (snapshot.get(section) or {}).get("source_url"):
            source_count += 1
    source_count += sum(1 for item in snapshot.get("news", []) if item.get("url"))
    if not ((snapshot.get("kline") or {}).get("rows")):
        missing.append("kline.rows")
    warnings = ["财务数据为现有数据源口径，尚未接入官方公告/XBRL解析。"]
    if not snapshot.get("news"):
        warnings.append("新闻快照为空，报告中的新闻观点需要人工复核。")
    return {
        "missing_fields": missing,
        "stale_fields": [],
        "source_count": source_count,
        "warnings": warnings,
    }


def build_snapshot(data: dict[str, Any]) -> tuple[dict[str, Any], Path]:
    code = normalize_stock_code(data.get("stock_code", ""))
    company_name = data.get("company_name", "")
    trading_date = data.get("current_date") or datetime.now().strftime("%Y-%m-%d")
    snapshot: dict[str, Any] = {
        "metadata": {
            "stock_code": code,
            "company_name": company_name,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "trading_date": trading_date,
            "query": data.get("query", ""),
        },
        "market": {},
        "financials": {},
        "valuation": {},
        "kline": {},
        "valuation_history": {},
        "financial_history": {},
        "finance_model": {},
        "news": [],
        "quality": {},
    }
    cached_snapshot = load_latest_cached_snapshot(code)

    try:
        market, valuation, kline = fetch_market_snapshot(code, trading_date)
        snapshot["market"] = market
        snapshot["valuation"] = valuation
        snapshot["kline"] = kline
        if not company_name and market.get("code_name"):
            snapshot["metadata"]["company_name"] = market["code_name"]
    except Exception as exc:
        snapshot["valuation"] = {"error": str(exc), "source": "Eastmoney quote API"}
        if cached_snapshot:
            snapshot["market"] = cached_snapshot.get("market") or {}
            snapshot["kline"] = cached_snapshot.get("kline") or {}
            snapshot["valuation_history"] = cached_snapshot.get("valuation_history") or {}
            snapshot["financial_history"] = cached_snapshot.get("financial_history") or {}
            snapshot["financials"] = cached_snapshot.get("financials") or {}
            snapshot["news"] = cached_snapshot.get("news") or []
            snapshot.setdefault("quality", {}).setdefault("warnings", [])
            snapshot["quality"]["warnings"].append(
                "Live market snapshot failed; reused latest cached snapshot for market/kline/history fields."
            )
        elif os.getenv("ENABLE_BAOSTOCK_SNAPSHOT_LIVE", "").lower() in {"1", "true", "yes", "on"}:
            try:
                market, kline = fetch_baostock_market_snapshot(code, trading_date)
                snapshot["market"] = market
                snapshot["kline"] = kline
                snapshot.setdefault("quality", {})
            except Exception as fallback_exc:
                snapshot["market"] = {"error": str(exc), "fallback_error": str(fallback_exc), "kline_source": "Eastmoney kline API"}
                snapshot["kline"] = {"error": str(exc), "fallback_error": str(fallback_exc), "source": "Eastmoney kline API", "rows": []}
        else:
            snapshot["market"] = {"error": str(exc), "kline_source": "Eastmoney kline API"}
            snapshot["kline"] = {"error": str(exc), "source": "Eastmoney kline API", "rows": []}

    if code and (not snapshot["financials"]) and os.getenv("ENABLE_BAOSTOCK_SNAPSHOT_LIVE", "").lower() in {"1", "true", "yes", "on"}:
        snapshot["financials"] = fetch_financial_snapshot(code, trading_date)
    elif not snapshot["financials"]:
        snapshot["financials"] = (cached_snapshot or {}).get("financials") or {}

    if code and (not snapshot["valuation_history"]) and os.getenv("ENABLE_BAOSTOCK_SNAPSHOT_LIVE", "").lower() in {"1", "true", "yes", "on"}:
        snapshot["valuation_history"] = fetch_valuation_history_snapshot(code, trading_date)
    elif not snapshot["valuation_history"]:
        snapshot["valuation_history"] = (cached_snapshot or {}).get("valuation_history") or {}

    if code and (not snapshot["financial_history"]) and os.getenv("ENABLE_BAOSTOCK_SNAPSHOT_LIVE", "").lower() in {"1", "true", "yes", "on"}:
        snapshot["financial_history"] = fetch_financial_history_snapshot(code, trading_date)
    elif not snapshot["financial_history"]:
        snapshot["financial_history"] = (cached_snapshot or {}).get("financial_history") or {}

    eastmoney_financials: dict[str, Any] = {}
    if code:
        try:
            eastmoney_financials = fetch_eastmoney_financial_snapshot(code)
            snapshot["eastmoney_financials"] = eastmoney_financials
        except Exception as exc:
            snapshot["eastmoney_financials"] = {
                "error": str(exc),
                "source": "Eastmoney financial statement API",
                "source_url": "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            }
    snapshot["financials"] = enrich_financial_snapshot(
        snapshot["financials"],
        snapshot["financial_history"],
        eastmoney_financials,
    )
    snapshot["valuation"] = derive_valuation_fallback(
        snapshot["valuation"],
        snapshot["market"],
        snapshot["financials"],
        snapshot["valuation_history"],
    )
    snapshot["finance_model"] = build_finance_model(snapshot)
    snapshot["news"] = fetch_news_snapshot(snapshot["metadata"].get("company_name") or company_name, code)
    snapshot["quality"] = build_quality(snapshot)

    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{plain_stock_code(code) or 'unknown'}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path = SNAPSHOT_DIR / filename
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot, path
