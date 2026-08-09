import asyncio
from collections.abc import Callable, Sequence
from typing import Any, Awaitable, TypeVar


T = TypeVar("T")


def build_snapshot_analysis_if_ready(
    snapshot: dict[str, Any] | None,
    required_sections: Sequence[str],
    builder: Callable[[dict[str, Any]], str],
) -> str | None:
    """Build a specialist result when the audited snapshot is complete enough."""
    if not snapshot:
        return None

    quality = snapshot.get("quality") or {}
    if quality.get("missing_fields"):
        return None
    if any(not snapshot.get(section) for section in required_sections):
        return None

    result = builder(snapshot)
    return result if result and result.strip() else None


async def run_agent_with_timeout(
    operation: Awaitable[T],
    timeout_seconds: float,
    agent_name: str,
) -> T:
    try:
        return await asyncio.wait_for(operation, timeout=timeout_seconds)
    except asyncio.TimeoutError as exc:
        raise TimeoutError(f"{agent_name} timed out after {timeout_seconds:g} seconds") from exc
