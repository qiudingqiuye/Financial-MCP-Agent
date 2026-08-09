from __future__ import annotations

import hashlib
import html
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from src.report_exporter import export_docx
from src.utils.tracking import track_reports

HOST = "127.0.0.1"
PORT = int(os.getenv("FINANCE_WEB_PORT", "8765"))
USERNAME = os.getenv("FINANCE_WEB_USERNAME", "user")
PASSWORD = os.getenv("FINANCE_WEB_PASSWORD", "12345678")
SESSION_COOKIE = "finance_auth"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXPORT_DIR = PROJECT_ROOT / "reports" / "exports"

executor = ThreadPoolExecutor(max_workers=1)
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
captcha_lock = threading.Lock()
captcha_store: dict[str, dict] = {}
session_lock = threading.Lock()
session_store: dict[str, dict] = {}

POSITIVE_PHRASES = [
    "稳健",
    "增长",
    "表现良好",
    "强劲",
    "健康",
    "具备较高的投资价值",
    "继续持有",
    "领先地位",
]


def normalize_stock_code(stock_code: str) -> str:
    code = (stock_code or "").strip().lower().replace(" ", "")
    if len(code) == 9 and code[:3] in {"sh.", "sz."}:
        return code
    digits = "".join(ch for ch in code if ch.isdigit())
    if len(digits) != 6:
        return code
    if digits.startswith("6"):
        return f"sh.{digits}"
    if digits.startswith(("0", "3")):
        return f"sz.{digits}"
    return digits


def build_user_query(company_name: str, stock_code: str) -> str:
    plain_code = normalize_stock_code(stock_code).replace("sh.", "").replace("sz.", "")
    return f"帮我分析 {company_name.strip()}({plain_code}) 的股票"


def find_latest_final_report_artifacts(started_at: float) -> dict:
    log_root = PROJECT_ROOT / "logs"
    if not log_root.exists():
        return {}
    log_candidates = sorted(
        [
            path
            for path in log_root.iterdir()
            if path.is_dir() and path.stat().st_mtime >= started_at - 2
        ],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for log_dir in log_candidates:
        info_path = log_dir / "reports" / "final_report_info.json"
        if not info_path.exists():
            continue
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        report_path = Path(info.get("report_path") or "")
        if report_path and not report_path.is_absolute():
            report_path = PROJECT_ROOT / report_path
        if not report_path.exists():
            continue
        validation_path_value = info.get("validation_report_path") or ""
        validation_path = Path(validation_path_value) if validation_path_value else Path()
        if validation_path_value and not validation_path.is_absolute():
            validation_path = PROJECT_ROOT / validation_path
        if not validation_path_value or not validation_path.exists():
            candidate = report_path.with_name(f"{report_path.stem}_validation.md")
            validation_path = candidate if candidate.exists() else Path()
        validation_json_path_value = info.get("validation_json_path") or ""
        validation_json_path = Path(validation_json_path_value) if validation_json_path_value else Path()
        if validation_json_path_value and not validation_json_path.is_absolute():
            validation_json_path = PROJECT_ROOT / validation_json_path
        if (not validation_json_path_value or not validation_json_path.exists()) and validation_path:
            candidate = validation_path.with_suffix(".json")
            validation_json_path = candidate if candidate.exists() else Path()
        snapshot_path_value = info.get("snapshot_path") or ""
        snapshot_path = Path(snapshot_path_value) if snapshot_path_value else Path()
        if snapshot_path_value and not snapshot_path.is_absolute():
            snapshot_path = PROJECT_ROOT / snapshot_path
        chart_paths = [Path(path) for path in info.get("chart_paths") or [] if Path(path).exists()]
        return {
            "execution_dir": log_dir,
            "report_path": report_path,
            "validation_report_path": validation_path if validation_path.exists() else None,
            "validation_json_path": validation_json_path if validation_json_path.exists() else None,
            "snapshot_path": snapshot_path if snapshot_path_value and snapshot_path.exists() else None,
            "chart_paths": chart_paths,
        }
    return {}


def build_agent_process_kwargs(command: list[str], env: dict, output_file) -> dict:
    child_env = dict(env)
    for proxy_key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        child_env.pop(proxy_key, None)
    return {
        "args": command,
        "cwd": PROJECT_ROOT,
        "env": child_env,
        "stdout": output_file,
        "stderr": subprocess.STDOUT,
    }


def style_inline_text(text: str) -> str:
    styled = html.escape(text or "")
    for phrase in sorted(POSITIVE_PHRASES, key=len, reverse=True):
        escaped = html.escape(phrase)
        styled = styled.replace(escaped, f'<span class="positive">{escaped}</span>')
    return styled.replace("**", "").replace("`", "")


def render_markdown_table(table_lines: list[str]) -> str:
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in table_lines]
    if len(rows) < 2:
        return f"<p>{style_inline_text(table_lines[0])}</p>"
    headers = rows[0]
    body_rows = rows[2:] if len(rows) >= 3 else rows[1:]
    parts = ['<div class="table-wrap"><table class="report-table"><thead><tr>']
    parts.extend(f"<th>{style_inline_text(header)}</th>" for header in headers)
    parts.append("</tr></thead><tbody>")
    for row in body_rows:
        parts.append("<tr>")
        for idx, cell in enumerate(row):
            tag = "th" if idx == 0 else "td"
            parts.append(f"<{tag}>{style_inline_text(cell)}</{tag}>")
        parts.append("</tr>")
    parts.append("</tbody></table></div>")
    return "".join(parts)


def markdown_to_html(markdown_text: str) -> str:
    blocks: list[str] = []
    table_buffer: list[str] = []
    in_list = False

    def close_list():
        nonlocal in_list
        if in_list:
            blocks.append("</ul>")
            in_list = False

    def flush_table():
        nonlocal table_buffer
        if table_buffer:
            blocks.append(render_markdown_table(table_buffer))
            table_buffer = []

    def render_image(stripped_line: str) -> str | None:
        match = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", stripped_line)
        if not match:
            return None
        alt = html.escape(match.group(1) or "图表")
        raw_src = match.group(2).strip().strip("<>")
        candidate_name = Path(raw_src.replace("\\", "/")).name
        if not candidate_name.lower().endswith((".png", ".jpg", ".jpeg")):
            return None
        src_path = PROJECT_ROOT / "charts" / candidate_name
        if not src_path.exists():
            return f'<p class="chart-missing">图表文件不存在：{html.escape(raw_src)}</p>'
        return f'<figure class="chart-figure"><img src="/charts/{quote(candidate_name)}" alt="{alt}"><figcaption>{alt}</figcaption></figure>'

    for raw_line in (markdown_text or "").splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            close_list()
            table_buffer.append(stripped)
            continue
        flush_table()
        if not stripped:
            close_list()
            continue
        image_html = render_image(stripped)
        if image_html:
            close_list()
            blocks.append(image_html)
            continue
        escaped = style_inline_text(stripped)
        if stripped.startswith("# "):
            close_list()
            blocks.append(f"<h1>{escaped[2:]}</h1>")
        elif stripped.startswith("## "):
            close_list()
            blocks.append(f"<h2>{escaped[3:]}</h2>")
        elif stripped.startswith("### "):
            close_list()
            blocks.append(f"<h3>{escaped[4:]}</h3>")
        elif stripped.startswith("- "):
            if not in_list:
                blocks.append("<ul>")
                in_list = True
            blocks.append(f"<li>{escaped[2:]}</li>")
        else:
            close_list()
            blocks.append(f"<p>{escaped}</p>")
    close_list()
    flush_table()
    return "\n".join(blocks) or '<div class="placeholder">报告内容为空。</div>'


def json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def load_json_file(path: Path | None) -> dict:
    if not path or not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def build_quality_summary(snapshot_path: Path | None, validation_json_path: Path | None) -> dict:
    snapshot = load_json_file(snapshot_path)
    validation = load_json_file(validation_json_path)
    return {
        "missing_fields": ((snapshot.get("quality") or {}).get("missing_fields") or []),
        "source_count": ((snapshot.get("quality") or {}).get("source_count") or 0),
        "warnings": ((snapshot.get("quality") or {}).get("warnings") or []),
        "validation_summary": validation.get("summary") or {},
    }


def _issue_captcha() -> tuple[str, str]:
    captcha_id = secrets.token_hex(8)
    captcha_code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(4))
    with captcha_lock:
        captcha_store[captcha_id] = {"code": captcha_code, "created_at": time.time()}
    return captcha_id, captcha_code


def _consume_captcha(captcha_id: str) -> str:
    with captcha_lock:
        payload = captcha_store.pop(captcha_id, None)
    return payload.get("code", "") if payload else ""


def _issue_session() -> str:
    token = hashlib.sha256(f"{secrets.token_hex(16)}-{time.time()}".encode("utf-8")).hexdigest()
    with session_lock:
        session_store[token] = {"created_at": time.time()}
    return token


def _is_valid_session(token: str) -> bool:
    with session_lock:
        return bool(token and token in session_store)


def render_login_page(error_message: str = "", username_value: str = "") -> bytes:
    captcha_id, captcha_code = _issue_captcha()
    error_display = "block" if error_message else "none"
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>登录 - 股票分析工作台</title>
  <style>
    :root {{
      --bg-1: #07111b; --bg-2: #101b28; --card: rgba(10,17,27,.76);
      --ink: #eef3f8; --muted: rgba(238,243,248,.68); --accent: #d6a36b;
      --accent-soft: #efd0a4; --danger: #ff8d78; --shadow: 0 30px 80px rgba(0,0,0,.4);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; font-family: "Segoe UI Variable", "PingFang SC", "Microsoft YaHei", sans-serif;
      color: var(--ink);
      background:
        radial-gradient(circle at 16% 18%, rgba(214,163,107,.12), transparent 20%),
        radial-gradient(circle at 84% 14%, rgba(85,125,170,.22), transparent 18%),
        linear-gradient(135deg, var(--bg-1), #0b1622 38%, var(--bg-2));
      overflow: hidden;
    }}
    body::before {{
      content: ""; position: fixed; inset: 0; pointer-events: none; opacity: .52;
      background: repeating-linear-gradient(90deg, transparent 0, transparent 84px, rgba(255,255,255,.02) 84px, rgba(255,255,255,.02) 85px);
    }}
    .shell {{ position: relative; z-index: 1; min-height: 100vh; display: grid; grid-template-columns: 1.2fr .8fr; }}
    .hero {{ display: flex; flex-direction: column; justify-content: center; padding: 52px 60px; animation: rise .9s ease forwards; }}
    .eyebrow {{
      display: inline-flex; align-items: center; gap: 10px; width: fit-content; padding: 7px 14px; border-radius: 999px;
      background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.1); font-size: 11px; letter-spacing: .18em;
      text-transform: uppercase; color: rgba(238,243,248,.72);
    }}
    .eyebrow::before {{
      content: ""; width: 8px; height: 8px; border-radius: 50%;
      background: linear-gradient(135deg, var(--accent), var(--accent-soft));
      box-shadow: 0 0 0 6px rgba(214,163,107,.1);
    }}
    h1 {{ max-width: 720px; margin: 18px 0 12px; font-size: clamp(58px, 8vw, 104px); line-height: .9; letter-spacing: -.07em; }}
    .hero-copy {{ max-width: 420px; color: var(--muted); font-size: 16px; line-height: 1.8; }}
    .hero-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); gap: 14px; margin-top: 30px; max-width: 620px; }}
    .metric {{ padding: 18px; border-radius: 22px; background: rgba(255,255,255,.05); border: 1px solid rgba(255,255,255,.08); }}
    .metric strong {{ display: block; margin-bottom: 8px; font-size: 11px; letter-spacing: .14em; text-transform: uppercase; color: rgba(238,243,248,.66); }}
    .metric span {{ color: rgba(238,243,248,.94); font-size: 18px; font-weight: 650; }}
    .panel-wrap {{ display: flex; align-items: center; justify-content: center; padding: 34px; animation: rise 1.05s ease forwards; }}
    .login-card {{ width: min(438px, 100%); padding: 30px; border-radius: 32px; background: var(--card); border: 1px solid rgba(255,255,255,.08); box-shadow: var(--shadow); backdrop-filter: blur(24px); }}
    .login-title {{ font-size: 30px; font-weight: 700; margin-bottom: 6px; letter-spacing: -.03em; }}
    .login-subtitle {{ color: var(--muted); font-size: 14px; line-height: 1.75; margin-bottom: 24px; }}
    .field {{ margin-bottom: 16px; }}
    .label {{ display: block; margin-bottom: 8px; font-size: 12px; color: rgba(238,243,248,.7); letter-spacing: .08em; text-transform: uppercase; }}
    input {{ width: 100%; border: 1px solid rgba(255,255,255,.1); background: rgba(255,255,255,.05); color: var(--ink); border-radius: 18px; padding: 15px; font-size: 15px; outline: none; }}
    input:focus {{ border-color: rgba(214,163,107,.38); box-shadow: 0 0 0 4px rgba(214,163,107,.12); }}
    .captcha-row {{ display: grid; grid-template-columns: 1fr 136px; gap: 12px; align-items: center; }}
    .captcha-box {{ height: 52px; border-radius: 18px; border: 1px dashed rgba(255,255,255,.16); display: flex; align-items: center; justify-content: center; letter-spacing: .34em; font-size: 22px; font-weight: 700; color: #f6ead9; user-select: none; }}
    .error {{ display: {error_display}; margin-bottom: 16px; padding: 12px 14px; border-radius: 16px; background: rgba(255,141,120,.1); border: 1px solid rgba(255,141,120,.18); color: var(--danger); font-size: 13px; }}
    .tips {{ margin: 16px 0 20px; padding: 14px; border-radius: 18px; background: rgba(255,255,255,.04); border: 1px solid rgba(255,255,255,.07); color: rgba(238,243,248,.68); font-size: 13px; line-height: 1.8; }}
    .tips strong {{ color: #f5debd; }}
    button {{ width: 100%; border: none; border-radius: 20px; padding: 15px 18px; font-size: 15px; font-weight: 700; cursor: pointer; color: #07111b; background: linear-gradient(135deg, #c79c67, #ddba84 48%, #f0d4ab); box-shadow: 0 18px 40px rgba(10,17,27,.34); }}
    @keyframes rise {{ from {{ opacity: 0; transform: translateY(24px); }} to {{ opacity: 1; transform: translateY(0); }} }}
    @media (max-width: 980px) {{ .shell {{ grid-template-columns: 1fr; }} .hero {{ padding: 34px 24px 8px; }} .panel-wrap {{ padding: 20px 16px 34px; }} .hero-grid {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
  <div class="shell">
    <section class="hero">
      <span class="eyebrow">Financial Research Terminal</span>
      <h1>股票分析工作台</h1>
      <div class="hero-copy">登录后进入本地研报式分析界面，后台会连接你的多 Agent 工作流与 A 股 MCP 数据链路。</div>
      <div class="hero-grid">
        <div class="metric"><strong>Data</strong><span>A 股市场</span></div>
        <div class="metric"><strong>Mode</strong><span>多 Agent</span></div>
        <div class="metric"><strong>Output</strong><span>网页报告</span></div>
      </div>
    </section>
    <section class="panel-wrap">
      <form class="login-card" method="post" action="/login">
        <div class="login-title">账户登录</div>
        <div class="login-subtitle">输入账户信息后进入工作台。</div>
        <div class="error">{html.escape(error_message)}</div>
        <div class="field"><label class="label" for="username">账号</label><input id="username" name="username" value="{html.escape(username_value)}" placeholder="请输入账号"></div>
        <div class="field"><label class="label" for="password">密码</label><input id="password" name="password" type="password" placeholder="请输入密码"></div>
        <div class="field">
          <label class="label" for="captcha_input">验证码</label>
          <div class="captcha-row"><input id="captcha_input" name="captcha_input" placeholder="请输入验证码"><div class="captcha-box">{captcha_code}</div></div>
        </div>
        <input type="hidden" name="captcha_id" value="{captcha_id}">
        <div class="tips"><strong>账号</strong> {html.escape(USERNAME)} &nbsp;&nbsp; <strong>密码</strong> {html.escape(PASSWORD)}</div>
        <button type="submit">进入分析工作台</button>
      </form>
    </section>
  </div>
</body>
</html>"""
    return page.encode("utf-8")


def render_index() -> bytes:
    page = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>股票分析工作台</title>
  <style>
    :root {
      --bg: #f5f1ea; --bg-deep: #e7ddd0; --paper: rgba(255,255,255,.84);
      --paper-strong: rgba(255,255,255,.94); --ink: #171412; --muted: rgba(23,20,18,.56);
      --accent: #946038; --accent-deep: #6d4325; --line: rgba(23,20,18,.08);
      --shadow: 0 24px 64px rgba(46,28,15,.08); --green: #1e7a48; --red: #b44536;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; min-height: 100vh; color: var(--ink);
      font-family: "Segoe UI Variable", "PingFang SC", "Microsoft YaHei", sans-serif;
      background:
        radial-gradient(circle at 14% 12%, rgba(204,168,130,.18), transparent 18%),
        radial-gradient(circle at 84% 14%, rgba(148,96,56,.09), transparent 18%),
        linear-gradient(135deg, var(--bg), #efe9e0 48%, var(--bg-deep));
    }
    body::before {
      content: ""; position: fixed; inset: 0; pointer-events: none; opacity: .35;
      background: repeating-linear-gradient(90deg, transparent 0, transparent 96px, rgba(255,255,255,.08) 96px, rgba(255,255,255,.08) 97px);
    }
    .entry-overlay {
      position: fixed; inset: 0; z-index: 10; display: none; align-items: center; justify-content: center; flex-direction: column; gap: 16px;
      background: linear-gradient(135deg, rgba(10,17,27,.92), rgba(17,30,44,.92)); color: #f6ead8; opacity: 0; transition: opacity .55s ease;
    }
    .entry-overlay.show { display: flex; opacity: 1; }
    .entry-mark { font-size: 12px; letter-spacing: .22em; text-transform: uppercase; color: rgba(246,234,216,.72); }
    .entry-title { font-size: clamp(36px, 6vw, 72px); letter-spacing: -.06em; font-weight: 700; }
    .entry-bar { width: 220px; height: 4px; border-radius: 999px; overflow: hidden; background: rgba(255,255,255,.12); }
    .entry-bar::after { content: ""; display: block; width: 100%; height: 100%; transform: translateX(-100%); background: linear-gradient(90deg, #c79c67, #f0d4ab); animation: load 1s ease forwards; }
    .shell { position: relative; z-index: 1; max-width: 1380px; margin: 0 auto; padding: 28px 24px 44px; }
    .topbar { display: flex; align-items: end; justify-content: space-between; gap: 18px; margin-bottom: 22px; padding: 0 4px; }
    .brand { display: flex; flex-direction: column; gap: 6px; }
    .brand-mark { display: inline-flex; align-items: center; gap: 10px; font-size: 11px; text-transform: uppercase; letter-spacing: .18em; color: rgba(23,20,18,.5); }
    .brand-mark::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: linear-gradient(135deg, var(--accent), #c59b72); box-shadow: 0 0 0 6px rgba(148,96,56,.08); }
    .brand-title { margin: 0; font-size: clamp(38px, 4vw, 62px); line-height: .92; letter-spacing: -.06em; font-weight: 700; }
    .brand-subtitle { margin: 0; color: var(--muted); font-size: 14px; line-height: 1.7; }
    .layout { display: grid; grid-template-columns: 304px minmax(0, 1fr); gap: 20px; align-items: start; }
    .card { background: var(--paper); border: 1px solid var(--line); border-radius: 30px; box-shadow: var(--shadow); backdrop-filter: blur(18px); }
    .control { position: sticky; top: 18px; padding: 24px; }
    .control-title { margin-bottom: 4px; font-size: 22px; font-weight: 700; letter-spacing: -.03em; }
    .control-copy { margin-bottom: 20px; color: var(--muted); font-size: 13px; line-height: 1.65; }
    .field { margin-bottom: 16px; }
    .label { display: block; margin-bottom: 8px; color: rgba(23,20,18,.68); font-size: 12px; letter-spacing: .08em; text-transform: uppercase; }
    input { width: 100%; border: 1px solid rgba(23,20,18,.08); background: var(--paper-strong); border-radius: 18px; padding: 15px; font-size: 15px; color: var(--ink); outline: none; transition: border-color .2s ease, box-shadow .2s ease; }
    input:focus { border-color: rgba(148,96,56,.28); box-shadow: 0 10px 24px rgba(148,96,56,.1); }
    .field-note { margin: 14px 0 18px; padding: 13px 14px; border-radius: 18px; background: rgba(255,255,255,.58); border: 1px solid rgba(23,20,18,.06); color: rgba(23,20,18,.5); font-size: 12px; line-height: 1.7; }
    button { width: 100%; border: none; border-radius: 20px; padding: 15px 18px; font-size: 15px; font-weight: 700; cursor: pointer; color: #fff8f1; background: linear-gradient(135deg, var(--accent-deep), var(--accent) 48%, #bf8a5b); box-shadow: 0 16px 30px rgba(109,67,37,.18); transition: transform .2s ease, box-shadow .2s ease, opacity .2s ease; }
    button:hover { transform: translateY(-2px); box-shadow: 0 20px 34px rgba(109,67,37,.22); }
    button[disabled] { opacity: .6; cursor: wait; transform: none; }
    .status-card { margin-top: 16px; padding: 15px 16px; border-radius: 18px; border: 1px solid rgba(23,20,18,.08); background: rgba(255,255,255,.62); display: flex; gap: 12px; align-items: flex-start; }
    .status-dot { width: 10px; height: 10px; border-radius: 50%; margin-top: 7px; background: #b9a793; box-shadow: 0 0 0 7px rgba(23,20,18,.04); flex: 0 0 auto; }
    .status-dot.running { background: var(--accent); box-shadow: 0 0 0 7px rgba(148,96,56,.12); }
    .status-dot.completed { background: var(--green); box-shadow: 0 0 0 7px rgba(30,122,72,.12); }
    .status-dot.failed { background: var(--red); box-shadow: 0 0 0 7px rgba(180,69,54,.12); }
    .status-text { color: rgba(23,20,18,.74); font-size: 13px; line-height: 1.7; min-height: 24px; }
    .meta { margin-top: 18px; padding-top: 16px; border-top: 1px dashed rgba(23,20,18,.12); color: rgba(23,20,18,.62); font-size: 12px; line-height: 1.8; }
    .meta strong { color: var(--ink); }
    .report { overflow: hidden; min-height: 760px; }
    .report-head { display: flex; justify-content: space-between; align-items: center; gap: 14px; padding: 18px 22px; border-bottom: 1px solid var(--line); background: linear-gradient(180deg, rgba(255,255,255,.78), rgba(255,255,255,.56)); }
    .report-title { font-size: 22px; font-weight: 700; letter-spacing: -.03em; }
    .report-tags, .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
    .tag, .link-btn { display: inline-flex; align-items: center; justify-content: center; gap: 8px; padding: 8px 12px; border-radius: 999px; background: linear-gradient(135deg, #f2d8b1, #e6bb85); border: 1px solid rgba(148,96,56,.16); color: #6d4325; font-size: 12px; font-weight: 650; text-decoration: none; }
    .tag::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: rgba(109,67,37,.45); }
    .tag.running::before { background: var(--accent); } .tag.completed::before { background: var(--green); } .tag.failed::before { background: var(--red); }
    .link-btn { min-width: 116px; font-size: 13px; }
    .link-btn.disabled { opacity: .45; pointer-events: none; }
    .report-body { padding: 28px 30px 42px; max-height: 78vh; overflow: auto; line-height: 1.85; background: linear-gradient(to bottom, rgba(255,255,255,.9), rgba(255,255,255,.78)), repeating-linear-gradient(to bottom, transparent 0, transparent 32px, rgba(148,96,56,.025) 32px, rgba(148,96,56,.025) 33px); }
    .report-body h1, .report-body h2, .report-body h3 { line-height: 1.16; margin-top: 1.45em; margin-bottom: .62em; letter-spacing: -.02em; }
    .report-body h1 { font-size: 34px; padding-bottom: .3em; border-bottom: 1px solid rgba(23,20,18,.08); }
    .report-body h2 { font-size: 25px; } .report-body h3 { font-size: 19px; }
    .report-body p { margin: 0 0 .95em; } .report-body ul { margin: 0 0 1em 1.2em; padding: 0; }
    .report-body .positive { color: var(--green); font-weight: 700; background: linear-gradient(transparent 58%, rgba(60,179,113,.18) 58%); }
    .chart-figure { margin: 18px 0 24px; padding: 12px; border-radius: 18px; background: rgba(255,255,255,.74); border: 1px solid rgba(23,20,18,.08); box-shadow: 0 12px 28px rgba(46,28,15,.05); }
    .chart-figure img { display: block; width: 100%; height: auto; border-radius: 12px; }
    .chart-figure figcaption, .chart-missing { margin-top: 8px; color: rgba(23,20,18,.56); font-size: 12px; }
    .table-wrap { overflow-x: auto; margin: .9em 0 1.2em; border-radius: 20px; border: 1px solid rgba(23,20,18,.08); background: rgba(255,255,255,.8); box-shadow: 0 10px 24px rgba(46,28,15,.05); }
    .report-table { width: 100%; border-collapse: collapse; min-width: 540px; }
    .report-table thead { background: linear-gradient(180deg, rgba(148,96,56,.11), rgba(148,96,56,.04)); }
    .report-table th, .report-table td { padding: 13px 15px; border-bottom: 1px solid rgba(23,20,18,.08); text-align: left; vertical-align: top; font-size: 14px; }
    .report-table th:first-child, .report-table td:first-child { width: 36%; font-weight: 700; }
    .placeholder { max-width: 460px; padding: 44px 4px; color: rgba(23,20,18,.46); font-size: 15px; line-height: 1.8; }
    @keyframes load { to { transform: translateX(0); } }
    @media (max-width: 1024px) { .layout { grid-template-columns: 1fr; } .control { position: static; } .report-head { flex-direction: column; align-items: flex-start; } .report-body { max-height: none; } }
    @media (max-width: 640px) { .shell { padding: 18px 12px 28px; } .report-body { padding: 22px 18px 34px; } .actions, .link-btn { width: 100%; } }
  </style>
</head>
<body>
  <div id="entryOverlay" class="entry-overlay"><div class="entry-mark">正在进入工作台</div><div class="entry-title">股票分析工作台</div><div class="entry-bar"></div></div>
  <div class="shell">
    <section class="topbar">
      <div class="brand">
        <span class="brand-mark">A-Share Research Terminal</span>
        <h1 class="brand-title">股票分析工作台</h1>
        <p class="brand-subtitle">输入公司名称和股票代码，后台会启动本地多 Agent 分析流程并生成研报式结果。</p>
      </div>
      <a class="link-btn" href="/logout">退出登录</a>
    </section>
    <section class="layout">
      <aside class="card control">
        <div class="control-title">参数输入</div>
        <div class="control-copy">建议先用稳定案例演示，例如贵州茅台 600519 或平安银行 000001。</div>
        <div class="field"><label class="label" for="companyName">公司名称</label><input id="companyName" placeholder="例如：贵州茅台" value="贵州茅台"></div>
        <div class="field"><label class="label" for="stockCode">股票代码</label><input id="stockCode" placeholder="例如：600519 或 sh.600519" value="600519"></div>
        <div class="field-note">支持：600519、sh.600519、sz.000001。完整流程可能需要数分钟。</div>
        <button id="runBtn" type="button">生成分析报告</button>
        <div class="status-card"><span id="statusIndicator" class="status-dot"></span><div id="statusText" class="status-text">等待开始。</div></div>
        <div id="metaText" class="meta">地址：<strong>http://127.0.0.1:8765</strong><br>导出：<strong>Markdown / Word / 打印页</strong><br>模式：<strong>本地演示</strong></div>
      </aside>
      <main class="card report">
        <div class="report-head">
          <div><div class="report-title">综合分析报告</div><div class="report-tags"><span id="summaryChip" class="tag">等待任务启动</span><span class="tag">本地生成</span></div></div>
          <div class="actions"><a id="mdLink" class="link-btn disabled" href="#">下载 Markdown</a><a id="docxLink" class="link-btn disabled" href="#">下载 Word</a><a id="printLink" class="link-btn disabled" href="#">打印页面</a><button id="trackBtn" class="link-btn disabled" type="button">复盘当前报告</button></div>
        </div>
        <div id="qualityPanel" class="meta" style="margin:18px 22px 0;">数据质量和复盘状态将在报告完成后显示。</div>
        <div id="reportBody" class="report-body"><div class="placeholder">报告生成后将在此显示。点击左侧按钮后，页面会自动轮询任务状态。</div></div>
      </main>
    </section>
  </div>
  <script>
    const runBtn = document.getElementById('runBtn');
    const statusText = document.getElementById('statusText');
    const statusIndicator = document.getElementById('statusIndicator');
    const summaryChip = document.getElementById('summaryChip');
    const reportBody = document.getElementById('reportBody');
    const mdLink = document.getElementById('mdLink');
    const docxLink = document.getElementById('docxLink');
    const printLink = document.getElementById('printLink');
    const trackBtn = document.getElementById('trackBtn');
    const qualityPanel = document.getElementById('qualityPanel');
    const metaText = document.getElementById('metaText');
    const entryOverlay = document.getElementById('entryOverlay');

    if (new URLSearchParams(window.location.search).get('entry') === '1') {
      entryOverlay.classList.add('show');
      setTimeout(() => entryOverlay.style.opacity = '0', 900);
      setTimeout(() => { entryOverlay.style.display = 'none'; history.replaceState({}, '', '/app'); }, 1450);
    }
    function setVisualStatus(kind, text) {
      statusIndicator.className = 'status-dot ' + (kind || '');
      summaryChip.className = 'tag ' + (kind || '');
      if (text) { statusText.textContent = text; summaryChip.textContent = text; }
    }
    function setDownloadLinks(jobId, enabled) {
      mdLink.href = enabled ? '/download/' + jobId + '/md' : '#';
      docxLink.href = enabled ? '/download/' + jobId + '/docx' : '#';
      printLink.href = enabled ? '/print/' + jobId : '#';
      [mdLink, docxLink, printLink].forEach((node) => node.classList.toggle('disabled', !enabled));
      trackBtn.classList.toggle('disabled', !enabled);
      trackBtn.disabled = !enabled;
    }
    function renderQuality(data) {
      const q = data.quality_summary || {};
      const v = q.validation_summary || {};
      qualityPanel.innerHTML = '数据质量：缺失字段 <strong>' + ((q.missing_fields || []).length || 0) + '</strong>；来源数 <strong>' + (q.source_count || 0) + '</strong>；校验冲突 <strong>' + (v.conflicts || 0) + '</strong>；缺源 <strong>' + (v.missing_sources || 0) + '</strong>；缺图 <strong>' + (v.missing_charts || 0) + '</strong><br>图表：<strong>' + ((data.chart_paths || []).length || 0) + '</strong> 张；复盘状态：<strong>' + (data.latest_tracking_update || '尚未复盘') + '</strong>';
    }
    async function pollJob(jobId) {
      const res = await fetch('/api/jobs/' + jobId);
      const data = await res.json();
      setVisualStatus(data.status === 'completed' ? 'completed' : data.status === 'failed' ? 'failed' : 'running', data.message || data.status);
      if (data.status === 'completed') {
        reportBody.innerHTML = data.report_html;
        const label = data.summary_mode_label || '分析完成';
        summaryChip.textContent = label;
        metaText.innerHTML = '汇总状态：<strong>' + label + '</strong><br>任务编号：<strong>' + jobId + '</strong><br>报告文件：<strong>' + (data.report_path || '未生成') + '</strong><br>校验文件：<strong>' + (data.validation_report_path || '未生成') + '</strong><br>日志目录：<strong>' + (data.execution_dir || '未生成') + '</strong>';
        renderQuality(data);
        setDownloadLinks(jobId, true);
        runBtn.disabled = false; runBtn.textContent = '重新生成报告';
        return;
      }
      if (data.status === 'failed') {
        reportBody.innerHTML = '<div class="placeholder">任务失败：' + (data.error || '未知错误') + '</div>';
        metaText.innerHTML = '任务编号：<strong>' + jobId + '</strong><br>日志目录：<strong>' + (data.execution_dir || '未生成') + '</strong>';
        setDownloadLinks(jobId, false);
        runBtn.disabled = false; runBtn.textContent = '重新生成报告';
        return;
      }
      setTimeout(() => pollJob(jobId), 2000);
    }
    trackBtn.addEventListener('click', async () => {
      if (!trackBtn.dataset.jobId) return;
      trackBtn.disabled = true; trackBtn.textContent = '复盘中...';
      const res = await fetch('/api/track', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({job_id: trackBtn.dataset.jobId}) });
      const data = await res.json();
      if (res.ok) { qualityPanel.innerHTML = qualityPanel.innerHTML + '<br>最新复盘：<strong>' + (data.outputs || []).join('；') + '</strong>'; }
      else { qualityPanel.innerHTML = qualityPanel.innerHTML + '<br>复盘失败：<strong>' + (data.error || '未知错误') + '</strong>'; }
      trackBtn.disabled = false; trackBtn.textContent = '复盘当前报告';
    });
    runBtn.addEventListener('click', async () => {
      const companyName = document.getElementById('companyName').value.trim();
      const stockCode = document.getElementById('stockCode').value.trim();
      if (!companyName || !stockCode) { setVisualStatus('failed', '请先填写公司名称和股票代码。'); return; }
      runBtn.disabled = true; runBtn.textContent = '分析进行中...';
      setVisualStatus('running', '正在启动任务...');
      reportBody.innerHTML = '<div class="placeholder">任务已启动。完整 Agent 流程会比较慢，请保持页面打开。</div>';
      setDownloadLinks('pending', false);
      const res = await fetch('/api/analyze', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({company_name: companyName, stock_code: stockCode}) });
      const data = await res.json();
      if (!res.ok) { setVisualStatus('failed', data.error || '任务启动失败。'); runBtn.disabled = false; runBtn.textContent = '生成分析报告'; return; }
      setVisualStatus('running', data.message || '任务已启动。');
      trackBtn.dataset.jobId = data.job_id;
      pollJob(data.job_id);
    });
  </script>
</body>
</html>"""
    return page.encode("utf-8")


def start_job(company_name: str, stock_code: str) -> str:
    normalized_code = normalize_stock_code(stock_code)
    query = build_user_query(company_name, normalized_code)
    job_id = uuid.uuid4().hex[:10]

    with jobs_lock:
        jobs[job_id] = {
            "job_id": job_id,
            "company_name": company_name,
            "stock_code": normalized_code,
            "created_at": datetime.now().isoformat(),
            "status": "queued",
            "message": "任务已排队，准备启动 agent。",
        }

    def task():
        with jobs_lock:
            jobs[job_id]["status"] = "running"
            jobs[job_id]["message"] = "后台正在调用原始命令行入口 src.main，完整流程可能需要数分钟。"

        started_at = time.time()
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        command = [sys.executable, "-u", "-m", "src.main", "--command", query]
        job_logs_dir = PROJECT_ROOT / "logs" / "web_jobs"
        job_logs_dir.mkdir(parents=True, exist_ok=True)
        process_log_path = job_logs_dir / f"{job_id}.log"
        with process_log_path.open("w", encoding="utf-8", errors="replace") as process_log:
            process = subprocess.Popen(**build_agent_process_kwargs(command, env, process_log))
            returncode = process.wait()
        output_text = process_log_path.read_text(encoding="utf-8", errors="replace") if process_log_path.exists() else ""

        with jobs_lock:
            if returncode == 0:
                artifacts = find_latest_final_report_artifacts(started_at)
                reports_dir = PROJECT_ROOT / "reports"
                report_candidates = sorted(
                    [
                        path
                        for path in reports_dir.glob("*.md")
                        if path.stat().st_mtime >= started_at - 2
                        and not path.stem.endswith("_validation")
                    ],
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
                validation_candidates = sorted(
                    [
                        path
                        for path in reports_dir.glob("*_validation.md")
                        if path.stat().st_mtime >= started_at - 2
                    ],
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
                report_path = artifacts.get("report_path") or (report_candidates[0] if report_candidates else None)
                validation_path = artifacts.get("validation_report_path") or (validation_candidates[0] if validation_candidates else None)
                validation_json_path = artifacts.get("validation_json_path") or (validation_path.with_suffix(".json") if validation_path else None)
                snapshot_candidates = sorted(
                    [
                        path
                        for path in (PROJECT_ROOT / "snapshots").glob("*.json")
                        if path.stat().st_mtime >= started_at - 2
                    ],
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
                snapshot_path = artifacts.get("snapshot_path") or (snapshot_candidates[0] if snapshot_candidates else None)
                report_markdown = report_path.read_text(encoding="utf-8") if report_path else ""
                tracking_report_id = report_path.stem if report_path else ""
                chart_candidates = list(artifacts.get("chart_paths") or [])
                if report_path:
                    charts_dir = PROJECT_ROOT / "charts"
                    if not chart_candidates:
                        chart_candidates = sorted(
                            [
                                path
                                for path in charts_dir.glob(f"{report_path.stem}_*.png")
                                if path.stat().st_mtime >= started_at - 2
                            ],
                            key=lambda path: path.stat().st_mtime,
                            reverse=True,
                        )
                label = "分析完成"
                latest_log_dir = ""
                log_candidates = sorted(
                    [
                        path
                        for path in (PROJECT_ROOT / "logs").iterdir()
                        if path.is_dir() and path.stat().st_mtime >= started_at - 2
                    ],
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
                if artifacts.get("execution_dir"):
                    latest_log_dir = str(artifacts["execution_dir"])
                elif log_candidates:
                    latest_log_dir = str(log_candidates[0])
                jobs[job_id].update(
                    {
                        "status": "completed",
                        "message": label,
                        "report_markdown": report_markdown,
                        "report_html": markdown_to_html(report_markdown),
                        "report_path": str(report_path) if report_path else "",
                        "validation_report_path": str(validation_path) if validation_path else "",
                        "validation_json_path": str(validation_json_path) if validation_json_path and validation_json_path.exists() else "",
                        "snapshot_path": str(snapshot_path) if snapshot_path else "",
                        "tracking_report_id": tracking_report_id,
                        "chart_paths": [str(path) for path in chart_candidates],
                        "quality_summary": build_quality_summary(snapshot_path, validation_json_path),
                        "latest_tracking_update": "",
                        "execution_dir": latest_log_dir,
                        "process_log_path": str(process_log_path),
                        "summary_mode": "cli",
                        "summary_mode_label": label,
                    }
                )
            else:
                jobs[job_id].update(
                    {
                        "status": "failed",
                        "message": "分析流程执行失败。",
                        "error": (output_text or "未知错误")[-4000:],
                        "execution_dir": "",
                        "process_log_path": str(process_log_path),
                    }
                )

    executor.submit(task)
    return job_id


def build_docx(job: dict) -> Path:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = f"{job['company_name']}_{job['stock_code'].replace('.', '_')}".replace(os.sep, "_")
    output_path = EXPORT_DIR / f"{job['job_id']}_{safe_name}.docx"
    if not output_path.exists():
        export_docx(job.get("report_markdown", ""), output_path)
    return output_path


def printable_html(job: dict) -> bytes:
    body = markdown_to_html(job.get("report_markdown", ""))
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>打印报告</title>
<style>body{{font-family:"Microsoft YaHei",sans-serif;line-height:1.8;padding:32px;color:#171412}}h1,h2,h3{{line-height:1.2}}.positive{{font-weight:700}}@media print{{body{{padding:0}}}}</style></head>
<body>{body}<script>window.onload=()=>window.print();</script></body></html>"""
    return page.encode("utf-8")


class FinancialWebHandler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, content_type: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, cookie_header: str = ""):
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        if cookie_header:
            self.send_header("Set-Cookie", cookie_header)
        self.end_headers()

    def _session_token(self) -> str:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return ""
        cookie = SimpleCookie()
        cookie.load(raw_cookie)
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _authenticated(self) -> bool:
        return _is_valid_session(self._session_token())

    def _get_job(self, job_id: str) -> dict | None:
        with jobs_lock:
            job = jobs.get(job_id)
            return dict(job) if job else None

    def _send_chart_file(self, filename: str):
        safe_name = Path(unquote(filename)).name
        chart_path = (PROJECT_ROOT / "charts" / safe_name).resolve()
        charts_dir = (PROJECT_ROOT / "charts").resolve()
        if charts_dir not in chart_path.parents or not chart_path.exists():
            self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
            return
        suffix = chart_path.suffix.lower()
        content_type = "image/png" if suffix == ".png" else "image/jpeg" if suffix in {".jpg", ".jpeg"} else "application/octet-stream"
        data = chart_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            if self._authenticated():
                self._redirect("/app")
            else:
                self._send(HTTPStatus.OK, render_login_page(), "text/html; charset=utf-8")
            return
        if parsed.path == "/logout":
            self._redirect("/", f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            return
        if parsed.path == "/app":
            if not self._authenticated():
                self._redirect("/")
                return
            self._send(HTTPStatus.OK, render_index(), "text/html; charset=utf-8")
            return
        if not self._authenticated():
            if parsed.path.startswith("/api/"):
                self._send(HTTPStatus.UNAUTHORIZED, json_bytes({"error": "请先登录"}), "application/json; charset=utf-8")
            else:
                self._redirect("/")
            return
        if parsed.path.startswith("/api/jobs/"):
            job_id = parsed.path.rsplit("/", 1)[-1]
            job = self._get_job(job_id)
            if not job:
                self._send(HTTPStatus.NOT_FOUND, json_bytes({"error": "任务不存在"}), "application/json; charset=utf-8")
                return
            payload = {key: value for key, value in job.items() if key != "report_markdown"}
            self._send(HTTPStatus.OK, json_bytes(payload), "application/json; charset=utf-8")
            return
        if parsed.path.startswith("/charts/"):
            self._send_chart_file(parsed.path.rsplit("/", 1)[-1])
            return
        if parsed.path.startswith("/download/"):
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) != 3:
                self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
                return
            _, job_id, export_format = parts
            job = self._get_job(job_id)
            if not job or job.get("status") != "completed":
                self._send(HTTPStatus.BAD_REQUEST, b"Report is not ready", "text/plain; charset=utf-8")
                return
            if export_format == "md":
                data = job.get("report_markdown", "").encode("utf-8")
                filename = quote(f"{job['company_name']}_{job['stock_code']}.md")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{filename}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if export_format == "docx":
                output_path = build_docx(job)
                data = output_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(output_path.name)}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send(HTTPStatus.BAD_REQUEST, b"Unsupported format", "text/plain; charset=utf-8")
            return
        if parsed.path.startswith("/print/"):
            job_id = parsed.path.rsplit("/", 1)[-1]
            job = self._get_job(job_id)
            if not job or job.get("status") != "completed":
                self._send(HTTPStatus.BAD_REQUEST, b"Report is not ready", "text/plain; charset=utf-8")
                return
            self._send(HTTPStatus.OK, printable_html(job), "text/html; charset=utf-8")
            return
        self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")

    def do_POST(self):
        parsed = urlparse(self.path)
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length else b""
        if parsed.path == "/login":
            payload = {key: values[0] for key, values in parse_qs(raw_body.decode("utf-8")).items()}
            username = (payload.get("username") or "").strip()
            password = (payload.get("password") or "").strip()
            captcha_input = (payload.get("captcha_input") or "").strip().upper()
            expected = _consume_captcha((payload.get("captcha_id") or "").strip()).upper()
            if username != USERNAME or password != PASSWORD:
                self._send(HTTPStatus.OK, render_login_page("账号或密码错误。", username), "text/html; charset=utf-8")
                return
            if not expected or captcha_input != expected:
                self._send(HTTPStatus.OK, render_login_page("验证码错误，请重新输入。", username), "text/html; charset=utf-8")
                return
            token = _issue_session()
            self._redirect("/app?entry=1", f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax")
            return
        if not self._authenticated():
            self._send(HTTPStatus.UNAUTHORIZED, json_bytes({"error": "请先登录"}), "application/json; charset=utf-8")
            return
        if parsed.path != "/api/analyze":
            if parsed.path == "/api/track":
                try:
                    payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                except Exception:
                    self._send(HTTPStatus.BAD_REQUEST, json_bytes({"error": "请求体不是有效的 JSON"}), "application/json; charset=utf-8")
                    return
                job = self._get_job((payload.get("job_id") or "").strip())
                if not job:
                    self._send(HTTPStatus.NOT_FOUND, json_bytes({"error": "任务不存在"}), "application/json; charset=utf-8")
                    return
                report_id = job.get("tracking_report_id")
                if not report_id:
                    self._send(HTTPStatus.BAD_REQUEST, json_bytes({"error": "当前任务没有可复盘的报告ID"}), "application/json; charset=utf-8")
                    return
                outputs = track_reports(datetime.now().strftime("%Y-%m-%d"), report_id=report_id)
                with jobs_lock:
                    if payload.get("job_id") in jobs:
                        jobs[payload["job_id"]]["latest_tracking_update"] = str(outputs[-1]) if outputs else ""
                self._send(
                    HTTPStatus.OK,
                    json_bytes({"outputs": [str(item) for item in outputs]}),
                    "application/json; charset=utf-8",
                )
                return
            self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
            return
        try:
            if "application/json" in (self.headers.get("Content-Type") or ""):
                payload = json.loads(raw_body.decode("utf-8"))
            else:
                payload = {key: values[0] for key, values in parse_qs(raw_body.decode("utf-8")).items()}
        except Exception:
            self._send(HTTPStatus.BAD_REQUEST, json_bytes({"error": "请求体不是有效的 JSON"}), "application/json; charset=utf-8")
            return
        company_name = (payload.get("company_name") or "").strip()
        stock_code = (payload.get("stock_code") or "").strip()
        if not company_name or not stock_code:
            self._send(HTTPStatus.BAD_REQUEST, json_bytes({"error": "公司名称和股票代码都不能为空"}), "application/json; charset=utf-8")
            return
        job_id = start_job(company_name, stock_code)
        self._send(HTTPStatus.OK, json_bytes({"job_id": job_id, "message": "任务已启动，后台开始执行 agent。"}), "application/json; charset=utf-8")


def main():
    server = ThreadingHTTPServer((HOST, PORT), FinancialWebHandler)
    print(f"股票分析前端已启动: http://{HOST}:{PORT}")
    print(f"登录账号: {USERNAME}  密码: {PASSWORD}")
    print("按 Ctrl+C 可停止服务。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
