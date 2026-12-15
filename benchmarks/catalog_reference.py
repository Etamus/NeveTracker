"""Independent SKU reference based on exact variant RefId from public store catalogs.

Does not import the extractor. Family-only or compatible offers are outside the
labelled set. A matching price is checked separately from detecting the listing.
"""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def exact_labels(corpus, store, sku):
    path = corpus / f"{store}-{sku}.gz"
    if not path.exists():
        return {}
    labels = {}
    for product in json.loads(gzip.decompress(path.read_bytes())):
        for variant in product["items"]:
            refs = {
                r["Value"].upper()
                for r in variant.get("referenceId", [])
                if r.get("Key") == "RefId" and r.get("Value")
            }
            if sku.upper() not in refs:
                continue
            for seller in variant["sellers"]:
                info = seller.get("commertialOffer", {})
                available = info.get(
                    "IsAvailable", info.get("AvailableQuantity", 0) > 0
                )
                amount = info.get("Price") if available else None
                single = [
                    r.get("TotalValuePlusInterestRate") or r.get("Value")
                    for r in info.get("Installments", [])
                    if r.get("NumberOfInstallments") == 1
                ]
                amount = (
                    min((v for v in single if v and v > 0), default=amount)
                    if available
                    else None
                )
                # Compare the amount payable for the minimum sale, including
                # the unit multiplier explicitly published by the merchant.
                if amount is not None:
                    amount = round(amount * (variant.get("unitMultiplier") or 1), 2)
                labels[(store, str(variant["itemId"]), str(seller["sellerId"]))] = (
                    amount,
                    available,
                )
    return labels


def compare(corpus, trial):
    metrics = Counter()
    exceptions = []
    for row in trial["rows"]:
        expected = {}
        for store in ("consul", "brastemp"):
            expected.update(exact_labels(corpus, store, row["sku"]))
        got = {}
        for store, _, url, price, availability, *_ in row["offers"]:
            params = parse_qs(urlsplit(url).query)
            if "idsku" in params and "seller_id" in params:
                got[(store.lower(), params["idsku"][0], params["seller_id"][0])] = (
                    price,
                    availability == "in_stock",
                )
        matches = expected.keys() & got.keys()
        metrics.update(
            exact=len(expected),
            detected=len(matches),
            missing=len(expected) - len(matches),
            price_stock_correct=sum(expected[k] == got[k] for k in matches),
            outside_label=len(got.keys() - expected.keys()),
        )
        if expected.keys() - got.keys() or any(expected[k] != got[k] for k in matches):
            exceptions.append(
                dict(
                    sku=row["sku"],
                    missing=sorted(expected.keys() - got.keys()),
                    disagreements=[
                        (k, expected[k], got[k])
                        for k in matches
                        if expected[k] != got[k]
                    ],
                )
            )
    return dict(metrics=metrics, exceptions=exceptions)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    trials = json.loads(args.input.read_text(encoding="utf8"))["cycles"]
    args.out.write_text(
        json.dumps([compare(args.corpus, t) for t in trials], ensure_ascii=False),
        encoding="utf8",
    )
