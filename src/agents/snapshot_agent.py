"""LangGraph node that builds a data snapshot before analysis agents run."""
from __future__ import annotations

import time
from typing import Any

from src.utils.execution_logger import get_execution_logger
from src.utils.logging_config import ERROR_ICON, SUCCESS_ICON, WAIT_ICON, setup_logger
from src.utils.snapshot_builder import build_snapshot
from src.utils.state_definition import AgentState


logger = setup_logger(__name__)


async def snapshot_agent(state: AgentState) -> dict[str, Any]:
    current_data = dict(state.get("data", {}))
    messages = state.get("messages", [])
    execution_logger = get_execution_logger()
    agent_name = "snapshot_agent"
    start = time.time()

    logger.info("%s SnapshotAgent: building auditable data snapshot.", WAIT_ICON)
    execution_logger.log_agent_start(agent_name, {"input_data_keys": list(current_data.keys())})
    try:
        snapshot, snapshot_path = build_snapshot(current_data)
        current_data["data_snapshot"] = snapshot
        current_data["snapshot_path"] = str(snapshot_path)
        current_data["snapshot_quality"] = snapshot.get("quality", {})
        execution_logger.log_agent_complete(
            agent_name,
            {
                "snapshot_path": str(snapshot_path),
                "quality": snapshot.get("quality", {}),
            },
            time.time() - start,
            True,
        )
        logger.info("%s SnapshotAgent: snapshot saved to %s", SUCCESS_ICON, snapshot_path)
    except Exception as exc:
        current_data["snapshot_error"] = str(exc)
        execution_logger.log_agent_complete(agent_name, current_data, time.time() - start, False, str(exc))
        logger.error("%s SnapshotAgent failed: %s", ERROR_ICON, exc, exc_info=True)
    return {"data": current_data, "messages": messages}
