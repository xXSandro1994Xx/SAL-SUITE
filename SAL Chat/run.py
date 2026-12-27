"""Dual-port ASGI launcher: serves SAL Chat on port 80 (proxy/web) and port 8000 (internal platform API)."""
import asyncio
import uvicorn
from app.main import app


async def main() -> None:
    cfg_80 = uvicorn.Config(app, host="0.0.0.0", port=80, proxy_headers=True, forwarded_allow_ips="*")
    cfg_8000 = uvicorn.Config(app, host="0.0.0.0", port=8000, proxy_headers=True, forwarded_allow_ips="*")
    srv_80 = uvicorn.Server(cfg_80)
    srv_8000 = uvicorn.Server(cfg_8000)
    await asyncio.gather(srv_80.serve(), srv_8000.serve())


if __name__ == "__main__":
    asyncio.run(main())
