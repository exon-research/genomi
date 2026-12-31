"""Exercise presented MCP responses and measure their wire cost."""

from __future__ import annotations

import json

from genomi.interfaces import mcp
from tests.support.runtime.genomi import DEFAULT_TASK_ENTRY_TOOLS


class McpTrajectoryMixin:
    def setUp(self):
        super().setUp()
        self.costs = []

    def tool(self, name, *, error=False, **params):
        direct = name in DEFAULT_TASK_ENTRY_TOOLS
        response = mcp.handle_request(
            {
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": name if direct else "genomi.invoke",
                    "arguments": params if direct else {"tool": name, "params": params},
                },
            }
        )["result"]
        message = response["content"][0]["text"]
        self.costs.append((name, len(message.encode())))
        self.assertEqual(bool(response.get("isError")), error, message[:500])
        return json.loads(message)
