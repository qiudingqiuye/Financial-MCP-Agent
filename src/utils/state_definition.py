from typing import TypedDict, Sequence, Dict, Any, Annotated
from langchain_core.messages import BaseMessage
import operator


def merge_dicts(d1: Dict[str, Any], d2: Dict[str, Any]) -> Dict[str, Any]:
    """Merge two dictionaries, d2 values overwrite d1."""
    return {**d1, **d2}


class AgentState(TypedDict):
    messages: Annotated[Sequence[BaseMessage], operator.add]
    data: Annotated[Dict[str, Any], merge_dicts]
    metadata: Annotated[Dict[str, Any], merge_dicts]
    # Potentially add a field for the initial user query if it needs to be passed around
    # user_query: str
#messages 是"聊天记录"（谁说了什么），data 是"业务结果"（分析得出的数据），metadata 是"系统日志"（执行过程信息）。分开存储让每个字段职责清晰，避免混乱。
#在langraph原有的MessageState里只能记录聊天记录，metedata和data无法存储
