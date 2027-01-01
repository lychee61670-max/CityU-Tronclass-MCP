"""Direct, in-process tests of archived adapter behaviour, never a server."""

from __future__ import annotations

from typing import Any

import anyio
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools.base import Tool
from pydantic import ValidationError

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import _to_call_result

from .adapters import isolated_handlers


def _no_calendar(**_):
    raise AssertionError("No external services in the retained adapter fixtures")


class _EmptyVault:
    @staticmethod
    def load():
        return None


class AdapterFixture:
    """Validate archived arguments locally. All data sources must be supplied by tests."""

    def __init__(self, *, vault=None, tronclass=None, urp_services=None, disabled_tools=(), download_broker=None):
        operations = isolated_handlers(
            session_vault=vault if vault is not None else _EmptyVault(),
            tc=tronclass,
            urp_svc=urp_services,
            download_broker=download_broker,
            disabled=frozenset(disabled_tools),
            load_calendar=_no_calendar,
        )
        self.adapters = {
            fn.__name__: Tool.from_function(fn, structured_output=False) for fn in operations
        }

    async def invoke(self, name: str, args: dict[str, Any]):
        op = self.adapters[name]
        try:
            validated = op.fn_metadata.arg_model.model_validate(args)
            payload = await anyio.to_thread.run_sync(lambda: op.fn(**validated.model_dump()))
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc
        except AppError as exc:
            payload = exc.to_result()
        return _to_call_result(payload, is_error=not payload.get("ok", False))
