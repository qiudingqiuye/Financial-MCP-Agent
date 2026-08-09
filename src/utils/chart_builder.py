"""Generate report charts from auditable snapshots."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CHART_DIR = PROJECT_ROOT / "charts"
MA_WINDOWS = [5, 10, 20, 60]


def _safe_stem(value: str) -> str:
    keep = []
    for char in value:
        if char.isalnum() or char in {"_", "-", "."} or "\u4e00" <= char <= "\u9fff":
            keep.append(char)
        else:
            keep.append("_")
    return "".join(keep).strip("_") or "chart"


def _chart_markdown_path(path: Path) -> str:
    return "../charts/" + path.name


def _setup_matplotlib():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _style_axis(axis):
    axis.grid(True, axis="y", linestyle="--", linewidth=0.7, alpha=0.24)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    axis.spines["left"].set_color("#d7c8b8")
    axis.spines["bottom"].set_color("#d7c8b8")


def _prepare_kline_frame(snapshot: dict[str, Any]) -> pd.DataFrame:
    rows = ((snapshot.get("kline") or {}).get("rows") or [])
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    required = ["date", "open", "close", "high", "low", "volume"]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError("kline missing columns: " + ", ".join(missing))
    optional = [column for column in ["turnover", "pct_chg"] if column in frame.columns]
    frame = frame[required + optional].copy()
    frame["date"] = pd.to_datetime(frame["date"])
    for column in ["open", "close", "high", "low", "volume"]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["date", "open", "close", "high", "low"]).sort_values("date")
    for window in MA_WINDOWS:
        frame[f"ma{window}"] = frame["close"].rolling(window=window).mean()
    return frame


def _prepare_valuation_frame(snapshot: dict[str, Any]) -> pd.DataFrame:
    rows = ((snapshot.get("valuation_history") or {}).get("rows") or [])
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["date"] = pd.to_datetime(frame["date"])
    for column in ["close", "pe_ttm", "pb_mrq", "ps_ttm"]:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.dropna(subset=["date"]).sort_values("date")


def _prepare_financial_frame(snapshot: dict[str, Any]) -> pd.DataFrame:
    rows = ((snapshot.get("financial_history") or {}).get("rows") or [])
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    for column in ["revenue", "net_profit", "roe", "gross_margin", "net_margin"]:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.sort_values("period")


def _apply_date_ticks(axis, frame: pd.DataFrame, date_column: str = "date"):
    values = list(range(len(frame)))
    step = max(len(frame) // 8, 1)
    ticks = values[::step]
    labels = [frame.iloc[idx][date_column].strftime("%Y-%m-%d") for idx in ticks]
    axis.set_xticks(ticks)
    axis.set_xticklabels(labels, rotation=30, ha="right")


def _plot_daily_kline(frame: pd.DataFrame, output_path: Path, title: str) -> dict[str, Any]:
    plt = _setup_matplotlib()
    from matplotlib.patches import Rectangle

    recent = frame.tail(120).reset_index(drop=True)
    x_values = list(range(len(recent)))
    fig, (ax_price, ax_volume) = plt.subplots(
        2,
        1,
        figsize=(13, 7.5),
        gridspec_kw={"height_ratios": [3.4, 1], "hspace": 0.06},
        sharex=True,
    )
    fig.patch.set_facecolor("#f7f3ee")
    ax_price.set_facecolor("#fffdf9")
    ax_volume.set_facecolor("#fffdf9")

    for idx, row in recent.iterrows():
        color = "#c33a32" if row["close"] >= row["open"] else "#188052"
        ax_price.vlines(idx, row["low"], row["high"], color=color, linewidth=1.1, alpha=0.95)
        body_low = min(row["open"], row["close"])
        body_height = max(abs(row["close"] - row["open"]), 0.02)
        ax_price.add_patch(Rectangle((idx - 0.32, body_low), 0.64, body_height, facecolor=color, edgecolor=color, alpha=0.88))
        if pd.notna(row.get("volume")):
            ax_volume.bar(idx, row["volume"], color=color, width=0.66, alpha=0.72)

    ma_colors = {5: "#1f77b4", 10: "#ff9900", 20: "#7b3fb2", 60: "#53636b"}
    for window in MA_WINDOWS:
        column = f"ma{window}"
        if column in recent and recent[column].notna().any():
            ax_price.plot(x_values, recent[column], label=f"MA{window}", linewidth=1.4, color=ma_colors[window])

    ax_price.set_title(title, loc="left", fontsize=16, fontweight="bold", pad=14)
    ax_price.set_ylabel("Price")
    ax_volume.set_ylabel("Volume")
    ax_price.legend(loc="upper left", ncol=4, frameon=False, fontsize=9)
    _style_axis(ax_price)
    _style_axis(ax_volume)
    _apply_date_ticks(ax_volume, recent)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {"start_date": recent["date"].min().strftime("%Y-%m-%d"), "end_date": recent["date"].max().strftime("%Y-%m-%d"), "row_count": int(len(recent))}


def _plot_volume(frame: pd.DataFrame, output_path: Path, title: str) -> dict[str, Any]:
    plt = _setup_matplotlib()
    recent = frame.tail(120).reset_index(drop=True)
    colors = ["#c33a32" if row["close"] >= row["open"] else "#188052" for _, row in recent.iterrows()]
    fig, axis = plt.subplots(figsize=(13, 4.2))
    fig.patch.set_facecolor("#f7f3ee")
    axis.set_facecolor("#fffdf9")
    axis.bar(range(len(recent)), recent["volume"], color=colors, width=0.72, alpha=0.76)
    axis.plot(range(len(recent)), recent["volume"].rolling(5).mean(), color="#1f77b4", linewidth=1.5, label="VOL MA5")
    axis.plot(range(len(recent)), recent["volume"].rolling(20).mean(), color="#ff9900", linewidth=1.5, label="VOL MA20")
    axis.set_title(title, loc="left", fontsize=15, fontweight="bold")
    axis.set_ylabel("Volume")
    axis.legend(frameon=False)
    _style_axis(axis)
    _apply_date_ticks(axis, recent)
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {"start_date": recent["date"].min().strftime("%Y-%m-%d"), "end_date": recent["date"].max().strftime("%Y-%m-%d"), "row_count": int(len(recent))}


def _plot_macd(frame: pd.DataFrame, output_path: Path, title: str) -> dict[str, Any]:
    plt = _setup_matplotlib()
    recent = frame.copy()
    ema12 = recent["close"].ewm(span=12, adjust=False).mean()
    ema26 = recent["close"].ewm(span=26, adjust=False).mean()
    recent["dif"] = ema12 - ema26
    recent["dea"] = recent["dif"].ewm(span=9, adjust=False).mean()
    recent["macd"] = (recent["dif"] - recent["dea"]) * 2
    recent = recent.tail(120).reset_index(drop=True)
    colors = ["#c33a32" if value >= 0 else "#188052" for value in recent["macd"]]
    fig, axis = plt.subplots(figsize=(13, 4.6))
    fig.patch.set_facecolor("#f7f3ee")
    axis.set_facecolor("#fffdf9")
    axis.bar(range(len(recent)), recent["macd"], color=colors, width=0.72, alpha=0.70, label="MACD")
    axis.plot(range(len(recent)), recent["dif"], color="#1f77b4", linewidth=1.5, label="DIF")
    axis.plot(range(len(recent)), recent["dea"], color="#ff9900", linewidth=1.5, label="DEA")
    axis.axhline(0, color="#6d6d6d", linewidth=0.9, alpha=0.5)
    axis.set_title(title, loc="left", fontsize=15, fontweight="bold")
    axis.legend(frameon=False, ncol=3)
    _style_axis(axis)
    _apply_date_ticks(axis, recent)
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {"start_date": recent["date"].min().strftime("%Y-%m-%d"), "end_date": recent["date"].max().strftime("%Y-%m-%d"), "row_count": int(len(recent))}


def _plot_rsi_kdj(frame: pd.DataFrame, output_path: Path, title: str) -> dict[str, Any]:
    plt = _setup_matplotlib()
    data = frame.copy()
    delta = data["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, pd.NA)
    data["rsi14"] = 100 - (100 / (1 + rs))
    low_n = data["low"].rolling(9).min()
    high_n = data["high"].rolling(9).max()
    rsv = (data["close"] - low_n) / (high_n - low_n).replace(0, pd.NA) * 100
    data["k"] = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    data["d"] = data["k"].ewm(alpha=1 / 3, adjust=False).mean()
    data["j"] = 3 * data["k"] - 2 * data["d"]
    recent = data.tail(120).reset_index(drop=True)

    fig, (ax_rsi, ax_kdj) = plt.subplots(2, 1, figsize=(13, 6.4), sharex=True, gridspec_kw={"hspace": 0.08})
    fig.patch.set_facecolor("#f7f3ee")
    for axis in (ax_rsi, ax_kdj):
        axis.set_facecolor("#fffdf9")
    ax_rsi.plot(range(len(recent)), recent["rsi14"], color="#7b3fb2", linewidth=1.6, label="RSI14")
    ax_rsi.axhline(70, color="#c33a32", linewidth=0.9, alpha=0.5)
    ax_rsi.axhline(30, color="#188052", linewidth=0.9, alpha=0.5)
    ax_rsi.set_title(title, loc="left", fontsize=15, fontweight="bold")
    ax_rsi.set_ylabel("RSI")
    ax_rsi.legend(frameon=False)
    ax_kdj.plot(range(len(recent)), recent["k"], color="#1f77b4", linewidth=1.4, label="K")
    ax_kdj.plot(range(len(recent)), recent["d"], color="#ff9900", linewidth=1.4, label="D")
    ax_kdj.plot(range(len(recent)), recent["j"], color="#c33a32", linewidth=1.2, label="J")
    ax_kdj.set_ylabel("KDJ")
    ax_kdj.legend(frameon=False, ncol=3)
    _style_axis(ax_rsi)
    _style_axis(ax_kdj)
    _apply_date_ticks(ax_kdj, recent)
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {"start_date": recent["date"].min().strftime("%Y-%m-%d"), "end_date": recent["date"].max().strftime("%Y-%m-%d"), "row_count": int(len(recent))}


def _plot_valuation(frame: pd.DataFrame, output_path: Path, title: str) -> dict[str, Any]:
    plt = _setup_matplotlib()
    recent = frame.tail(240).reset_index(drop=True)
    if recent[["pe_ttm", "pb_mrq"]].dropna(how="all").empty:
        raise ValueError("valuation history has no PE/PB values")
    fig, axis = plt.subplots(figsize=(13, 4.8))
    fig.patch.set_facecolor("#f7f3ee")
    axis.set_facecolor("#fffdf9")
    axis.plot(range(len(recent)), recent["pe_ttm"], color="#c33a32", linewidth=1.5, label="PE-TTM")
    ax_pb = axis.twinx()
    ax_pb.plot(range(len(recent)), recent["pb_mrq"], color="#1f77b4", linewidth=1.5, label="PB-MRQ")
    axis.set_title(title, loc="left", fontsize=15, fontweight="bold")
    axis.set_ylabel("PE")
    ax_pb.set_ylabel("PB")
    lines, labels = axis.get_legend_handles_labels()
    lines2, labels2 = ax_pb.get_legend_handles_labels()
    axis.legend(lines + lines2, labels + labels2, frameon=False, ncol=2)
    _style_axis(axis)
    ax_pb.spines["top"].set_visible(False)
    ax_pb.spines["left"].set_visible(False)
    ax_pb.spines["right"].set_color("#d7c8b8")
    _apply_date_ticks(axis, recent)
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {"start_date": recent["date"].min().strftime("%Y-%m-%d"), "end_date": recent["date"].max().strftime("%Y-%m-%d"), "row_count": int(len(recent))}


def _plot_fundamentals(frame: pd.DataFrame, output_path: Path, title: str) -> dict[str, Any]:
    plt = _setup_matplotlib()
    data = frame.tail(12).reset_index(drop=True)
    if data[["revenue", "net_profit", "roe"]].dropna(how="all").empty:
        raise ValueError("financial history has no plottable values")
    fig, axis = plt.subplots(figsize=(13, 5.2))
    fig.patch.set_facecolor("#f7f3ee")
    axis.set_facecolor("#fffdf9")
    x_values = range(len(data))
    if data["revenue"].notna().any():
        axis.bar([x - 0.18 for x in x_values], data["revenue"] / 100000000, width=0.36, color="#9d6b43", alpha=0.72, label="Revenue (100M)")
    if data["net_profit"].notna().any():
        axis.bar([x + 0.18 for x in x_values], data["net_profit"] / 100000000, width=0.36, color="#1f77b4", alpha=0.72, label="Net Profit (100M)")
    ax_roe = axis.twinx()
    if data["roe"].notna().any():
        ax_roe.plot(x_values, data["roe"] * 100, color="#c33a32", marker="o", linewidth=1.7, label="ROE %")
    axis.set_title(title, loc="left", fontsize=15, fontweight="bold")
    axis.set_ylabel("Amount")
    ax_roe.set_ylabel("ROE %")
    axis.set_xticks(list(x_values))
    axis.set_xticklabels(data["period"], rotation=30, ha="right")
    lines, labels = axis.get_legend_handles_labels()
    lines2, labels2 = ax_roe.get_legend_handles_labels()
    axis.legend(lines + lines2, labels + labels2, frameon=False, ncol=3)
    _style_axis(axis)
    ax_roe.spines["top"].set_visible(False)
    ax_roe.spines["left"].set_visible(False)
    ax_roe.spines["right"].set_color("#d7c8b8")
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {"start_period": data["period"].iloc[0], "end_period": data["period"].iloc[-1], "row_count": int(len(data))}


def _extract_target_range(report_text: str) -> list[float]:
    if not report_text:
        return []
    table_targets: list[float] = []
    in_target_table = False
    target_index = -1
    for raw_line in report_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            in_target_table = False
            target_index = -1
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if "目标价" in cells:
            in_target_table = True
            target_index = cells.index("目标价")
            continue
        if not in_target_table or target_index < 0 or set(line.replace("|", "").strip()) <= {"-", ":"}:
            continue
        if len(cells) <= target_index:
            continue
        for value in re.findall(r"\d+(?:\.\d+)?", cells[target_index]):
            try:
                number = float(value)
            except ValueError:
                continue
            if 10 <= number <= 10000:
                table_targets.append(number)
    if table_targets:
        return [min(table_targets), max(table_targets)]
    patterns = [
        r"目标价[^\d]{0,40}(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)",
        r"目标区间[^\d]{0,40}(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)",
        r"目标价[^\d]{0,40}(\d+(?:\.\d+)?)",
        r"目标价格[^\d]{0,40}(\d+(?:\.\d+)?)",
    ]
    for pattern in patterns:
        match = re.search(pattern, report_text)
        if match:
            numbers = [float(item) for item in match.groups() if item]
            if numbers:
                return numbers if len(numbers) == 2 else [numbers[0], numbers[0]]
    return []


def _plot_target_tracking(frame: pd.DataFrame, output_path: Path, title: str, report_text: str) -> dict[str, Any]:
    target_range = _extract_target_range(report_text)
    if not target_range:
        raise ValueError("report has no target price range")
    recent = frame.tail(120).reset_index(drop=True)
    plt = _setup_matplotlib()
    fig, axis = plt.subplots(figsize=(13, 4.8))
    fig.patch.set_facecolor("#f7f3ee")
    axis.set_facecolor("#fffdf9")
    axis.plot(range(len(recent)), recent["close"], color="#1f77b4", linewidth=1.8, label="Actual Close")
    low_target, high_target = min(target_range), max(target_range)
    axis.axhspan(low_target, high_target, color="#c33a32", alpha=0.14, label=f"Target {low_target:g}-{high_target:g}")
    axis.axhline(low_target, color="#c33a32", linewidth=1.0, alpha=0.55)
    axis.axhline(high_target, color="#c33a32", linewidth=1.0, alpha=0.55)
    axis.set_title(title, loc="left", fontsize=15, fontweight="bold")
    axis.set_ylabel("Price")
    axis.legend(frameon=False)
    _style_axis(axis)
    _apply_date_ticks(axis, recent)
    fig.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return {
        "start_date": recent["date"].min().strftime("%Y-%m-%d"),
        "end_date": recent["date"].max().strftime("%Y-%m-%d"),
        "row_count": int(len(recent)),
        "target_range": [low_target, high_target],
    }


def _chart_record(chart_type: str, path: Path, details: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    source = (snapshot.get("kline") or {}).get("source")
    source_url = (snapshot.get("kline") or {}).get("source_url")
    if chart_type == "valuation_trend":
        source = (snapshot.get("valuation_history") or {}).get("source")
        source_url = (snapshot.get("valuation_history") or {}).get("source_url")
    if chart_type == "fundamental_trend":
        source = (snapshot.get("financial_history") or {}).get("source")
        source_url = (snapshot.get("financial_history") or {}).get("source_url")
    return {
        "type": chart_type,
        "path": str(path),
        "markdown_path": _chart_markdown_path(path),
        "source": source,
        "source_url": source_url,
        **details,
    }


def generate_report_charts(
    snapshot: dict[str, Any] | None,
    *,
    report_stem: str,
    company_name: str = "",
    report_text: str = "",
) -> dict[str, Any]:
    """Generate charts from snapshot data and return path metadata."""
    result: dict[str, Any] = {
        "chart_paths": [],
        "chart_markdown_paths": [],
        "chart_metadata_path": "",
        "warnings": [],
    }
    if not snapshot:
        result["warnings"].append("snapshot missing")
        return result

    safe_stem = _safe_stem(report_stem)
    metadata_path = CHART_DIR / f"{safe_stem}_charts.json"
    meta = snapshot.get("metadata") or {}
    title_name = company_name or meta.get("company_name") or meta.get("stock_code") or "Stock"
    code = meta.get("stock_code") or ""
    charts: list[dict[str, Any]] = []

    def add_chart(chart_type: str, suffix: str, plotter, frame: pd.DataFrame, title: str, *args):
        if frame.empty:
            result["warnings"].append(f"{chart_type}: no data")
            return
        path = CHART_DIR / f"{safe_stem}_{suffix}.png"
        try:
            details = plotter(frame, path, title, *args)
            charts.append(_chart_record(chart_type, path, details, snapshot))
        except Exception as exc:
            result["warnings"].append(f"{chart_type}: {exc}")

    kline_frame = _prepare_kline_frame(snapshot)
    valuation_frame = _prepare_valuation_frame(snapshot)
    financial_frame = _prepare_financial_frame(snapshot)

    add_chart("daily_kline", "daily_kline", _plot_daily_kline, kline_frame, f"{title_name} {code} Daily Kline")
    add_chart("volume", "volume", _plot_volume, kline_frame, f"{title_name} Volume")
    add_chart("macd", "macd", _plot_macd, kline_frame, f"{title_name} MACD")
    add_chart("rsi_kdj", "rsi_kdj", _plot_rsi_kdj, kline_frame, f"{title_name} RSI / KDJ")
    add_chart("valuation_trend", "valuation_trend", _plot_valuation, valuation_frame, f"{title_name} PE / PB Trend")
    add_chart("fundamental_trend", "fundamental_trend", _plot_fundamentals, financial_frame, f"{title_name} Fundamentals")
    add_chart("target_tracking", "target_tracking", _plot_target_tracking, kline_frame, f"{title_name} Target vs Actual", report_text)

    if not charts:
        result["warnings"].append("no charts generated")
        return result

    metadata = {"report_stem": report_stem, "charts": charts, "warnings": result["warnings"]}
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    result["chart_paths"] = [chart["path"] for chart in charts]
    result["chart_markdown_paths"] = [chart["markdown_path"] for chart in charts]
    result["chart_metadata_path"] = str(metadata_path)
    return result


def build_technical_chart_section(chart_info: dict[str, Any], company_name: str = "") -> str:
    paths = chart_info.get("chart_markdown_paths") or []
    if not paths:
        return ""
    labels = {
        "daily_kline": f"{company_name}日K线与均线" if company_name else "日K线与均线",
        "volume": f"{company_name}成交量" if company_name else "成交量",
        "macd": f"{company_name}MACD" if company_name else "MACD",
        "rsi_kdj": f"{company_name}RSI/KDJ" if company_name else "RSI/KDJ",
        "valuation_trend": f"{company_name}PE/PB估值趋势" if company_name else "PE/PB估值趋势",
        "fundamental_trend": f"{company_name}营收/净利润/ROE" if company_name else "营收/净利润/ROE",
        "target_tracking": f"{company_name}目标价与实际走势" if company_name else "目标价与实际走势",
    }
    charts = []
    metadata_path = chart_info.get("chart_metadata_path")
    if metadata_path and Path(metadata_path).exists():
        try:
            charts = json.loads(Path(metadata_path).read_text(encoding="utf-8")).get("charts", [])
        except Exception:
            charts = []
    if not charts:
        charts = [{"type": "", "markdown_path": path} for path in paths]
    lines = ["## 技术图表", ""]
    for chart in charts:
        path = chart.get("markdown_path")
        if not path:
            continue
        alt = labels.get(chart.get("type"), f"{company_name}图表" if company_name else "图表")
        lines.append(f"![{alt}]({path})")
        lines.append("")
    if metadata_path:
        lines.append(f"- 图表元数据：`{metadata_path}`")
    warnings = chart_info.get("warnings") or []
    if warnings:
        lines.append(f"- 图表生成提醒：{'；'.join(warnings)}")
    return "\n".join(lines).rstrip()
