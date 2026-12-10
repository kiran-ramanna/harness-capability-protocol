"""Run one Strands Agents turn for an HCP adapter run.

``hcp_strands_runner.py CONFIG PROMPT``: CONFIG is the JSON the adapter's installer wrote
(``model_url``, ``model``, ``api_key``, ``bound``). The agent has the Strands vended
``shell`` and ``write`` tools on the host, the OpenAI-compatible model at ``model_url``
and, when bound, the HCP hook provider next to this file. Prints the final text.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from strands import Agent  # type: ignore[import-not-found,unused-ignore]
from strands.models.openai import OpenAIModel  # type: ignore[import-not-found,unused-ignore]
from strands.vended_tools import shell, write  # type: ignore[import-not-found,unused-ignore]


def main(argv: list[str]) -> int:
    config = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    hooks: list[object] = []
    if config.get("bound"):
        sys.path.insert(0, str(Path(__file__).parent))
        from hcp_strands_hook import HcpHooks  # type: ignore[import-not-found,unused-ignore]

        hooks.append(HcpHooks())
    model = OpenAIModel(
        client_args={"base_url": config["model_url"], "api_key": config["api_key"]},
        model_id=config["model"],
    )
    agent = Agent(model=model, tools=[shell, write], hooks=hooks, callback_handler=None)
    result = agent(argv[2])
    print(str(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
