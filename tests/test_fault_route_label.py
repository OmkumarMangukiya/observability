"""Faulted responses must keep the real route label (M4.7)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from common.faults import clear_faults
from payments.main import app

client = TestClient(app)

PAYLOAD = {"order_id": "order-route", "amount": 1.0}
PROCESS_PATH = "/payments/process"


@pytest.fixture(autouse=True)
def _no_faults() -> Iterator[None]:
    """Every test starts and ends with no faults active."""
    clear_faults()
    yield
    clear_faults()


def _series_total(method: str, route: str, status: int) -> float:
    """Sum the request counter series that carry the given labels."""
    text = client.get("/metrics").text
    total = 0.0
    for line in text.splitlines():
        if (
            line.startswith("http_server_requests_total{")
            and f'http_request_method="{method}"' in line
            and f'http_route="{route}"' in line
            and f'http_response_status_code="{status}"' in line
        ):
            total += float(line.rsplit(" ", 1)[1])
    return total


def test_injected_500_carries_the_real_route_in_metrics() -> None:
    """An injected 500 on /payments/process is counted under that route."""
    client.post("/faults", json={"fault": "random_500s", "enabled": True, "params": {"rate": 1.0}})
    before = _series_total("POST", PROCESS_PATH, 500)

    for _ in range(3):
        assert client.post(PROCESS_PATH, json=PAYLOAD).status_code == 500

    assert _series_total("POST", PROCESS_PATH, 500) - before == 3


def test_injected_500_carries_the_real_route_in_the_log() -> None:
    """The request_completed line for an injected 500 names the real route."""
    client.post("/faults", json={"fault": "random_500s", "enabled": True, "params": {"rate": 1.0}})

    with capture_logs() as logs:
        response = client.post(PROCESS_PATH, json=PAYLOAD)

    assert response.status_code == 500
    completed = [entry for entry in logs if entry["event"] == "request_completed"]
    assert len(completed) == 1
    assert completed[0]["route"] == PROCESS_PATH


def test_injected_500_on_a_parameter_route_keeps_the_template() -> None:
    """A faulted /payments/{payment_id} request records the route template."""
    client.post("/faults", json={"fault": "bad_deploy", "enabled": True})
    before = _series_total("GET", "/payments/{payment_id}", 500)

    assert client.get("/payments/payment-1").status_code == 500

    assert _series_total("GET", "/payments/{payment_id}", 500) - before == 1


def test_truly_unmatched_path_still_records_unmatched() -> None:
    """A faulted path no route ever matches still lands under 'unmatched'."""
    client.post("/faults", json={"fault": "bad_deploy", "enabled": True})
    before = _series_total("GET", "unmatched", 500)

    assert client.get("/no/such/path").status_code == 500

    assert _series_total("GET", "unmatched", 500) - before == 1
