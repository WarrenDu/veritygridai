"""Immutable snapshots of the gateway's organization tool registry."""

from dataclasses import dataclass, fields
from typing import Any, Literal


@dataclass(frozen=True)
class RegisteredTool:
    id: str
    name: str
    tool_version: str
    active: bool
    supported: bool
    permission: str | None
    side_effect: Literal["read_only", "write", "financial"] | None

    @classmethod
    def _parse(cls, row: Any) -> "RegisteredTool":
        if not isinstance(row, dict) or row.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        for key in ("id", "name", "tool_version"):
            if not isinstance(row[key], str) or not row[key].strip():
                raise ValueError
        if type(row["active"]) is not bool or type(row["supported"]) is not bool:
            raise ValueError
        if row["supported"]:
            if row["permission"] != row["name"] or row["side_effect"] not in ("read_only", "write", "financial"):
                raise ValueError
        elif row["permission"] is not None or row["side_effect"] is not None:
            raise ValueError
        return cls(**row)


@dataclass(frozen=True)
class ToolRegistry:
    organization_id: str
    version: int
    execution_paused: bool
    tools: tuple[RegisteredTool, ...]

    @classmethod
    def _parse(cls, data: Any, organization_id: str) -> "ToolRegistry":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        if data["organization_id"] != organization_id or type(data["execution_paused"]) is not bool:
            raise ValueError
        if type(data["version"]) is not int or data["version"] < 1 or not isinstance(data["tools"], list):
            raise ValueError
        tools = tuple(RegisteredTool._parse(row) for row in data["tools"])
        if len({tool.id for tool in tools}) != len(tools) or len({tool.name for tool in tools}) != len(tools):
            raise ValueError
        return cls(organization_id, data["version"], data["execution_paused"], tools)
