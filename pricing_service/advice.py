"""Optional background analysis, separate from deterministic pricing operations."""
import argparse
import http.client
import json
import os
import threading
from urllib.parse import urlsplit
from uuid import UUID


class PricingAnalysis:
    """One operation. Retain even an unavailable result for subsequent readers."""

    def __init__(self, request_id: UUID, tenant_id: UUID, pool_id: str, current_cents: int, utilization_bps: int):
        self._tenant = str(tenant_id)
        self._request = str(request_id)
        self._input = {"pool_id": pool_id, "current_cents": current_cents, "utilization_bps": utilization_bps}
        self._lock = threading.Lock()
        self._requested = False
        self._direction = None

    def direction(self) -> str | None:
        with self._lock:
            if not self._requested:
                self._requested = True
                try:
                    self._direction = self._fetch()
                except (OSError, ValueError, http.client.HTTPException):
                    self._direction = None
            return self._direction

    def _fetch(self):
        origin = urlsplit(os.getenv("PRICING_AI_SERVICE_URL", ""))
        token = os.getenv("PRICING_AI_SERVICE_TOKEN")
        if not token or not origin.hostname or origin.scheme not in ("http", "https"):
            return None
        transport = http.client.HTTPSConnection if origin.scheme == "https" else http.client.HTTPConnection
        conn = transport(origin.hostname, origin.port, timeout=5)
        body = {
            "request_id": self._request,
            "subject": {"tenant_id": self._tenant},
            "decision_class": "decision.pricing_advice",
            "input": self._input,
        }
        try:
            conn.request("POST", origin.path.rstrip("/") + "/internal/v1/decisions", json.dumps(body), {
                "Authorization": "Bearer " + token, "X-Tenant-ID": self._tenant, "Content-Type": "application/json",
            })
            response = conn.getresponse()
            if response.status != 200:
                return None
            raw = response.read(4097)
            if len(raw) > 4096:
                return None
            data = json.loads(raw)
        finally:
            conn.close()
        if not isinstance(data, dict) or data.get("request_id") != self._request:
            return None
        if data.get("status") != "suggested" or data.get("replayed") is not False:
            return None
        result = data.get("result")
        if isinstance(result, dict) and set(result) == {"direction"}:
            if result["direction"] in ("increase", "hold", "decrease"):
                return result["direction"]
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request_id", type=UUID)
    parser.add_argument("tenant_id", type=UUID)
    parser.add_argument("pool_id")
    parser.add_argument("current_cents", type=int)
    parser.add_argument("utilization_bps", type=int)
    analysis = PricingAnalysis(**vars(parser.parse_args()))
    print(json.dumps({"direction": analysis.direction()}))


if __name__ == "__main__":
    main()
