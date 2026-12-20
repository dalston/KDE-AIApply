#!/usr/bin/env python3
"""Fake MCP stdio server for tests: real JSON-RPC over pipes, fake tools.

This is NOT a real MCP server implementation -- it implements just
enough of the protocol (initialize, tools/list with pagination,
tools/call) to exercise aia's client honestly. Passing tests against
it prove the client speaks the wire format; they do not prove any
particular real-world server works. That check is owed on the
workstation with a real server (see ROADMAP.md).
"""
import json
import sys

TOOLS = [
    {"name": "echo", "description": "Echo text back",
     "inputSchema": {"type": "object",
                     "properties": {"text": {"type": "string"}},
                     "required": ["text"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "add", "description": "Add two numbers",
     "inputSchema": {"type": "object",
                     "properties": {"a": {"type": "number"},
                                    "b": {"type": "number"}},
                     "required": ["a", "b"]}},
    {"name": "explode", "description": "Always errors",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"destructiveHint": True}},
]


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        method, mid = message.get("method"), message.get("id")
        if mid is None:
            continue  # notification
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {},
                      "serverInfo": {"name": "fake-mcp", "version": "0.0.1"}}
        elif method == "tools/list":
            cursor = (message.get("params") or {}).get("cursor")
            if cursor is None:  # page 1 of 2, to exercise pagination
                result = {"tools": TOOLS[:2], "nextCursor": "page2"}
            else:
                result = {"tools": TOOLS[2:]}
        elif method == "tools/call":
            params = message.get("params") or {}
            name, args = params.get("name"), params.get("arguments") or {}
            if name == "echo":
                result = {"content": [{"type": "text",
                                       "text": str(args.get("text", ""))}]}
            elif name == "add":
                result = {"content": [{"type": "text", "text": json.dumps(
                    {"sum": args.get("a", 0) + args.get("b", 0)})}]}
            elif name == "explode":
                result = {"isError": True, "content": [
                    {"type": "text", "text": "kaboom"}]}
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32602, "message": f"unknown tool {name}"}})
                continue
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32601, "message": f"unknown method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": result})


if __name__ == "__main__":
    main()
