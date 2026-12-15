"""Replay real HTML in the Twisted reactor and its worker pool in separate processes."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import sys
from time import perf_counter, process_time
from types import SimpleNamespace
import psutil


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, choices=(0, 2, 4), required=True)
    args = p.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from crawlers.base import parse_product_response
    from crawlers.profiles import STORE_PROFILES, DEFAULT_PROFILE
    from services.product_resolver import ProductIdentity
    from scrapy.http import HtmlResponse
    from twisted.internet import reactor, threads, defer
    from twisted.internet.task import LoopingCall

    cases = []
    meta = {
        r["sku"]: r
        for r in json.loads((args.corpus / "materials.json").read_text(encoding="utf8"))
    }
    for ledger in sorted(args.corpus.glob("pdp-*.json")):
        store = ledger.stem[4:]
        if store in ("shopee", "mercado_livre"):
            continue
        urls = json.loads(
            (args.corpus / f"urls-{store}.json").read_text(encoding="utf8")
        )
        for sku, row in json.loads(ledger.read_text(encoding="utf8")).items():
            if row.get("status") == 200 and row.get("file") and sku in meta:
                source = SimpleNamespace(
                    **urls[sku], asin=None, item_id=None, external_product_id=None
                )
                m = meta[sku]
                ident = ProductIdentity(
                    sku,
                    m.get("ean"),
                    m.get("mpn"),
                    m.get("model") or sku,
                    m.get("brand"),
                    m.get("description"),
                )
                cases.append(
                    (
                        source,
                        ident,
                        gzip.decompress((args.corpus / row["file"]).read_bytes()),
                        store,
                    )
                )

    def parse(case):
        source, ident, body, store = case
        res = parse_product_response(
            HtmlResponse(url=source.url, body=body, encoding="utf8"),
            source,
            ident,
            STORE_PROFILES.get(store, DEFAULT_PROFILE),
        )
        offers = [
            {
                k: i.get(k)
                for k in (
                    "url",
                    "seller",
                    "price",
                    "cash_price",
                    "availability",
                    "installment_price",
                    "installment_count",
                    "delivery_max_days",
                )
            }
            for i in res.get("items") or ([res["item"]] if res.get("item") else [])
        ]
        return [store, ident.sku, res["status"], offers]

    ticks = []

    def tick():
        ticks.append(perf_counter())

    def start():
        begin = perf_counter()
        cpu = process_time()
        pulse = LoopingCall(tick)
        pulse.start(0.02)
        reactor.suggestThreadPoolSize(max(1, args.workers))

        # Each callback is eligible independently, as for already downloaded responses.
        def dispatch(case):
            if args.workers:
                return threads.deferToThread(parse, case)
            d = defer.Deferred()
            reactor.callLater(
                0, lambda: defer.maybeDeferred(parse, case).chainDeferred(d)
            )
            return d

        jobs = [dispatch(case) for case in cases]

        def finish(result):
            tick()
            pulse.stop()
            records = [v if ok else str(v.value) for ok, v in result]
            proc = psutil.Process().memory_info()
            args.out.write_text(
                json.dumps(
                    dict(
                        workers=args.workers,
                        pages=len(cases),
                        wall=perf_counter() - begin,
                        cpu=process_time() - cpu,
                        peak=getattr(proc, "peak_wset", proc.rss),
                        max_reactor_gap=max(
                            (b - a for a, b in zip(ticks, ticks[1:])), default=0
                        ),
                        failed=sum(not ok for ok, v in result),
                        sha256=hashlib.sha256(
                            json.dumps(records, sort_keys=True).encode()
                        ).hexdigest(),
                    )
                ),
                encoding="utf8",
            )
            reactor.stop()

        defer.DeferredList(jobs, consumeErrors=True).addCallback(finish)

    reactor.callWhenRunning(start)
    reactor.run()


if __name__ == "__main__":
    main()
