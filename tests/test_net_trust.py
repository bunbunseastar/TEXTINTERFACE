"""1.14.1：HTTPS 用操作系统的证书校验（truststore）。"""
from __future__ import annotations

import builtins
import ssl

import ati.net_trust as net_trust


def test_system_certificates_are_used_and_verification_stays_on(monkeypatch):
    calls = []
    monkeypatch.setattr(net_trust, "_used", False)
    import truststore

    monkeypatch.setattr(truststore, "inject_into_ssl", lambda: calls.append(1))
    assert net_trust.use_system_certificates() is True
    assert net_trust.use_system_certificates() is True
    assert calls == [1]  # 只装一次
    assert ssl.create_default_context().verify_mode == ssl.CERT_REQUIRED


def test_missing_truststore_keeps_the_old_way(monkeypatch, caplog):
    monkeypatch.setattr(net_trust, "_used", False)
    real_import = builtins.__import__

    def no_truststore(name, *args, **kwargs):
        if name == "truststore":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_truststore)
    assert net_trust.use_system_certificates() is False
    assert "没有安装 truststore" in caplog.text


def test_a_failing_injection_does_not_stop_the_program(monkeypatch):
    monkeypatch.setattr(net_trust, "_used", False)
    import truststore

    def broken():
        raise RuntimeError("[测试]")

    monkeypatch.setattr(truststore, "inject_into_ssl", broken)
    assert net_trust.use_system_certificates() is False
