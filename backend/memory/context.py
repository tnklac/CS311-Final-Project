from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately, trim_messages


PLANNER_TOKEN_BUDGET = 4096


def build_planner_context(
    prompt: str, messages: list[BaseMessage], request_start_index: int
) -> list[BaseMessage]:
    """Keep the active request intact and fit recent history in the remaining budget."""
    system = SystemMessage(content=prompt)
    active_request = messages[request_start_index:]
    remaining_tokens = PLANNER_TOKEN_BUDGET - count_tokens_approximately(
        [system, *active_request]
    )
    if request_start_index == 0 or remaining_tokens <= 0:
        return [system, *active_request]

    recent_history = trim_messages(
        messages[:request_start_index],
        max_tokens=remaining_tokens,
        token_counter=count_tokens_approximately,
        strategy="last",
        start_on="human",
    )
    return [system, *recent_history, *active_request]
