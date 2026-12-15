"""Capture standard VTEX checkout simulations and public CEP metadata for offline testing."""

import argparse
import gzip
import json
from pathlib import Path
from time import sleep
from urllib.parse import parse_qs, urlsplit
import requests

from capture_pecas import STORES, BLOCKS, write_json


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--count", type=int, default=16)
    p.add_argument("--ceps", nargs="+", default=["01001000", "30130003"])
    args = p.parse_args()
    if any(len(cep) != 8 or not cep.isdecimal() for cep in args.ceps):
        p.error("Use oito dígitos por CEP")
    records, addresses = {}, {}
    with requests.Session() as http:
        for cep in args.ceps:
            try:
                response = http.get(
                    f"https://viacep.com.br/ws/{cep}/json/",
                    timeout=(4, 8),
                    allow_redirects=False,
                )
                response.raise_for_status()
                val = response.json()
                if val.get("cep", "").replace("-", "") == cep:
                    addresses[cep] = {
                        "postal_code": cep,
                        "uf": val["uf"],
                        "city": val["localidade"],
                    }
            except (ValueError, KeyError, requests.RequestException):
                pass
        write_json(args.corpus / "destinations.json", addresses)
        cases = json.loads((args.corpus / "materials.json").read_text(encoding="utf8"))[
            : args.count
        ]
        for store, host in STORES.items():
            blocked = False
            for case in cases:
                file = args.corpus / f"{store}-{case['sku']}.gz"
                if not file.exists():
                    continue
                for product in json.loads(gzip.decompress(file.read_bytes())):
                    for item in product["items"]:
                        if case["sku"] not in [
                            ref.get("Value") for ref in item.get("referenceId", [])
                        ]:
                            continue
                        for seller in item["sellers"]:
                            if not seller.get("commertialOffer", {}).get("IsAvailable"):
                                continue
                            channel = (
                                parse_qs(
                                    urlsplit(seller.get("addToCartLink") or "").query
                                ).get("sc")
                                or ["1"]
                            )[0]
                            for cep in args.ceps:
                                keys = [
                                    store,
                                    str(item["itemId"]),
                                    str(seller["sellerId"]),
                                    channel,
                                    cep,
                                ]
                                key = "-".join(keys)
                                target = args.corpus / ("shipping-" + key + ".gz")
                                if target.exists() or key in records:
                                    continue
                                if blocked:
                                    records[key] = "deferred"
                                    continue
                                try:
                                    response = http.post(
                                        "https://"
                                        + host
                                        + "/api/checkout/pub/orderForms/simulation",
                                        params={"sc": channel},
                                        json={
                                            "items": [
                                                dict(
                                                    id=keys[1],
                                                    seller=keys[2],
                                                    quantity=1,
                                                )
                                            ],
                                            "postalCode": cep,
                                            "country": "BRA",
                                        },
                                        timeout=(4, 10),
                                        allow_redirects=False,
                                    )
                                    records[key] = response.status_code
                                    blocked = response.status_code in BLOCKS
                                    if response.status_code == 200 and isinstance(
                                        response.json(), dict
                                    ):
                                        target.write_bytes(
                                            gzip.compress(response.content)
                                        )
                                except (ValueError, requests.RequestException) as exc:
                                    records[key] = type(exc).__name__
                                sleep(0.15)
    write_json(args.corpus / "shipping-captures.json", records)
