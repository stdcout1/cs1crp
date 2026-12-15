#!/usr/bin/env python3
"""
MCP server for the CS2 Asset Editor bridge mod.

This is the agent-facing half. It speaks MCP over stdio and forwards each tool
call to the in-game helper mod's loopback HTTP listener (see
`C:\\Users\\dev01\\RiderProjects\\cs2-asset-mcp`).

Why a bridge at all
------------------
The Asset Importer is not a CLI. It lives inside the running game, mutates the
ECS world, and produces virtual-texture artefacts via native code
(`Colossal.AssetPipeline.Native`) that cannot be reproduced outside the process.
So the only correct way to make assets is to drive the game. This server is the
thin seam: JSON-RPC on stdio in, HTTP on 127.0.0.1 out.

Tool surface
------------
    cs2_bridge_status      is the game reachable, which world, how many prefabs
    cs2_import_asset       run the real AssetImportPipeline over one asset folder
    cs2_list_prefabs       enumerate prefab names (for template selection)
    cs2_game_log_tail      tail the mod's own log for import diagnostics

Run it as an MCP stdio server:  python cs2_asset_mcp.py
It requires only the standard library.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_PORT = 8724
HOST = "127.0.0.1"

# Where the mod writes its log; used by cs2_game_log_tail.
LOG_DIR = os.path.expandvars(
    r"%USERPROFILE%\AppData\LocalLow\Colossal Order\Cities Skylines II\Logs")
MOD_LOG = os.path.join(LOG_DIR, "cs2-asset-mcp.log")


def _port() -> int:
    raw = os.environ.get("CS2_ASSET_MCP_PORT")
    return int(raw) if raw and raw.isdigit() else DEFAULT_PORT


def _call(path: str, payload: dict | None = None, timeout: float = 600.0) -> dict:
    """POST/GET the bridge and return the decoded JSON body."""
    url = f"http://{HOST}:{_port()}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return {"ok": True, "status": resp.status, "body": _maybe_json(body)}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return {"ok": False, "status": exc.code, "body": _maybe_json(body)}
    except urllib.error.URLError as exc:
        return {
            "ok": False,
            "status": None,
            "body": {
                "error": "bridge unreachable",
                "detail": str(exc.reason),
                "hint": ("Is Cities: Skylines II running with the cs2-asset-mcp mod "
                         "loaded, and did the listener bind?"),
            },
        }


def _maybe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return text


# --------------------------------------------------------------------- tools


def tool_status() -> dict:
    return _call("/status", timeout=10.0)


def tool_import(project_root: str, asset_folder: str = "", seed: str | None = None,
                convert_to_vt: bool = True, timeout: float = 600.0) -> dict:
    """Run the real import pipeline. `project_root` must exist on disk."""
    if not os.path.isdir(project_root):
        return {"ok": False, "body": {"error": f"project_root is not a directory: {project_root}"}}
    payload = {
        "projectRoot": project_root,
        "convertToVT": "true" if convert_to_vt else "false",
    }
    if asset_folder:
        payload["assetFolder"] = asset_folder
    if seed:
        payload["seed"] = seed
    return _call("/import", payload, timeout=timeout)


def tool_list_prefabs() -> dict:
    return _call("/prefabs", {}, timeout=30.0)


def tool_log_tail(lines: int = 120) -> dict:
    """Tail the mod's log; falls back to the game's Player.log if absent."""
    for path in (MOD_LOG, os.path.join(LOG_DIR, "Player.log")):
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    content = fh.readlines()
            except OSError as exc:
                return {"ok": False, "body": {"error": str(exc)}}
            return {"ok": True, "body": {
                "file": path,
                "lines": [ln.rstrip("\n") for ln in content[-max(1, lines):]],
            }}
    return {"ok": False, "body": {"error": "no log found", "searched": [MOD_LOG, LOG_DIR]}}


TOOLS = {
    "cs2_bridge_status": {
        "fn": tool_status,
        "description": ("Check whether the in-game Asset Editor bridge is reachable, "
                        "which ECS world it is in, and how many prefabs are loaded."),
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "cs2_import_asset": {
        "fn": tool_import,
        "description": ("Run Cities: Skylines II's real AssetImportPipeline over one asset "
                        "folder inside a Project Root, exactly as the in-game Asset Importer "
                        "does. This is the only way to produce virtual-textured assets."),
        "schema": {
            "type": "object",
            "properties": {
                "project_root": {"type": "string",
                                 "description": "Absolute path to the Project Root folder."},
                "asset_folder": {"type": "string",
                                 "description": "Sub-folder name to import; empty imports the root."},
                "seed": {"type": "string",
                         "description": "Import seed; names ImportedData/<seed>. Optional."},
                "convert_to_vt": {"type": "boolean", "default": True,
                                  "description": "Build virtual-texture artefacts (needed to ship)."},
            },
            "required": ["project_root"],
            "additionalProperties": False,
        },
    },
    "cs2_list_prefabs": {
        "fn": tool_list_prefabs,
        "description": "List loaded prefab names, for choosing an Existing Prefab template.",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "cs2_game_log_tail": {
        "fn": tool_log_tail,
        "description": "Tail the bridge mod's log (or Player.log) for import diagnostics.",
        "schema": {
            "type": "object",
            "properties": {"lines": {"type": "integer", "default": 120}},
            "additionalProperties": False,
        },
    },
}


# ------------------------------------------------------------------ MCP stdio


def _result(payload: Any) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}]}


def _error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def handle(request: dict) -> dict | None:
    method = request.get("method")
    rid = request.get("id")

    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "cs2-asset-mcp", "version": "0.1.0"},
        }}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": name, "description": spec["description"], "inputSchema": spec["schema"]}
            for name, spec in TOOLS.items()
        ]}}
    if method == "tools/call":
        params = request.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        spec = TOOLS.get(name)
        if spec is None:
            return {"jsonrpc": "2.0", "id": rid, "result": _error(f"unknown tool: {name}")}
        try:
            payload = spec["fn"](**args)
        except TypeError as exc:
            return {"jsonrpc": "2.0", "id": rid, "result": _error(f"bad arguments: {exc}")}
        except Exception as exc:                      # noqa: BLE001 - surface to the agent
            return {"jsonrpc": "2.0", "id": rid, "result": _error(f"{type(exc).__name__}: {exc}")}
        return {"jsonrpc": "2.0", "id": rid, "result": _result(payload)}
    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        response = handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
