import httpx
import pytest
from curl_cffi.requests.exceptions import Timeout as CurlTimeout

from shenoto_mcp import http

pytestmark = pytest.mark.anyio
ORIGIN = "https://" + sorted(http.HOSTS)[0]


@pytest.mark.parametrize("proxy", ["", "http://127.0.0.1:8080"])
async def test_only_explicit_proxy_is_used(monkeypatch, proxy):
    settings = {}

    def transport(**kwargs):
        settings.update(kwargs)
        return httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True}))

    monkeypatch.setenv("HTTPS_PROXY", "http://unreachable.invalid:1234")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("SHENOTO_MCP_PROXY", proxy)
    monkeypatch.setattr(http, "_XhrTransport", transport)
    assert await http.fetch(ORIGIN + "/") == {"ok": True}
    assert settings["proxy"] == (proxy or None)
    assert settings["curl_options"][http.CurlOpt.NOPROXY] == ("" if proxy else "*")


async def test_unexpected_html_is_not_cached(api):
    api["/"] = lambda _: httpx.Response(200, text="<html>temporary outage</html>")
    with pytest.raises(http.ApiError, match="non-JSON"):
        await http.fetch(ORIGIN + "/")
    api["/"] = {"ok": True}
    assert await http.fetch(ORIGIN + "/") == {"ok": True}
    assert len(api.calls) == 2


@pytest.mark.parametrize("code, attempts", [(400, 1), (429, 3), (503, 3)])
async def test_retry_budget_and_redaction(api, code, attempts):
    api["/"] = lambda _: httpx.Response(code, headers={"Retry-After": "invalid"}, text="internal diagnostic")
    with pytest.raises(http.ApiError) as err:
        await http.fetch(ORIGIN + "/")
    assert err.value.status == code and "internal diagnostic" not in str(err.value)
    assert len(api.calls) == attempts


async def test_network_failure_does_not_disclose_connection_details(api):
    def unavailable(request):
        raise httpx.ConnectError("private connection info", request=request)

    api["/"] = unavailable
    with pytest.raises(http.ApiError) as err:
        await http.fetch(ORIGIN + "/")
    assert "private connection info" not in str(err.value) and len(api.calls) == http.MAX_RETRIES + 1


async def test_origin_guard(api):
    for url in (
        "https://example.org/",
        ORIGIN.replace("https:", "http:"),
        ORIGIN + ":444/",
        ORIGIN.replace("//", "//user@"),
    ):
        with pytest.raises(http.ApiError):
            await http.fetch(url)
    assert not api.calls


@pytest.mark.parametrize("code", [302, 403, 404])
async def test_no_retry_or_redirect_on_permanent_error(api, code):
    api["/"] = lambda _: httpx.Response(code, headers={"Location": "https://example.org/"})
    with pytest.raises(http.ApiError) as err:
        await http.fetch(ORIGIN + "/")
    assert err.value.status == code and len(api.calls) == 1


@pytest.mark.parametrize("delay", ["120", "Tue, 01 Jan 2097 12:00:00 GMT"])
async def test_defer_long_retry_after(api, monkeypatch, delay):
    monkeypatch.setattr(http, "MAX_RETRY_WAIT", 0)
    api["/"] = lambda _: httpx.Response(429, headers={"Retry-After": delay})
    with pytest.raises(http.ApiError) as err:
        await http.fetch(ORIGIN + "/")
    assert err.value.status == 429 and len(api.calls) == 1


async def test_transient_error_then_cache(api):
    replies = iter([httpx.Response(503), httpx.Response(200, json={"items": [1]})])
    api["/"] = lambda _: next(replies)
    result = await http.fetch(ORIGIN + "/", {"page": 1})
    result["items"].clear()
    assert await http.fetch(ORIGIN + "/", {"page": 1}) == {"items": [1]}
    assert len(api.calls) == 2


async def test_body_limit(api, monkeypatch):
    monkeypatch.setattr(http, "MAX_BODY", 5)
    api["/"] = lambda _: httpx.Response(200, content=b"123456")
    with pytest.raises(http.ApiError, match="refused"):
        await http.fetch(ORIGIN + "/", html=True)
    assert len(api.calls) == 1


async def test_interrupted_stream(api):
    class InterruptedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise CurlTimeout("incomplete body")

    api["/"] = lambda _: httpx.Response(200, stream=InterruptedBody())
    with pytest.raises(http.ApiError, match="did not answer in time"):
        await http.fetch(ORIGIN + "/", html=True)
    assert len(api.calls) == http.MAX_RETRIES + 1
