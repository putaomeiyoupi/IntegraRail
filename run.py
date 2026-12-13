"""启动入口：uvicorn app.main:app --reload --port 8000
部署到云时可用环境变量覆盖：HOST（默认 0.0.0.0）、PORT（默认 8000）。
"""
import os
import uvicorn

if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    # 2026-10-28 多端审计 A3：反代链路上的**真实客户端 IP**。
    # uvicorn 的 proxy_headers 默认开启，但只信任 FORWARDED_ALLOW_IPS（默认 127.0.0.1）。
    #   · Caddy 在宿主机反代 127.0.0.1:8000 → 默认值正确，request.client.host 是真 IP；
    #   · 若前面**再加一层**（群晖反向代理 / Nginx / Cloudflare），必须把该层地址填进
    #     FORWARDED_ALLOW_IPS（逗号分隔；容器网络常见网段如 172.16.0.0/12）。
    #     否则所有请求都被视为同一 IP ⇒ 登录 IP 频控（5 次失败/60s）变成**全公司共享
    #     一个计数桶**：一两个人输错密码，所有人一起 429。
    # ⚠️ 刻意保持**单进程**（不传 workers）。原先的头号理由「限流是进程内内存」已于
    #    2026-10-29 修掉（改成 DB 固定窗口，跨进程一致）。**仍拒绝多 worker 的原因**是剩下两条：
    #      ① 每个 worker 启动都会各起一次迁移子进程（`lifespan`），并发 `alembic upgrade` 不安全；
    #      ② `logs/app.log` 多进程追加会交错，且没有按 pid 分流。
    #    这两条收口之后，才允许把下面这道闸门放开。
    workers = int(os.getenv("SSR_WEB_WORKERS", "1") or "1")
    if workers > 1:
        raise SystemExit(
            "拒绝启动：SSR_WEB_WORKERS=%d。限流已改为 DB 固定窗口（不再是阻塞项），"
            "但还有两条未收口：① 每个 worker 会各起一次启动迁移（并发 alembic 不安全）；"
            "② 多进程写同一个 logs/app.log 会交错。先解决这两条再放开本限制。" % workers
        )
    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=False,
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
