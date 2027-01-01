import json
from unittest.mock import patch
from uuid import uuid4

import pytest

from pricing_service.advice import PricingAnalysis


@pytest.mark.parametrize("case", ["success", "replay", "refused", "invalid", "timeout", "wrong_id"])
def test_background_analysis(monkeypatch, case):
    monkeypatch.setenv("PRICING_AI_SERVICE_URL", "https://fixture.invalid")
    monkeypatch.setenv("PRICING_AI_SERVICE_TOKEN", "fixture")
    tenant, request = uuid4(), uuid4()
    operation = PricingAnalysis(request, tenant, "example@default", 500, 4500)
    with patch("pricing_service.advice.http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        reply = conn.getresponse.return_value
        reply.status = 200
        reply.read.return_value = json.dumps({
            "request_id": str(uuid4() if case == "wrong_id" else request),
            "status": "refused" if case == "refused" else "suggested",
            "replayed": case == "replay",
            "result": {"direction": "invalid" if case == "invalid" else "hold"},
        })
        if case == "timeout":
            conn.getresponse.side_effect = TimeoutError
        expected = "hold" if case == "success" else None
        assert operation.direction() == expected
        assert operation.direction() == expected
        conn.request.assert_called_once()
        method, path, body, headers = conn.request.call_args.args
        assert (method, path) == ("POST", "/internal/v1/decisions")
        assert headers["Authorization"] == "Bearer fixture" and headers["X-Tenant-ID"] == str(tenant)
        payload = json.loads(body)
        assert payload["decision_class"] == "decision.pricing_advice"
        assert payload["request_id"] == str(request)
        assert payload["subject"] == {"tenant_id": str(tenant)}
        assert set(payload) == {"request_id", "subject", "decision_class", "input"}


def test_no_cleartext_bearer(monkeypatch):
    monkeypatch.setenv("PRICING_AI_SERVICE_URL", "http://remote.invalid")
    monkeypatch.setenv("PRICING_AI_SERVICE_TOKEN", "fixture")
    with patch("pricing_service.advice.http.client.HTTPConnection") as plain, \
            patch("pricing_service.advice.http.client.HTTPSConnection") as tls:
        assert PricingAnalysis(uuid4(), uuid4(), "a", 1, 2).direction() is None
        plain.assert_not_called()
        tls.assert_not_called()


@pytest.mark.parametrize("setting,value", [
    ("PRICING_AI_SERVICE_URL", None), ("PRICING_AI_SERVICE_URL", ""),
    ("PRICING_AI_SERVICE_URL", "http://fixture.invalid"),
    ("PRICING_AI_SERVICE_URL", "https://fixture.invalid:bad"),
    ("PRICING_AI_SERVICE_TOKEN", None), ("PRICING_AI_SERVICE_TOKEN", " "),
])
def test_command_configuration(monkeypatch, capsys, setting, value):
    from pricing_service.advice import main

    monkeypatch.setenv("PRICING_AI_SERVICE_URL", "https://fixture.invalid")
    monkeypatch.setenv("PRICING_AI_SERVICE_TOKEN", "fixture")
    if value is None:
        monkeypatch.delenv(setting)
    else:
        monkeypatch.setenv(setting, value)
    with patch("sys.argv", ["advice", str(uuid4()), str(uuid4()), "a", "1", "2"]), \
            patch("pricing_service.advice.http.client.HTTPSConnection") as connect:
        with pytest.raises(SystemExit) as error:
            main()
        assert error.value.code != 0
        output = capsys.readouterr()
        assert setting in output.err and not output.out
        connect.assert_not_called()


def test_command_timeout(monkeypatch, capsys):
    from pricing_service.advice import main

    monkeypatch.setenv("PRICING_AI_SERVICE_URL", "https://fixture.invalid")
    monkeypatch.setenv("PRICING_AI_SERVICE_TOKEN", "fixture")
    with patch("sys.argv", ["advice", str(uuid4()), str(uuid4()), "a", "1", "2"]), \
            patch("pricing_service.advice.http.client.HTTPSConnection", side_effect=TimeoutError):
        main()
    assert json.loads(capsys.readouterr().out) == {"direction": None}
