"""Scoped, optional timing for the benchmark process. Production paths are not patched at startup."""

from collections import Counter, defaultdict
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
from threading import Lock
from time import perf_counter, thread_time

current = ContextVar("bench_sku", default="")
start = {}
stages = defaultdict(Counter)
counts = defaultdict(Counter)
first = defaultdict(dict)
lock = Lock()


def record(key, seconds, count=1, sku=None):
    sku = current.get() if sku is None else sku
    with lock:
        stages[sku][key] += seconds
        counts[sku][key] += count


def milestone(key):
    sku = current.get()
    if sku in start:
        with lock:
            first[sku].setdefault(key, perf_counter() - start[sku])


def wrap(module, name, label):
    fn = getattr(module, name)

    @wraps(fn)
    def timed(*args, **kwargs):
        clock = perf_counter()
        cpu = thread_time()
        try:
            result = fn(*args, **kwargs)
            if label == "normalization" and result:
                milestone("valid_s")
            if label == "validation" and result:
                milestone("valid_s")
            return result
        finally:
            record(label, perf_counter() - clock)
            record(label + "_cpu", thread_time() - cpu)

    setattr(module, name, timed)


def install(engine):
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from services import (
        extraction_resources as resources,
        scraper_service,
        product_resolver,
    )
    from services import (
        precise_extraction as precise,
        structured_products,
        scrape_pagination,
    )
    from services import (
        quick_extraction as quick,
        offer_enrichment,
        vtex_public,
        multi_postal_extraction,
    )
    from services import marketplace_session, extraction_queue, playwright_fallback
    from routes import products
    from crawlers import paged_discovery, base
    import sys

    for module, name, label in [
        (scraper_service, "_save_result", "persist"),
        (scraper_service, "_normalize_result", "normalization"),
        (products, "_serialize_results", "serialize"),
        (precise, "_identity", "plan_identity"),
        (precise, "_source_batch", "plan_batch"),
        (precise, "_discover_store", "discover"),
        (precise, "_collect_sources", "collect"),
        (precise, "_valid_offer", "validation"),
        (precise, "_persist_observations", "write_batch"),
        (quick, "first_page", "listing"),
        (vtex_public, "catalog_offers", "catalog_validate"),
        (vtex_public, "simulate", "logistics"),
        (multi_postal_extraction, "collect_destinations", "destinations"),
        (product_resolver, "resolve_candidate", "identity"),
        (base, "parse_product_response", "html_parse"),
        (structured_products, "product_nodes", "graph"),
        (offer_enrichment, "_fetch_details_uncached", "enrich_detail"),
        (paged_discovery, "fetch_search_page", "page_fetch"),
        (scrape_pagination, "_seller_page_batch", "seller_pages"),
        (precise, "_html_and_parallel_api", "html_and_api"),
        (scrape_pagination, "_advance", "pagination"),
        (scrape_pagination, "enqueue_seller_offer_page", "seller_enqueue"),
        (extraction_queue, "_job_item_ids", "queue_plan"),
        (extraction_queue, "_begin_queue_write", "queue_writer_wait"),
        (marketplace_session, "render_page", "account_navigation"),
        (playwright_fallback, "collect_product_with_playwright", "browser_product"),
        (playwright_fallback, "collect_shipping_with_playwright", "browser_shipping"),
        (resources, "interruptible_sleep", "retry_sleep"),
    ]:
        old = getattr(module, name, None)
        if old is None:
            continue  # Archived versions may implement a stage elsewhere.
        wrap(module, name, label)
        new = getattr(module, name)
        # Modules can import the same callable by value.
        for m in list(sys.modules.values()):
            if (
                m
                and getattr(m, "__name__", "").startswith(
                    ("services.", "routes.", "crawlers.")
                )
                and vars(m).get(name) is old
            ):
                setattr(m, name, new)
    slot = resources.request_slot

    @contextmanager
    def traced_slot(key):
        t = perf_counter()
        with slot(key):
            record("slot_wait", perf_counter() - t)
            yield

    for m in list(sys.modules.values()):
        if (
            m
            and getattr(m, "__name__", "").startswith(
                ("services.", "routes.", "crawlers.")
            )
            and vars(m).get("request_slot") is slot
        ):
            setattr(m, "request_slot", traced_slot)

    @event.listens_for(engine, "before_cursor_execute")
    def before(conn, cur, sql, params, context, many):
        context._bench_started = perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn, cur, sql, params, context, many):
        op = sql.lstrip().split(None, 1)[0].upper()
        record("sql_" + op, perf_counter() - context._bench_started)

    @event.listens_for(Session, "after_flush")
    def prices(session, _):
        if any(
            type(row).__name__ in {"PriceHistory", "OfferObservation"}
            for row in session.new | session.dirty
        ):
            session.info["_bench_dirty"] = True

    @event.listens_for(Session, "after_commit")
    def visible(session):
        if not session.in_nested_transaction() and session.info.pop(
            "_bench_dirty", False
        ):
            milestone("committed_s")
