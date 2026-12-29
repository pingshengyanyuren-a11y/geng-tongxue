"""独立校园通行证本地 HTTP Broker 服务（`127.0.0.1:19333`）。

当团队多人合作或跨语言模块（如 TypeScript MCP、桌面客户端、Zotero 插件）需要与
`campus_auth` 登录底座解耦通信时，可运行 `campus-auth serve` 启动此本地回环服务。
仅绑定 `127.0.0.1`，不对外网暴露任何端口。
"""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

from campus_auth.broker import CampusAuthBroker, build_carsi_sso_url
from campus_auth.models import CampusAuthError, CampusAuthErrorCode
from campus_auth.registry import search_universities
from campus_auth.whitelist import AcademicDomainGuard


class _BrokerRequestHandler(BaseHTTPRequestHandler):
    """处理本地学术 Agent 模块发来的认证状态查询、白名单校验与按需 SSO 解锁请求。"""

    profile_name: str = "campus"

    def log_message(self, fmt: str, *args: Any) -> None:
        # 保持安静的标准日志，不污染 stdout
        return

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        broker = CampusAuthBroker(profile_name=self.profile_name)

        try:
            if parsed.path == "/v1/status":
                report = asyncio.run(broker.get_status_report())
                self._send_json(200, report)
                return

            if parsed.path == "/v1/schools":
                q = (qs.get("q") or [""])[0]
                limit = int((qs.get("limit") or ["10"])[0])
                schools = search_universities(q, limit=limit)
                self._send_json(200, {"ok": True, "count": len(schools), "schools": [s.model_dump() for s in schools]})
                return

            if parsed.path == "/v1/check-domain":
                target = (qs.get("url") or [""])[0]
                ok, reason = AcademicDomainGuard.is_url_permitted(target)
                self._send_json(200 if ok else 403, {"ok": ok, "url": target, "reason": reason})
                return

            if parsed.path == "/v1/sso-url":
                resource = (qs.get("resource") or ["cnki"])[0]
                target = (qs.get("target") or [""])[0]
                if target:
                    AcademicDomainGuard.assert_permitted(target)
                state = broker.load_state()
                if state.university is None:
                    raise CampusAuthError(
                        CampusAuthErrorCode.NOT_LOGGED_IN,
                        "尚未绑定任何高校通行证，请先运行 `campus-auth login --school \"<您的高校>\"`。",
                    )
                univ = state.university
                sso_url = build_carsi_sso_url(resource, univ.idp_entity_id, target_url=target)
                self._send_json(
                    200,
                    {"ok": True, "school": univ.name_zh, "resource": resource, "sso_url": sso_url},
                )
                return

            self._send_json(404, {"ok": False, "message": f"未知的 Broker 路由：{parsed.path}"})
        except CampusAuthError as err:
            self._send_json(400, err.to_payload())
        except Exception as exc:
            self._send_json(500, {"ok": False, "message": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or "0")
        body_raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        data = json.loads(body_raw) if body_raw.strip() else {}
        broker = CampusAuthBroker(profile_name=self.profile_name)

        try:
            if parsed.path == "/v1/unlock":
                resource = str(data.get("resource") or "cnki")
                target_url = str(data.get("target_url") or "")

                async def _do_unlock() -> dict[str, Any]:
                    async with broker.connect_session(auto_launch=False) as (_, ctx, _):
                        pg = await broker.ensure_resource_unlocked(ctx, resource, target_url=target_url)
                        return {"ok": True, "resource": resource, "unlocked_url": pg.url}

                res = asyncio.run(_do_unlock())
                self._send_json(200, res)
                return

            self._send_json(404, {"ok": False, "message": f"未知的 POST 路由：{parsed.path}"})
        except CampusAuthError as err:
            self._send_json(403, err.to_payload())
        except Exception as exc:
            self._send_json(500, {"ok": False, "message": str(exc)})


def run_broker_daemon(host: str = "127.0.0.1", port: int = 19333, profile_name: str = "campus") -> None:
    """启动本地回环 HTTP Broker 守护服务。"""
    _BrokerRequestHandler.profile_name = profile_name
    server = ThreadingHTTPServer((host, port), _BrokerRequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
