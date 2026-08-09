"""Report tracking and daily follow-up utilities."""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from src.utils.snapshot_builder import build_snapshot, normalize_stock_code, plain_stock_code


PROJECT_ROOT = Path(__file__).resolve().parents[2]
TRACKING_DIR = PROJECT_ROOT / "tracking"
INDEX_PATH = TRACKING_DIR / "report_index.jsonl"
UPDATES_DIR = TRACKING_DIR / "updates"


def _extract_first(pattern: str, text: str) -> str:
    match = re.search(pattern, text, flags=re.I | re.S)
    if not match:
        return ""
    return (match.group(1) if match.lastindex else match.group(0)).strip()


def _extract_price_levels(text: str, labels: tuple[str, ...]) -> list[float]:
    levels: list[float] = []
    label_pattern = "|".join(re.escape(label) for label in labels)
    for line in text.splitlines():
        if not re.search(label_pattern, line, flags=re.I):
            continue
        if line.strip().startswith("|"):
            is_support_query = any(label in labels for label in ("S1", "S2", "强支撑", "中期支撑"))
            is_resistance_query = any(label in labels for label in ("R1", "R2", "R3", "压力"))
            if is_support_query and not re.search(r"\bS\d|支撑", line, flags=re.I):
                continue
            if is_resistance_query and not re.search(r"\bR\d|阻力|压力", line, flags=re.I):
                continue
        else:
            if not re.search(r"\b[SR]\d", line, flags=re.I):
                continue
        source = line
        if line.strip().startswith("|"):
            cells = [cell.strip("* `") for cell in line.strip().strip("|").split("|")]
            if len(cells) >= 2:
                label_cell = cells[0]
                is_support_query = any(label in labels for label in ("S1", "S2", "强支撑", "中期支撑"))
                is_resistance_query = any(label in labels for label in ("R1", "R2", "R3", "压力"))
                if is_support_query and not re.search(r"\bS\d|支撑", label_cell, flags=re.I):
                    continue
                if is_resistance_query and not re.search(r"\bR\d|阻力|压力", label_cell, flags=re.I):
                    continue
                source = cells[1]
        cleaned = re.sub(label_pattern, " ", source, flags=re.I)
        for raw in re.findall(r"\d+(?:\.\d+)?", cleaned):
            try:
                value = float(raw)
            except ValueError:
                continue
            if 10 <= value <= 1000:
                levels.append(value)
    return sorted(set(levels))


def _extract_target_range(text: str) -> list[float]:
    patterns = [
        r"目标(?:价|区间)?[^\d]{0,20}(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)",
        r"合理(?:估值)?区间[^\d]{0,20}(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return [float(match.group(1)), float(match.group(2))]
    return []


def build_tracking_record(
    *,
    report_path: str | Path,
    report_text: str,
    stock_code: str,
    snapshot_path: str | None,
    validation_path: str | None,
    validation_json_path: str | None,
    chart_paths: list[str] | None = None,
) -> dict[str, Any]:
    report_path = Path(report_path)
    report_id = report_path.stem
    return {
        "report_id": report_id,
        "stock_code": normalize_stock_code(stock_code),
        "report_path": str(report_path),
        "snapshot_path": snapshot_path or "",
        "validation_path": validation_path or "",
        "validation_json_path": validation_json_path or "",
        "chart_paths": chart_paths or [],
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "recommendation": _extract_first(r"(?:综合评级|投资建议|评级)[:：]\s*([^\n]+)", report_text),
        "risk_level": _extract_first(r"风险等级[:：]\s*([^\n]+)", report_text),
        "support_levels": _extract_price_levels(report_text, ("支撑", "S1", "S2", "强支撑", "中期支撑")),
        "resistance_levels": _extract_price_levels(report_text, ("阻力", "R1", "R2", "R3", "压力")),
        "target_range": _extract_target_range(report_text),
        "invalidation_conditions": _extract_first(r"(?:失效条件|止损|跌破)[^\n]*", report_text),
    }


def register_report(
    *,
    report_path: str | Path,
    report_text: str,
    stock_code: str,
    snapshot_path: str | None,
    validation_path: str | None,
    validation_json_path: str | None,
    chart_paths: list[str] | None = None,
) -> str:
    TRACKING_DIR.mkdir(parents=True, exist_ok=True)
    record = build_tracking_record(
        report_path=report_path,
        report_text=report_text,
        stock_code=stock_code,
        snapshot_path=snapshot_path,
        validation_path=validation_path,
        validation_json_path=validation_json_path,
        chart_paths=chart_paths,
    )
    existing = []
    if INDEX_PATH.exists():
        existing = [json.loads(line) for line in INDEX_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    existing = [item for item in existing if item.get("report_id") != record["report_id"]]
    existing.append(record)
    INDEX_PATH.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in existing) + "\n", encoding="utf-8")
    return record["report_id"]


def load_report_index() -> list[dict[str, Any]]:
    if not INDEX_PATH.exists():
        return []
    return [json.loads(line) for line in INDEX_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


def _max_drawdown(reference_price: float | None, current_price: float | None) -> float | None:
    if not reference_price or not current_price:
        return None
    return round((current_price - reference_price) / reference_price * 100, 2)


def evaluate_record(record: dict[str, Any], as_of_date: str) -> tuple[dict[str, Any], str]:
    snapshot, snapshot_path = build_snapshot(
        {
            "stock_code": record.get("stock_code"),
            "company_name": "",
            "current_date": as_of_date,
            "query": f"tracking {record.get('stock_code')}",
        }
    )
    market = snapshot.get("market") or {}
    current_price = market.get("latest_price")
    original_snapshot = {}
    if record.get("snapshot_path") and Path(record["snapshot_path"]).exists():
        original_snapshot = json.loads(Path(record["snapshot_path"]).read_text(encoding="utf-8"))
    original_price = ((original_snapshot.get("market") or {}).get("latest_price"))

    support_levels = record.get("support_levels") or []
    resistance_levels = record.get("resistance_levels") or []
    target_range = record.get("target_range") or []
    update = {
        "report_id": record.get("report_id"),
        "stock_code": record.get("stock_code"),
        "as_of_date": as_of_date,
        "tracking_snapshot_path": str(snapshot_path),
        "current_price": current_price,
        "original_price": original_price,
        "metrics": {
            "short_term_direction_hit": None if not original_price or not current_price else current_price >= original_price,
            "support_respected": None if not support_levels or not current_price else current_price >= min(support_levels),
            "resistance_breakout": None if not resistance_levels or not current_price else current_price >= min(resistance_levels),
            "target_reached": None if not target_range or not current_price else current_price >= min(target_range),
            "max_drawdown_since_report": _max_drawdown(original_price, current_price),
        },
    }
    markdown = "\n".join(
        [
            "# 报告复盘结果",
            "",
            f"- 报告ID：`{record.get('report_id')}`",
            f"- 股票代码：`{record.get('stock_code')}`",
            f"- 复盘日期：{as_of_date}",
            f"- 原始价格：{original_price if original_price is not None else 'N/A'}",
            f"- 当前价格：{current_price if current_price is not None else 'N/A'}",
            "",
            "## 命中率指标",
            "",
            "| 指标 | 结果 |",
            "| --- | --- |",
            *[f"| {key} | {value} |" for key, value in update["metrics"].items()],
        ]
    )
    return update, markdown


def track_reports(as_of_date: str, report_id: str | None = None) -> list[Path]:
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for record in load_report_index():
        if report_id and record.get("report_id") != report_id:
            continue
        update, markdown = evaluate_record(record, as_of_date)
        stem = f"{record['report_id']}_{as_of_date.replace('-', '')}"
        json_path = UPDATES_DIR / f"{stem}.json"
        md_path = UPDATES_DIR / f"{stem}.md"
        json_path.write_text(json.dumps(update, ensure_ascii=False, indent=2), encoding="utf-8")
        md_path.write_text(markdown, encoding="utf-8")
        outputs.extend([json_path, md_path])
    return outputs


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Track generated stock reports against later market data.")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="Tracking date in YYYY-MM-DD")
    parser.add_argument("--report-id", help="Optional single report id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    outputs = track_reports(args.date, report_id=args.report_id)
    for output in outputs:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
