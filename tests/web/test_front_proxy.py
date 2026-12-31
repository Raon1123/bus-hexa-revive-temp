"""앞단 nginx(ADR-015): 접속자 주소 전달과 컨테이너 설정의 짝이 맞는지."""
from __future__ import annotations

import ipaddress
import os
import re
import subprocess
from pathlib import Path

import pytest
from flask import request

from bushexa.config import AppConfig
from bushexa.web.app import create_app

DOCKER = Path(__file__).resolve().parents[2] / "docker"


def _remote_addr(tmp_path, extra: dict) -> str:
    config = AppConfig.from_env(
        environ={"BUSHEXA_API_KEY": "x", "DATABASE_URL": f"sqlite:///{tmp_path}/t.db",
                 "BUSHEXA_SESSION_SECRET": "x", "BUSHEXA_LOG_DIR": str(tmp_path / "logs"), **extra},
        data_dir=tmp_path, secret_dir=tmp_path,
    )
    app = create_app(config)
    app.add_url_rule("/_addr", "addr", lambda: request.remote_addr)
    res = app.test_client().get("/_addr", headers={"X-Forwarded-For": "203.0.113.7"},
                                environ_base={"REMOTE_ADDR": "127.0.0.1"})
    return res.get_data(as_text=True)


def test_forwarded_address_is_used_only_behind_front_proxy(tmp_path):
    """앞단이 있다고 설정했을 때만 X-Forwarded-For 를 접속자 주소로 쓴다. 기본은 무시한다(주소 속이기 방지)."""
    assert _remote_addr(tmp_path, {"BUSHEXA_TRUST_PROXY": "1"}) == "203.0.113.7"
    assert _remote_addr(tmp_path, {}) == "127.0.0.1"


def test_app_is_reachable_only_through_nginx():
    """앱은 컨테이너 안(127.0.0.1)에서만 듣고, nginx 가 그 포트로 넘기며, 주소 헤더를 덧붙이지 않고 덮어쓴다."""
    supervisord = (DOCKER / "supervisord.conf").read_text(encoding="utf-8")
    web = supervisord.split("[program:web]")[1].split("[program:")[0]
    port = re.search(r"serve --host 127\.0\.0\.1 --port (\d+)", web).group(1)
    assert 'BUSHEXA_TRUST_PROXY="1"' in web
    nginx = (DOCKER / "nginx.conf").read_text(encoding="utf-8")
    assert f"proxy_pass http://127.0.0.1:{port};" in nginx
    assert "listen 8000 " in nginx
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in nginx
    assert "$proxy_add_x_forwarded_for" not in nginx


def test_limit_counts_visitor_address_behind_cloudflare():
    """Cloudflare 뒤에서 모두가 한도 하나를 나눠 쓰지 않도록 CF-Connecting-IP 를 접속자 주소로 쓰고, 아무 주소나 믿지는 않는다."""
    nginx = (DOCKER / "nginx.conf").read_text(encoding="utf-8")
    assert "real_ip_header CF-Connecting-IP;" in nginx
    trusted = [ipaddress.ip_network(n) for n in re.findall(r"set_real_ip_from (\S+);", nginx)]

    def is_trusted(address: str) -> bool:
        return any(ipaddress.ip_address(address) in net for net in trusted)

    assert all(map(is_trusted, ["127.0.0.1", "10.89.0.1", "172.17.0.1", "104.16.0.1", "2606:4700::1"]))
    assert not any(map(is_trusted, ["203.0.113.7", "8.8.8.8", "2001:db8::1"]))
    for zone in ("limit_req_zone", "limit_conn_zone"):
        assert re.search(rf"{zone}\s+\$binary_remote_addr ", nginx)


@pytest.mark.parametrize("value, dry_run", [(None, "off"), ("", "off"), ("on", "off"), ("log", "on"), ("yes", "on")])
def test_rate_limit_switch(tmp_path, value, dry_run):
    """기본은 거절이고 BUSHEXA_RATE_LIMIT=log 면 기록만 한다. 오타는 기록만 하고 nginx 는 그대로 뜬다."""
    fake = tmp_path / "nginx"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    out = tmp_path / "out.conf"
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "NGINX_CONF_OUT": str(out)}
    if value is not None:
        env["BUSHEXA_RATE_LIMIT"] = value
    done = subprocess.run(["sh", str(DOCKER / "start-nginx.sh")], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    conf = out.read_text(encoding="utf-8")
    assert f"limit_req_dry_run {dry_run};" in conf and f"limit_conn_dry_run {dry_run};" in conf
    assert ("경고" in done.stderr) == (value == "yes")
