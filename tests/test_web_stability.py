import asyncio
import os
import subprocess
import unittest
from pathlib import Path


class WebStabilityTests(unittest.TestCase):
    def test_mcp_tools_are_loaded_once_for_concurrent_callers(self):
        from src.tools import mcp_client

        class FakeMCPClient:
            instances = 0

            def __init__(self, _configs):
                type(self).instances += 1

            async def get_tools(self):
                await asyncio.sleep(0.01)
                return ["tool-a"]

        original_client = mcp_client.MultiServerMCPClient
        original_tools = mcp_client._mcp_tools
        original_instance = mcp_client._mcp_client_instance
        original_lock = getattr(mcp_client, "_mcp_load_lock", None)
        try:
            mcp_client.MultiServerMCPClient = FakeMCPClient
            mcp_client._mcp_tools = None
            mcp_client._mcp_client_instance = None
            mcp_client._mcp_load_lock = None

            async def run_calls():
                return await asyncio.gather(
                    mcp_client.get_mcp_tools(),
                    mcp_client.get_mcp_tools(),
                    mcp_client.get_mcp_tools(),
                )

            results = asyncio.run(run_calls())

            self.assertEqual(results, [["tool-a"], ["tool-a"], ["tool-a"]])
            self.assertEqual(FakeMCPClient.instances, 1)
        finally:
            mcp_client.MultiServerMCPClient = original_client
            mcp_client._mcp_tools = original_tools
            mcp_client._mcp_client_instance = original_instance
            mcp_client._mcp_load_lock = original_lock

    def test_llm_retry_returns_success_after_transient_failures(self):
        from src.agents.summary_agent import ainvoke_with_retries

        class FakeLLM:
            def __init__(self):
                self.calls = 0

            async def ainvoke(self, _messages):
                self.calls += 1
                if self.calls < 3:
                    raise ConnectionError("temporary connection issue")
                return "ok"

        fake_llm = FakeLLM()
        result = asyncio.run(
            ainvoke_with_retries(
                fake_llm,
                [{"role": "user", "content": "ping"}],
                max_attempts=3,
                delay_seconds=0,
            )
        )

        self.assertEqual(result, "ok")
        self.assertEqual(fake_llm.calls, 3)

    def test_react_agent_timeout_raises_contextual_error(self):
        from src.utils.agent_runtime import run_agent_with_timeout

        async def slow_operation():
            await asyncio.sleep(0.05)
            return "done"

        with self.assertRaisesRegex(TimeoutError, "value_agent timed out after 0.01 seconds"):
            asyncio.run(
                run_agent_with_timeout(
                    slow_operation(),
                    timeout_seconds=0.01,
                    agent_name="value_agent",
                )
            )

    def test_snapshot_analysis_fast_path_requires_complete_sections(self):
        from src.utils.agent_runtime import build_snapshot_analysis_if_ready

        snapshot = {
            "financials": {"revenue": 123},
            "finance_model": {"eps_ttm": 1.2},
            "quality": {"missing_fields": []},
        }

        result = build_snapshot_analysis_if_ready(
            snapshot,
            required_sections=("financials", "finance_model"),
            builder=lambda data: f"revenue={data['financials']['revenue']}",
        )

        self.assertEqual(result, "revenue=123")
        self.assertIsNone(
            build_snapshot_analysis_if_ready(
                {**snapshot, "quality": {"missing_fields": ["financials.revenue"]}},
                required_sections=("financials", "finance_model"),
                builder=lambda _data: "should not run",
            )
        )

    def test_financial_snapshot_policy_corrects_revenue_null_claim(self):
        from src.agents.summary_agent import enforce_financial_snapshot_policy

        report = (
            "## 附录：数据来源与限制\n"
            "- 财务数据中的“营业收入”字段在多个季度（2025Q3、2026Q1）为null，导致TTM营收无法精确计算。\n"
        )
        snapshot = {
            "financials": {
                "period": "2026Q1",
                "revenue": 1378470645.57,
                "revenue_source": "Eastmoney financial statement API",
            }
        }

        result = enforce_financial_snapshot_policy(report, snapshot)

        self.assertIn("补齐2026Q1营业收入", result)
        self.assertIn("1378470645.57", result)
        self.assertNotIn("2026Q1）为null", result)

    def test_web_job_prefers_final_report_info_from_latest_execution_log(self):
        import src.webapp as webapp

        original_root = webapp.PROJECT_ROOT
        root = Path.cwd() / "tests" / "fixtures" / "web_artifacts"
        webapp.PROJECT_ROOT = root
        try:
            artifacts = webapp.find_latest_final_report_artifacts(0)
        finally:
            webapp.PROJECT_ROOT = original_root

        self.assertEqual(artifacts["report_path"], root / "reports" / "report_ok.md")
        self.assertEqual(
            artifacts["validation_report_path"],
            root / "reports" / "report_ok_validation.md",
        )

    def test_web_agent_subprocess_does_not_pipe_stdout(self):
        import src.webapp as webapp

        with open(os.devnull, "w", encoding="utf-8") as output:
            kwargs = webapp.build_agent_process_kwargs(
                ["py", "-3", "-m", "src.main"],
                {"PYTHONUNBUFFERED": "1"},
                output,
            )

        self.assertIsNot(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)

    def test_web_agent_subprocess_removes_invalid_proxy_environment(self):
        import src.webapp as webapp

        env = {
            "HTTP_PROXY": "http://127.0.0.1:9",
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "ALL_PROXY": "http://127.0.0.1:9",
            "NO_PROXY": "localhost,127.0.0.1,::1",
            "PYTHONUNBUFFERED": "1",
        }

        with open(os.devnull, "w", encoding="utf-8") as output:
            kwargs = webapp.build_agent_process_kwargs(
                ["py", "-3", "-m", "src.main"],
                env,
                output,
            )

        child_env = kwargs["env"]
        self.assertNotIn("HTTP_PROXY", child_env)
        self.assertNotIn("HTTPS_PROXY", child_env)
        self.assertNotIn("ALL_PROXY", child_env)
        self.assertEqual(child_env["NO_PROXY"], "localhost,127.0.0.1,::1")


if __name__ == "__main__":
    unittest.main()
