"""Compare project versions on verified public catalogs, in a new SQLite DB on every invocation.

For precise catalog trials only the native discovery channel is enabled in the harness.
Replay inputs are immutable real responses. Missing captures fail rather than falling through to the internet.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import gzip
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter, process_time, sleep
from urllib.parse import urlsplit
import psutil
import extraction_trace as trace

ROOT = Path(__file__).resolve().parents[1]


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backend", type=Path, default=ROOT / "backend")
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--mode", choices=["precise", "quick"], required=True)
    p.add_argument("--transport", choices=["live", "replay"], default="replay")
    p.add_argument(
        "--json-parser", choices=["standard", "orjson", "msgspec"], default="standard"
    )
    p.add_argument(
        "--http-client", choices=["curl", "requests", "httpx"], default="curl"
    )
    p.add_argument("--count", type=int, default=16)
    p.add_argument("--cycles", type=int, default=2)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--parts-only", action="store_true")
    p.add_argument(
        "--materials",
        type=Path,
        help="Ordered registered cohort or independent reference",
    )
    p.add_argument("--postal-codes", nargs="+", default=[])
    p.add_argument("--latency", action="store_true")
    p.add_argument("--sku")
    p.add_argument("--profile", action="store_true")
    p.add_argument("--queue", action="store_true")
    p.add_argument("--parallel-pages", action="store_true")
    p.add_argument("--accelerate", action="store_true", help="Enable the existing hardware-aware worker policy in both comparison arms")
    return p.parse_args()


def run(args, temp):
    os.environ["DATABASE_URL"] = "sqlite:///" + (Path(temp) / "trial.db").as_posix()
    sys.path.insert(0, str(args.backend.resolve()))
    from database import engine, SessionLocal, Base
    from models.product import KnownSku, CrawlerControl
    from services import (
        vtex_public as vtex,
        precise_extraction as precise,
        quick_extraction as quick,
    )
    from routes import products
    from services import extraction_queue as queue
    from curl_cffi import CurlInfo
    from curl_cffi.requests import Session as CurlSession
    import socket

    if Path(engine.url.database).resolve() != (Path(temp) / "trial.db").resolve():
        raise RuntimeError("Banco não isolado")
    stages_by_sku = trace.stages
    ledger = {
        store: json.loads((args.corpus / (store + ".json")).read_text(encoding="utf8"))
        for store in ("consul", "brastemp")
    }
    timestamps = defaultdict(list)
    stops = set()
    guard = Lock()
    decode = json.loads
    if args.json_parser == "orjson":
        from orjson import loads as decode
    elif args.json_parser == "msgspec":
        from msgspec.json import decode

    class Reply:
        def __init__(self, store, sku):
            item = ledger[store].get(sku, {})
            self.status_code = item.get("status", 0)
            self.file = item.get("file")
            if args.latency:
                sleep(item.get("seconds", 0))

        def raise_for_status(self):
            if self.status_code != 200 or not self.file:
                raise RuntimeError(f"Captura não disponível ({self.status_code})")

        def json(self):
            return decode(gzip.decompress((args.corpus / self.file).read_bytes()))

    class Transport:
        def __init__(self, **unused):
            self.session = None
            if args.transport == "live":
                if args.http_client == "httpx":
                    import httpx

                    self.session = httpx.Client(follow_redirects=False)
                elif args.http_client == "requests":
                    from requests import Session

                    self.session = Session()
                else:
                    self.session = CurlSession(
                        curl_infos=[
                            CurlInfo.NAMELOOKUP_TIME,
                            CurlInfo.CONNECT_TIME,
                            CurlInfo.APPCONNECT_TIME,
                            CurlInfo.STARTTRANSFER_TIME,
                            CurlInfo.TOTAL_TIME,
                        ]
                    )

        def send(self, method, url, timeout, **kw):
            if args.http_client == "httpx":
                import httpx

                if isinstance(timeout, tuple):
                    timeout = httpx.Timeout(timeout[1], connect=timeout[0])
            else:
                kw["allow_redirects"] = False
            return self.session.request(method, url, timeout=timeout, **kw)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            if self.session:
                self.session.close()

        def get(self, url, params, timeout):
            host = urlsplit(url).hostname
            store = next(k for k in ledger if host == urlsplit(vtex.HOSTS[k]).hostname)
            if (
                not url.endswith("/api/catalog_system/pub/products/search")
                or params.get("_from") != 0
            ):
                raise ValueError("Fora do painel de primeira página")
            sku = params["ft"]
            if store in stops:
                raise RuntimeError("Acesso adiado após recusa")
            t = perf_counter()
            if self.session:
                try:
                    r = self.send("GET", url, params=params, timeout=timeout)
                except Exception as exc:
                    with guard:
                        timestamps[trace.current.get()].append(
                            [store, sku, type(exc).__name__, perf_counter() - t, []]
                        )
                    raise
                if r.status_code in {401, 403, 429, 503}:
                    stops.add(store)
                phases = (
                    [
                        float(r.infos.get(i) or 0)
                        for i in (
                            CurlInfo.NAMELOOKUP_TIME,
                            CurlInfo.CONNECT_TIME,
                            CurlInfo.APPCONNECT_TIME,
                            CurlInfo.STARTTRANSFER_TIME,
                            CurlInfo.TOTAL_TIME,
                        )
                    ]
                    if hasattr(r, "infos")
                    else []
                )
            else:
                r = Reply(store, sku)
                phases = []
            with guard:
                timestamps[trace.current.get()].append(
                    [store, sku, r.status_code, perf_counter() - t, phases]
                )
            return r

        def post(self, url, params, json, timeout):
            store = next(
                k
                for k in ledger
                if url == vtex.HOSTS[k] + "/api/checkout/pub/orderForms/simulation"
            )
            item = json["items"][0]
            key = "|".join(
                (
                    store,
                    str(item["id"]),
                    str(item["seller"]),
                    str(params["sc"]),
                    json["postalCode"],
                )
            )
            if store in stops:
                raise RuntimeError("Acesso adiado após recusa")
            t = perf_counter()
            if self.session:
                try:
                    r = self.send(
                        "POST", url, params=params, json=json, timeout=timeout
                    )
                except Exception as exc:
                    with guard:
                        timestamps[trace.current.get()].append(
                            [store, key, type(exc).__name__, perf_counter() - t, []]
                        )
                    raise
                if r.status_code in {401, 403, 429, 503}:
                    stops.add(store)
            else:
                r = Reply.__new__(Reply)
                r.file = "shipping-" + key.replace("|", "-") + ".gz"
                r.status_code = 200 if (args.corpus / r.file).is_file() else 0
            with guard:
                timestamps[trace.current.get()].append(
                    [store, key, r.status_code, perf_counter() - t, []]
                )
            return r

    # Use the product's per-thread session pooling policy for both variants.
    Transport.__module__ = "curl_cffi.benchmark"
    vtex.Session = Transport
    # Separate catalog-only measurements from unrestricted storefront discovery and logistics tests.
    precise.discover_html_pages = lambda *a, **kw: []
    precise.discover_indexed_pages = lambda *a, **kw: []
    precise._external_candidates = lambda *a, **kw: []
    precise.collect_product_with_playwright = lambda *a, **kw: {
        "status": "BROWSER_ERROR",
        "reason": "Fora do painel de catálogo",
    }
    precise.collect_shipping_with_playwright = lambda *a, **kw: {
        "_unsupported_shipping": True
    }
    if args.transport == "replay":
        if args.postal_codes:
            from services import delivery_destinations

            addresses = json.loads(
                (args.corpus / "destinations.json").read_text(encoding="utf8")
            )

            def registered_cep(cep):
                if cep not in addresses:
                    raise ValueError("CEP sem captura")
                return addresses[cep]

            delivery_destinations._resolve_cep_cached = registered_cep

        def forbid(*a, **kw):
            raise AssertionError("Rede não permitida no replay")

        socket.socket.connect = forbid
        socket.getaddrinfo = forbid
    cases = json.loads(
        (args.materials or args.corpus / "materials.json").read_text(encoding="utf8")
    )
    if args.parts_only:
        cases = [r for r in cases if r.get("cluster") == "PEÇAS+"]
    if args.sku:
        cases = [r for r in cases if r["sku"] == args.sku]
    cases = cases[: args.count]
    if not cases:
        raise ValueError("Painel vazio")
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as db:
        db.add_all(KnownSku(**r) for r in cases)
        db.add(
            CrawlerControl(
                id=1,
                **({"hardware_acceleration": True} if args.accelerate else {}),
                **({"precise_parallel_pages": True} if args.parallel_pages else {}),
                external_discovery_fallback=False,
                playwright_product_fallback=False,
                playwright_shipping_fallback=False,
            )
        )
    trace.install(engine)
    proc = psutil.Process()
    cycles = []

    def one(sku, submitted):
        token = trace.current.set(sku)
        t = perf_counter()
        trace.start[sku] = t
        trace.record("queue_wait", t - submitted)
        import cProfile
        from contextlib import nullcontext

        profile = cProfile.Profile() if args.profile else None
        try:
            with SessionLocal() as db, profile or nullcontext():
                if args.mode == "quick":
                    result = quick.run_quick_extraction(
                        sku,
                        db,
                        stores=list(ledger),
                        postal_code=next(iter(args.postal_codes), None),
                    )
                else:
                    result = precise.run_precise_extraction(
                        sku,
                        db,
                        stores=list(ledger),
                        postal_code=next(iter(args.postal_codes), None),
                    )
            offers = [
                tuple(
                    o.get(k)
                    for k in (
                        "source",
                        "store",
                        "url",
                        "current_price",
                        "availability",
                        "destination_zip",
                        "shipping_cost",
                        "delivery_max_days",
                        "installment_price",
                    )
                )
                for o in result.get("results", [])
                if not o.get("is_cached")
            ]
            return dict(
                sku=sku,
                seconds=perf_counter() - t,
                first=dict(trace.first[sku]),
                stages=dict(stages_by_sku[sku]),
                counts=dict(trace.counts[sku]),
                http=timestamps[sku],
                offers=sorted(set(offers), key=str),
                fresh=result.get("fresh_count"),
                issues=result.get("limitations") or [],
                coverage=result.get("coverage_by_store"),
            )
        except Exception as exc:
            return dict(
                sku=sku,
                seconds=perf_counter() - t,
                error=f"{type(exc).__name__}: {exc}",
                offers=[],
                http=timestamps[sku],
            )
        finally:
            trace.current.reset(token)
            if profile:
                profile.dump_stats(
                    str(args.out.with_suffix("")) + "-" + sku + ".pstats"
                )

    for cycle in range(args.cycles):
        trace.first.clear()
        trace.counts.clear()
        trace.stages.clear()
        timestamps.clear()
        t = perf_counter()
        cpu = process_time()
        if args.queue:
            # Real queue path measured separately; do not replace the app's claim and completion logic.
            # Keep one record across all slices of a SKU, including access waits.
            observations = defaultdict(set)
            duration = Counter()
            failures = defaultdict(list)

            def process(sku, options):
                entry = perf_counter()
                trace.start.setdefault(sku, entry)
                token = trace.current.set(sku)
                try:
                    result = products.process_extraction_queue_item(sku, options)
                    observations[sku].update(
                        tuple(
                            o.get(k)
                            for k in (
                                "source",
                                "store",
                                "url",
                                "current_price",
                                "availability",
                                "destination_zip",
                                "shipping_cost",
                                "delivery_max_days",
                                "installment_price",
                            )
                        )
                        for o in result.get("_offers", [])
                        if not o.get("is_cached")
                    )
                    if result.get("status") == "error":
                        failures[sku].append(result.get("message"))
                    return result
                except Exception as exc:
                    failures[sku].append(str(exc))
                    raise
                finally:
                    duration[sku] += perf_counter() - entry
                    trace.current.reset(token)

            trace.start.clear()
            queue.configure_extraction_processor(process)
            job = queue.enqueue_extraction_job(
                [r["sku"] for r in cases],
                mode=args.mode,
                stores=list(ledger),
                postal_codes=args.postal_codes,
            )
            job_id = job["id"] if isinstance(job, dict) else job[0]["id"]
            while True:
                if queue._next_job_id() != job_id:
                    raise RuntimeError(
                        "O agendador de teste não encontrou o trabalho na fila"
                    )
                state = queue._process_job_batch(job_id)
                if state in queue.TERMINAL_STATUSES:
                    break
                if state == "waiting_access":
                    break
            rows = [
                dict(
                    sku=s,
                    job=job_id,
                    status=state,
                    seconds=duration[s],
                    first=dict(trace.first[s]),
                    stages=dict(stages_by_sku[s]),
                    counts=dict(trace.counts[s]),
                    http=timestamps[s],
                    offers=sorted(observations[s], key=str),
                    issues=failures[s],
                )
                for s in (r["sku"] for r in cases)
            ]
        else:
            with ThreadPoolExecutor(args.workers) as pool:
                fs = [pool.submit(one, r["sku"], t) for r in cases]
                rows = [f.result() for f in fs]
        cycles.append(
            dict(
                cycle=cycle,
                wall=perf_counter() - t,
                cpu=process_time() - cpu,
                peak=proc.memory_info().peak_wset
                if os.name == "nt"
                else proc.memory_info().rss,
                rows=rows,
            )
        )
        args.out.write_text(
            json.dumps(
                dict(
                    mode=args.mode,
                    transport=args.transport,
                    workers=args.workers,
                    cycles=cycles,
                ),
                ensure_ascii=False,
                default=str,
            ),
            encoding="utf8",
        )
    engine.dispose()


if __name__ == "__main__":
    args = arguments()
    if args.out.exists():
        sys.exit("O arquivo de resultado já existe")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="nevetracker-bench-") as temp:
        with (
            args.out.with_suffix(".log").open("w", encoding="utf8") as log,
            redirect_stdout(log),
        ):
            run(args, temp)
