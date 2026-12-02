import asyncio
from datetime import timedelta

import httpx
import pytest

from triton_telemetry import core
from triton_telemetry.exceptions import (
    CorruptedPayloadError,
    NetworkPeeringError,
    ProviderTimeoutError,
)


@pytest.fixture(autouse=True)
def _patch_client(monkeypatch):
    holder = {"handler": None, "get_calls": []}
    real_client = httpx.AsyncClient

    def handler_de_prueba(request):
        response = holder["handler"](request)
        # MockTransport no cierra la respuesta, se fija elapsed manualmente
        response.elapsed = timedelta(0)
        return response

    def patched(**kwargs):
        return real_client(transport=httpx.MockTransport(handler_de_prueba), **kwargs)

    original_get = real_client.get

    async def get_spy(self, url, **kwargs):
        holder["get_calls"].append({"url": str(url), **kwargs})
        return await original_get(self, url, **kwargs)

    monkeypatch.setattr(core.httpx, "AsyncClient", patched)
    monkeypatch.setattr(real_client, "get", get_spy)

    def configurar(handler):
        holder["handler"] = handler
        return holder

    return configurar


def _run(coro):
    return asyncio.run(coro)


def test_nominal(_patch_client):
    _patch_client(lambda request: httpx.Response(200, json={"id": 1}))
    result = _run(core.query_provider_telemetry("AWS", timeout=2.0))
    assert result["provider"] == "AWS"
    assert result["status"] == "NOMINAL"
    assert result["payload_id"] == 1


def test_timeout_se_mapea_a_provider_timeout(_patch_client):
    # El timeout de httpx depende de I/O real; en el mock se inyecta la excepcion directamente
    def timeout_handler(request):
        raise httpx.ReadTimeout("Latencia simulada superior al limite", request=request)

    patch = _patch_client(timeout_handler)
    with pytest.raises(ProviderTimeoutError) as excinfo:
        _run(core.query_provider_telemetry("AWS", timeout=0.5))
    assert "Provider_ID: AWS" in excinfo.value.__notes__
    assert patch["get_calls"][-1]["timeout"] == 0.5


def test_estatus_504_se_mapea_a_corrupted_payload(_patch_client):
    _patch_client(lambda request: httpx.Response(504))
    with pytest.raises(CorruptedPayloadError) as excinfo:
        _run(core.query_provider_telemetry("Azure", timeout=2.0))
    assert any("504" in note for note in excinfo.value.__notes__)


def test_payload_xml_se_mapea_a_corrupted_payload(_patch_client):
    _patch_client(lambda request: httpx.Response(200, content=b"<xml>oops</xml>"))
    with pytest.raises(CorruptedPayloadError):
        _run(core.query_provider_telemetry("GCP", timeout=2.0))


def test_error_de_transporte_se_mapea_a_network_peering(_patch_client):
    def connect_error_handler(request):
        raise httpx.ConnectError("DNS caido", request=request)

    _patch_client(connect_error_handler)
    with pytest.raises(NetworkPeeringError) as excinfo:
        _run(core.query_provider_telemetry("AWS", timeout=1.0))
    assert "Provider_ID: AWS" in excinfo.value.__notes__


@pytest.mark.parametrize("payload", [[{"id": 1}], "texto", 42])
def test_json_no_objeto_se_mapea_a_corrupted_payload(_patch_client, payload):
    _patch_client(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(CorruptedPayloadError) as excinfo:
        _run(core.query_provider_telemetry("AWS", timeout=2.0))
    assert any(note.startswith("Payload_Type:") for note in excinfo.value.__notes__)


def test_json_null_se_mapea_a_corrupted_payload(_patch_client):
    _patch_client(
        lambda request: httpx.Response(
            200, content=b"null", headers={"content-type": "application/json"}
        )
    )
    with pytest.raises(CorruptedPayloadError) as excinfo:
        _run(core.query_provider_telemetry("AWS", timeout=2.0))
    assert any(note.startswith("Payload_Type: NoneType") for note in excinfo.value.__notes__)


def test_scan_agrupa_fallos_en_exception_group(_patch_client):
    def handler(request):
        if str(request.url).endswith("posts/1"):
            return httpx.Response(200, json={"id": 1})
        return httpx.Response(504)

    _patch_client(handler)
    with pytest.raises(ExceptionGroup) as excinfo:
        _run(core.scan_all_providers(["AWS", "Azure"], timeout=2.0))
    assert len(excinfo.value.exceptions) == 1


def test_scan_conserva_fallos_de_todos_los_proveedores(_patch_client):
    _patch_client(lambda request: httpx.Response(504, request=request))

    with pytest.raises(ExceptionGroup) as excinfo:
        _run(core.scan_all_providers(["AWS", "Azure", "GCP"], timeout=2.0))

    assert len(excinfo.value.exceptions) == 3
    assert all(isinstance(error, CorruptedPayloadError) for error in excinfo.value.exceptions)
