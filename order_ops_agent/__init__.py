"""NovaCart Order & Refund Operations Agent package.

Exports `app` and `root_agent` at package level for seamless discovery by the
Google ADK CLI (`adk run`, `adk web`, `adk api_server`, `adk eval`, `adk deploy`).
"""

from order_ops_agent.agent import app, build_app, build_root_agent, root_agent

__all__ = ["app", "build_app", "build_root_agent", "root_agent"]
