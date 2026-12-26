"""In-memory stand-in for the TMS, for tests and local demos only."""
import json

import httpx


class FakeTMS:
    def __init__(self, ndrs=(), lose=0, unserviceable=("999999",)):
        self.ndrs = {n["awb"]: n for n in ndrs}
        self.lose, self.unserviceable = lose, unserviceable
        self.seen, self.writes = {}, []

    def __call__(self, req):
        path = req.url.path
        if req.method == "GET":
            if path.startswith("/v1/pincodes/"):
                return httpx.Response(200, json={"serviceable": path.split("/")[-1] not in self.unserviceable})
            awb = req.url.params.get("awb")
            found = [n for n in self.ndrs.values() if not awb or n["awb"] == awb]
            return httpx.Response(200, json={"data": found, "next_page": None})
        key = req.headers["Idempotency-Key"]
        if key not in self.seen:
            _, _, _, awb, action = path.split("/")
            self.writes.append((awb, action, json.loads(req.content)))
            self.seen[key] = {"ok": True}
        if self.lose:
            self.lose -= 1
            raise httpx.ReadTimeout("response lost", request=req)
        return httpx.Response(200, json=self.seen[key])


DEMO = [{"awb": f"DEMO{i}", "brand": "Plum", "reason_code": reason, "cod_amount": 499,
         "attempted_at": None, "customer": {"name": "Asha Rao", "phone": f"900000000{i}"},
         "address": {"line1": "1, Demo Street", "city": city, "pincode": "560038"}}
        for i, (reason, city) in enumerate([
            ("CUSTOMER_NOT_REACHABLE", "Delhi"), ("ADDRESS_ISSUE", "Bengaluru"), ("COD_NOT_READY", "Chennai"),
            ("CUSTOMER_REFUSED", "Pune"), ("FUTURE_DELIVERY_REQUESTED", "Lucknow")])]
