"""Run one LangGraph turn for an HCP adapter run.

``hcp_langgraph_runner.py CONFIG PROMPT``: CONFIG is the JSON the adapter's installer
wrote (``model_url``, ``model``, ``api_key``, ``bound``). The graph is the ReAct loop: an
``agent`` node calling a ``ChatOpenAI`` model at ``model_url``, and a ``ToolNode`` with a
``shell`` and a ``write_file`` tool on the host, wrapped, when bound, by the HCP wrapper
next to this file. Prints the final text.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from langchain_core.tools import tool  # type: ignore[import-not-found,unused-ignore]
from langchain_openai import ChatOpenAI  # type: ignore[import-not-found,unused-ignore]
from langgraph.graph import (  # type: ignore[import-not-found,unused-ignore]
    END,
    START,
    MessagesState,
    StateGraph,
)
from langgraph.prebuilt import (  # type: ignore[import-not-found,unused-ignore]
    ToolNode,
    tools_condition,
)

SHELL_TIMEOUT_S = 120


@tool  # type: ignore[untyped-decorator,unused-ignore]
def shell(command: str) -> str:
    """Run a shell command in the working directory; returns its output and exit code."""
    done = subprocess.run(
        command, shell=True, capture_output=True, text=True, timeout=SHELL_TIMEOUT_S, check=False
    )
    return f"{done.stdout}{done.stderr}\n(exit code {done.returncode})"


@tool  # type: ignore[untyped-decorator,unused-ignore]
def write_file(path: str, content: str) -> str:
    """Write ``content`` to the file at ``path`` (relative to the working directory)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"wrote {len(content)} characters to {path}"


def main(argv: list[str]) -> int:
    config = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    tools = [shell, write_file]
    wrapper = None
    if config.get("bound"):
        sys.path.insert(0, str(Path(__file__).parent))
        from hcp_langgraph_hook import (  # type: ignore[import-not-found,unused-ignore]
            hcp_wrap_tool_call,
        )

        wrapper = hcp_wrap_tool_call
    model = ChatOpenAI(
        base_url=config["model_url"], api_key=config["api_key"], model=config["model"]
    ).bind_tools(tools)

    def agent(state: Any) -> dict[str, Any]:
        return {"messages": [model.invoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(tools, wrap_tool_call=wrapper))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition, ["tools", END])
    graph.add_edge("tools", "agent")
    final = graph.compile().invoke({"messages": [("user", argv[2])]}, {"recursion_limit": 50})
    print(final["messages"][-1].content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
