"""최소 MCP(Streamable HTTP) 클라이언트 — 경매레이더·korean-law 를 코드에서 직접 부른다.

Claude Code 세션 안에서는 커넥터 도구를 쓰면 되지만, 원장 채점·야간 배치처럼
사람 없이 돌릴 때는 이 클라이언트로 같은 도구를 불러 raw/*.json 에 저장한다.
LLM 이 응답을 옮겨 적다 생기는 전사 오류를 없애는 목적도 있다.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

AUCTION_RADAR_URL = os.environ.get("AUCTION_RADAR_MCP_URL", "https://auction-radar.com/mcp")
KOREAN_LAW_URL = os.environ.get("KOREAN_LAW_MCP_URL", "https://mcp.gomdori.app/law")
PROTOCOL = "2025-03-26"


class MCPError(RuntimeError):
    pass


def _parse_body(body: str, content_type: str) -> dict:
    if "text/event-stream" in content_type:
        last = None
        for line in body.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    last = json.loads(payload)
        if last is None:
            raise MCPError("SSE 응답에 data 가 없습니다")
        return last
    return json.loads(body) if body.strip() else {}


class MCPClient:
    def __init__(self, url: str, headers: dict | None = None, timeout: float = 60, opener=None):
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        self.session_id: str | None = None
        self._id = 0
        self._open = opener or urllib.request.urlopen

    def _post(self, msg: dict) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **self.headers}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=json.dumps(msg).encode(), headers=h, method="POST")
        with self._open(req, timeout=self.timeout) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session_id = sid
            body = resp.read().decode("utf-8")
            return _parse_body(body, resp.headers.get("Content-Type", ""))

    def _rpc(self, method: str, params: dict | None = None) -> Any:
        self._id += 1
        out = self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        if "error" in out:
            raise MCPError(out["error"])
        return out.get("result")

    def initialize(self) -> dict:
        res = self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                       "clientInfo": {"name": "auction-pipeline", "version": "0.1"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res

    def list_tools(self) -> list[dict]:
        return (self._rpc("tools/list") or {}).get("tools", [])

    def call(self, name: str, arguments: dict) -> dict:
        res = self._rpc("tools/call", {"name": name, "arguments": {k: v for k, v in arguments.items() if v is not None}})
        if res is None:
            raise MCPError(f"{name}: 빈 응답")
        if res.get("structuredContent"):
            return res["structuredContent"]
        texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        joined = "\n".join(texts)
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            return {"ok": not res.get("isError", False), "text": joined}
