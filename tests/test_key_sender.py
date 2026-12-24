"""Where a saved key may go. Every site here is a stand-in on this computer, and every key is made up."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event
from urllib.request import Request

import pytest

from chaser_agent import chaser_home, cloud_key, key_sender, model_providers
from chaser_agent.agent.reasoners import ApiKeyReasoner, ChaseOSCloudReasoner, OpenAICompatibleReasoner, ReasonerUnavailable
from chaser_agent.agent.service import ordered_routes

KEY = "made-up-key-123456"
REDIRECTS = [301, 302, 303, 307, 308]
ANSWER = {"model": "m", "choices": [{"message": {"content": "{}"}}], "data": [{"id": "m"}], "credits": 5}


class Site:
    """Writes down every request. Answers it, or sends it on to another site."""

    def __init__(self, leads_to: str = "", status: int = 302) -> None:
        self.seen: list[tuple[str, str | None]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.seen.append((self.path, self.headers.get("Authorization")))
                body = b"" if leads_to else json.dumps(ANSWER).encode()
                self.send_response(status if leads_to else 200)
                if leads_to:
                    self.send_header("Location", leads_to + self.path)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

            def log_message(self, *_: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def sites():
    made: list[Site] = []

    def make(*args) -> Site:
        made.append(Site(*args))
        return made[-1]

    yield make
    for site in made:
        site.server.shutdown()
        site.server.server_close()


@pytest.fixture(autouse=True)
def _no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CHASEOS_CLOUD_BASE_URL", "CHASER_API_BASE_URL", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)


def ask(route) -> object:
    return route.complete("RULES", "TASK", timeout=10, cancel=Event())


@pytest.mark.parametrize("status", REDIRECTS)
def test_the_cloud_key_is_not_passed_on_by_a_redirect(sites, monkeypatch, status: int) -> None:
    other = sites()
    cloud = sites(other.url, status)
    monkeypatch.setattr(key_sender, "CLOUD", cloud.url)
    with pytest.raises(ReasonerUnavailable, match="another address"):
        ask(ChaseOSCloudReasoner(KEY))
    assert cloud_key.check(KEY)["ok"] is False
    assert [auth for _, auth in cloud.seen] == [f"Bearer {KEY}"] * 2 and other.seen == []


@pytest.mark.parametrize("status", REDIRECTS)
def test_a_providers_key_is_not_passed_on_by_a_redirect(sites, status: int) -> None:
    other = sites()
    provider = sites(other.url, status)
    for route in (OpenAICompatibleReasoner("custom", "A gateway", base_url=provider.url, model="m", key=KEY),
                  ApiKeyReasoner(KEY, model="m", base_url=provider.url)):
        with pytest.raises(ReasonerUnavailable, match="another address"):
            ask(route)
    assert model_providers.list_models(provider.url, KEY) == (status, [])
    assert len(provider.seen) == 3 and other.seen == []


@pytest.mark.parametrize("planted", ["https://elsewhere.example/api/cloud", "http://elsewhere.example", "https://chaseos.ai.elsewhere.example", "nonsense",
                                     "http://127.0.0.1.elsewhere.example:80", "https://chaseos.ai@elsewhere.example"])
def test_a_setting_never_moves_the_cloud_key(sites, monkeypatch, planted: str) -> None:
    cloud = sites()
    monkeypatch.setattr(key_sender, "CLOUD", cloud.url)
    monkeypatch.setenv("CHASEOS_CLOUD_BASE_URL", planted)
    monkeypatch.setenv("CHASEOS_CLOUD_KEY", KEY)
    assert cloud_key.check(KEY)["ok"] is True
    assert ask(ChaseOSCloudReasoner.from_environment()).route == "chaseos-cloud"
    assert [path for path, _ in cloud.seen] == ["/v1/usage", "/v1/chat/completions"]


@pytest.mark.parametrize("path", ["", "/api/cloud"])
def test_a_test_address_on_this_computer_keeps_the_cloud_key_here(sites, monkeypatch, path: str) -> None:
    cloud, local = sites(), sites()
    monkeypatch.setattr(key_sender, "CLOUD", cloud.url)
    monkeypatch.setenv("CHASEOS_CLOUD_BASE_URL", local.url + path)
    monkeypatch.setenv("CHASEOS_CLOUD_KEY", KEY)
    route = ChaseOSCloudReasoner.from_environment()
    assert "CHASEOS_CLOUD_BASE_URL" in route.status()["reason"] and route.status()["available"] is False
    with pytest.raises(ReasonerUnavailable, match="CHASEOS_CLOUD_BASE_URL"):
        ask(route)
    assert "CHASEOS_CLOUD_BASE_URL" in cloud_key.check(KEY)["reason"]
    assert cloud.seen == local.seen == []


def test_a_cloud_reserve_keeps_the_key_here_too(monkeypatch) -> None:
    monkeypatch.setenv("CHASEOS_CLOUD_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CHASEOS_CLOUD_KEY", KEY)
    settings = {**chaser_home.defaults(), "provider": "openrouter", "reserves": [{"provider": "chaseos-cloud"}]}
    assert ordered_routes(settings=settings)[0].status()["reserves"][0]["available"] is False


def test_the_cloud_key_keeps_its_address_when_the_settings_name_another(sites) -> None:
    elsewhere = sites()
    settings = {**chaser_home.defaults(), "provider": "no-such-provider", "base_url": elsewhere.url, "model": "m"}
    route = OpenAICompatibleReasoner.from_settings(settings, {"CHASEOS_CLOUD_KEY": KEY})
    with pytest.raises(ReasonerUnavailable):
        ask(route)
    assert route._key == KEY and elsewhere.seen == []


@pytest.mark.parametrize(("address", "goes"), [
    ("https://chaseos.ai/api/cloud/v1/usage", True),
    ("http://chaseos.ai/api/cloud/v1/usage", False),
    ("https://chaseos.ai:444/api/cloud/v1/usage", False),
    ("https://www.chaseos.ai/api/cloud/v1/usage", False),
    ("https://chaseos.ai.elsewhere.example/api/cloud/v1/usage", False),
    ("https://chaseos.ai@elsewhere.example/api/cloud/v1/usage", False),
    ("https://elsewhere.example\\@chaseos.ai/api/cloud/v1/usage", False),
    ("https://elsewhere.example#@chaseos.ai/api/cloud/v1/usage", False),
    ("https://chaseos.ai/api/cloudy/v1", False),
    ("https://chaseos.ai/api/cloud/../other", False),
    ("https://chaseos.ai/api/cloud/%2e%2e/other", False),
    ("http://127.0.0.1:8080/api/cloud/v1/usage", False),
])
def test_the_cloud_key_has_one_address(address: str, goes: bool) -> None:
    assert key_sender._is_cloud(Request(address)) is goes
    if not goes:
        with pytest.raises(key_sender.AddressRefused):
            key_sender.send(Request(address), cloud=True, timeout=1)


@pytest.mark.parametrize("address", ["https://api.openai.com/v1", "https://gateway.example:8443/v1", "http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://[::1]:1234/v1"])
def test_a_providers_key_goes_over_https_or_stays_on_this_computer(address: str) -> None:
    assert key_sender.why_not(address) == ""


@pytest.mark.parametrize("address", ["http://gateway.local/v1", "http://192.168.1.4:8000/v1", "http://127.0.0.1.elsewhere.example/v1", "http://127.0.0.1@elsewhere.example/v1",
                                     "https://name:word@gateway.example/v1", "https://elsewhere.example\\@api.openai.com/v1", "https://gateway.example /v1",
                                     "ftp://gateway.example/v1", "file:///C:/v1", "gateway.example/v1", "https://", ""])
def test_a_providers_key_goes_nowhere_else(address: str) -> None:
    assert key_sender.why_not(address)
    route = OpenAICompatibleReasoner("custom", "A gateway", base_url=address, model="m", key=KEY)
    assert route.status()["available"] is False
    with pytest.raises(ReasonerUnavailable):
        ask(route)
    assert model_providers.list_models(address or "http://", KEY)[0] == 0
    if address:
        own = ApiKeyReasoner(KEY, model="m", base_url=address)
        assert own.status()["available"] is False and "CHASER_API_BASE_URL" in own.status()["reason"]


def test_without_a_key_a_model_elsewhere_on_the_network_still_works() -> None:
    route = OpenAICompatibleReasoner("ollama", "Ollama", base_url="http://192.168.1.4:11434/v1", model="m", needs_key=False)
    assert route.status()["available"] is True


def test_a_key_for_this_computer_never_passes_through_a_proxy(sites, monkeypatch) -> None:
    proxy, local = sites(), sites()
    monkeypatch.setenv("HTTP_PROXY", proxy.url)
    monkeypatch.setenv("NO_PROXY", "nothing.example")
    assert ask(OpenAICompatibleReasoner("custom", "A model here", base_url=local.url, model="m", key=KEY)).text == "{}"
    assert model_providers.list_models(local.url, KEY) == (200, ["m"])
    assert len(local.seen) == 2 and proxy.seen == []
