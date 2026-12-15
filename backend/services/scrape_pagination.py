"""Persistent page cursors for HTML discovery in precise extraction."""

import json
import re
import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
from sqlalchemy.orm import object_session

from models.product import ProductSource, ScrapeCursor
from crawlers.paged_discovery import (
    STORE_HOSTS,
    valid_product_url,
    amazon_offer_url,
    fetch_amazon_offer_page,
    fetch_search_page,
    fetch_seller_offer_page,
    search_url,
)
from services.product_resolver import resolve_candidate
from services.browser_health import browser_available, record_browser_result
from services.extraction_resources import check_cancelled, request_slot, submit_in_context
from crawlers.indexed_discovery import SEARCH_ENGINES, fetch_indexed_page, indexed_search_url


OPERATIONAL_KINDS = frozenset({"search", "indexed_search", "seller_offers"})

REFRESH_AFTER = timedelta(hours=24)
FAILED_RETRY_AFTER = timedelta(minutes=30)
AMAZON_OFFER_PAGES_PER_RUN = 5
SELLER_OFFER_PAGES_PER_RUN = 4
BROWSER_ATTEMPTS_PER_RUN = 3
MULTI_SELLER_STORES = {"mercado_livre", "leroy_merlin", "magalu"}


def retire_redundant_seller_pages(db, sku):
    legacy = ScrapeCursor.kind.notin_(OPERATIONAL_KINDS) & ScrapeCursor.completed.is_(False)
    # A Shopee PDP belongs to one shop/item. Its sellers are discovered through
    # search pagination; the PDP is already collected as a ProductSource.
    # There is no second multi-seller page to crawl for that same listing.
    individual = ((ScrapeCursor.store == 'shopee') & (ScrapeCursor.kind == 'seller_offers')
                  & (ScrapeCursor.completed.is_(False) | ScrapeCursor.last_status.is_distinct_from('NOT_APPLICABLE')))
    # An UPDATE with zero affected rows still takes SQLite's single writer.
    # Most resumed SKUs have no retired pages to modify.
    for cursor in db.query(ScrapeCursor).filter(ScrapeCursor.sku == sku, legacy | individual):
        cursor.completed = True
        if cursor.kind not in OPERATIONAL_KINDS:
            cursor.last_status = 'AUDIT_ONLY'
            cursor.failure_reason = 'Registro de auditoria; não é uma página da fila.'
        else:
            cursor.last_status = 'NOT_APPLICABLE'
            cursor.failure_reason = 'Anúncio individual já tratado pela coleta de produto.'


def _page_batch(db, sku, store, kinds):
    # Reuse the same cursor across cards for one store/round. _advance still
    # commits its checkpoint before making each network request.
    with db.no_autoflush:
        rows = db.query(ScrapeCursor).filter(ScrapeCursor.sku == sku, ScrapeCursor.store == store,
                                             ScrapeCursor.kind.in_(kinds)).all()
    rows.extend(row for row in db.new if isinstance(row, ScrapeCursor)
                and row.sku == sku and row.store == store and row.kind in kinds)
    return {(row.kind, row.key): row for row in rows}


def _cursor(db, sku, store, kind, key, initial_url, batch=None):
    cursor = (batch.get((kind, key)) if batch is not None else
              db.query(ScrapeCursor).filter_by(sku=sku, store=store, kind=kind, key=key).first())
    if cursor is None:
        cursor = ScrapeCursor(
            sku=sku, store=store, kind=kind, key=key,
            initial_url=initial_url, next_url=initial_url,
            completed=False, updated_at=datetime.min, visited_urls="[]",
        )
        db.add(cursor)
        if batch is None:
            db.flush()
        else:
            batch[kind, key] = cursor
    elif not cursor.initial_url:
        cursor.initial_url = initial_url
    elif kind == 'search' and cursor.initial_url != initial_url:
        # Search routes evolve. A previous blocked route must not suppress a new
        # transport/parser for a full day or resume pagination on the old query.
        cursor.initial_url = initial_url
        cursor.next_url = initial_url
        cursor.completed = False
        cursor.visited_urls = '[]'
        cursor.last_status = None
        cursor.last_attempted_at = None
        cursor.last_checked_at = None
        cursor.browser_attempted_at = None
        cursor.browser_attempted_url = None
        cursor.failure_reason = None
    return cursor


def pagination_key(url):
    """Ignore tracking changes, while preserving real page/offset/seller tokens."""
    parsed=urlparse(str(url or ''))
    ignored={'fpig','form','ghsh','ghacc','ghpl','cvid'} if (parsed.hostname or '').endswith('bing.com') else set()
    query=sorted((key,value) for key,value in parse_qsl(parsed.query,keep_blank_values=True)
                 if key.lower() not in ignored and not key.lower().startswith('utm_'))
    return urlunparse(parsed._replace(path=parsed.path.rstrip('/') or '/',query=urlencode(query),fragment=''))


def _advance(cursor, initial_url, fetch, progress, *, pool=None, pending_reads=None, next_page=None):
    check_cancelled()
    now = datetime.utcnow()
    if getattr(cursor, 'kind', None) == 'search' and cursor.next_url:
        from crawlers.paged_discovery import preserve_search_scope
        if pagination_key(preserve_search_scope(initial_url, cursor.next_url)) != pagination_key(cursor.next_url):
            # Old checkpoints may already have escaped the search. Restart this
            # query so pages skipped by that historical bug are recovered too.
            cursor.next_url = initial_url
            cursor.completed = False
            cursor.visited_urls = '[]'
            cursor.last_status = None
            cursor.last_attempted_at = None
            cursor.browser_attempted_at = None
            cursor.browser_attempted_url = None
    collection_after = progress.get("collection_after")
    if not (cursor.completed and collection_after and getattr(cursor, 'last_checked_at', None)
            and cursor.last_checked_at >= collection_after):
        cursor.last_checked_at = now
    if cursor.completed:
        if cursor.updated_at and now - cursor.updated_at < REFRESH_AFTER:
            return []
        cursor.next_url = initial_url
        cursor.completed = False
        cursor.visited_urls = "[]"
    from services.marketplace_intervention import suspension as pending
    storefront = getattr(cursor, 'kind', None) != 'indexed_search'
    access = pending(getattr(cursor, 'store', None)) if storefront else None
    if access:
        cursor.last_status='ACCESS_REQUIRED';cursor.failure_reason=access['reason']
        return []
    current_url = cursor.next_url or initial_url
    if getattr(cursor, "kind", None) == "seller_offers" and not valid_product_url(current_url, cursor.store):
        if not valid_product_url(initial_url, cursor.store):
            cursor.completed = True
            cursor.updated_at = now
            cursor.last_status = "INVALID_MATCH"
            cursor.failure_reason = "A página de lojistas não pertence à loja solicitada."
            return []
        current_url = initial_url
        cursor.visited_urls = "[]"
    cursor.initial_url = getattr(cursor, "initial_url", None) or initial_url
    cursor.next_url = current_url
    failed_this_job = bool(
        collection_after and cursor.last_attempted_at and cursor.last_attempted_at >= collection_after
        and cursor.last_status not in {None, "OK", "OK_BROWSER"}
    )
    if failed_this_job and not browser_retry_due(cursor, now):
        return []
    if (
        cursor.last_status not in {None, "OK", "OK_BROWSER"}
        and cursor.browser_attempted_url == current_url
        and cursor.last_attempted_at
        and now - cursor.last_attempted_at < FAILED_RETRY_AFTER
        and not browser_retry_due(cursor, now)
    ):
        return []
    diagnostics = {"status": cursor.last_status, "reason": cursor.failure_reason} if failed_this_job else {}
    # Persist the checkpoint before network I/O. A newly flushed cursor used to
    # retain SQLite's write lock during navigation, blocking other collectors.
    session = object_session(cursor) if hasattr(cursor, "_sa_instance_state") else None
    cursor.last_attempted_at = now
    if session is not None:
        session.commit()
    # A next link published by the signed-in search already identifies the
    # working transport. Avoid downloading an empty public shell on each page.
    if (getattr(cursor, 'store', None) == 'shopee' and getattr(cursor, 'kind', None) == 'search'
            and cursor.last_status == 'OK_BROWSER' and current_url != initial_url
            and browser_available(current_url) and 'shopee' not in progress.get('browser_stores', ())
            and progress.get('browser_attempts', 0) < BROWSER_ATTEMPTS_PER_RUN):
        details = {}
        try:
            signed = fetch(current_url, diagnostics=details, use_browser=True)
        except Exception as exc:
            signed = ([], None, False)
            details.update(status='PARSER_ERROR', reason=str(exc))
        if signed[2] or details.get('status') != 'PARSER_ERROR':
            return _complete_page(cursor, initial_url, current_url, now, fetch, progress, storefront,
                                  signed, details, next_page, signed_read=True)
        # Only a parsing failure warrants the second transport. Never navigate
        # twice in the account for the same continuation in a single round.
        progress['browser_attempts'] = progress.get('browser_attempts', 0) + 1
        progress.setdefault('browser_stores', set()).add('shopee')
        cursor.browser_attempted_at, cursor.browser_attempted_url = now, current_url
        record_browser_result(current_url, 'PARSER_ERROR')
    def read(url, store):
        check_cancelled()
        details = {}
        try:
            # The other storefront transports already reserve capacity. ML's
            # public transport has its own session lock and also needs the global budget.
            if pool is not None and store == 'mercado_livre':
                with request_slot(store):
                    access = pending(store)
                    if access:
                        return ([], None, False), dict(status="ACCESS_REQUIRED", reason=access["reason"])
                    result = fetch(url, diagnostics=details)
            else:
                result = fetch(url, diagnostics=details)
        except Exception as exc:
            result = ([], None, False)
            details.update(status="PARSER_ERROR", reason=str(exc)[:300])
        return result, details

    if pool is not None and not failed_this_job:
        future = submit_in_context(pool, read, current_url, cursor.store)
        def finish():
            check_cancelled()
            result, details = future.result()
            return _complete_page(cursor, initial_url, current_url, now, fetch, progress, storefront, result, details, next_page)
        pending_reads.append(finish)
        return []
    result = ([], None, False)
    if not failed_this_job:
        result, diagnostics = read(current_url, cursor.store)
    return _complete_page(cursor, initial_url, current_url, now, fetch, progress, storefront, result, diagnostics, next_page)


def _complete_page(cursor, initial_url, current_url, now, fetch, progress, storefront, result, diagnostics, next_page=None, *, signed_read=False):
    from services.marketplace_intervention import defer_access, suspension
    items, next_url, success = result
    cursor.last_attempted_at = now
    used_browser = signed_read and success
    browser_checked = signed_read
    browser_site = cursor.store if storefront else ('external_index', cursor.store)
    if signed_read:
        progress['browser_attempts'] = progress.get('browser_attempts', 0) + 1
        progress.setdefault('browser_stores', set()).add(browser_site)
        cursor.browser_attempted_at, cursor.browser_attempted_url = now, current_url
        record_browser_result(current_url, 'OK' if success else diagnostics.get('status'))
    if not success and not signed_read and (
        (not storefront or not suspension(cursor.store)) and browser_available(current_url)
        and diagnostics.get("status") != "SEARCH_MISMATCH"
        and progress.get("browser_attempts", 0) < BROWSER_ATTEMPTS_PER_RUN
        and browser_site not in progress.get("browser_stores", set())
        and (
            cursor.browser_attempted_url != current_url
            or not cursor.browser_attempted_at
            or now - cursor.browser_attempted_at >= REFRESH_AFTER
            or browser_retry_due(cursor, now)
        )
    ):
        progress["browser_attempts"] = progress.get("browser_attempts", 0) + 1
        progress.setdefault("browser_stores", set()).add(browser_site)
        cursor.browser_attempted_at = now
        cursor.browser_attempted_url = current_url
        browser_diagnostics = {}
        browser_checked=True
        try:
            browser_items, browser_next, browser_success = fetch(
                current_url, diagnostics=browser_diagnostics, use_browser=True,
            )
        except Exception as exc:
            browser_items, browser_next, browser_success = [], None, False
            browser_diagnostics.update(status="PARSER_ERROR", reason=str(exc)[:300])
        if not storefront or cursor.store != "mercado_livre":
            record_browser_result(current_url, "OK" if browser_success else browser_diagnostics.get("status"))
        if browser_success:
            items, next_url, success = browser_items, browser_next, True
            diagnostics = browser_diagnostics
            used_browser = True
        else:
            if cursor.store in {'mercado_livre','shopee'} and browser_diagnostics.get('status'):
                diagnostics['status']=browser_diagnostics['status']
            diagnostics["reason"] = (
                f"{diagnostics.get('reason') or 'HTML indisponivel'}; "
                f"navegador: {browser_diagnostics.get('reason') or 'sem resultado'}"
            )
    if not success:
        cursor.last_status = diagnostics.get("status") or "PARSER_ERROR"
        cursor.failure_reason = str(diagnostics.get("reason") or "Pagina indisponivel")[:500]
        if storefront and cursor.store in {'mercado_livre','shopee'} and cursor.last_status in {'BLOCKED','LOGIN_REQUIRED','ACCESS_REQUIRED'} and browser_checked:
            from services.marketplace_intervention import require_access
            require_access(cursor.store,cursor.sku,cursor.failure_reason,current_url)
        elif storefront and cursor.last_status in {'BROWSER_BUSY','BROWSER_ERROR','TIMEOUT','RETRY_LATER','LOGIN_PENDING'}:
            defer_access(cursor.store,cursor.sku,cursor.failure_reason)
        return []
    if used_browser and storefront:
        from services.marketplace_intervention import record_transport_recovery
        record_transport_recovery(cursor.store)
    cursor.last_status = "OK_BROWSER" if used_browser else "OK"
    if next_url and next_page:
        next_url = next_page(items, next_url)
    if next_url and getattr(cursor, 'kind', None) == 'search':
        from crawlers.paged_discovery import preserve_search_scope
        next_url = preserve_search_scope(initial_url, next_url)
    cursor.failure_reason = None
    try:
        visited = set(json.loads(cursor.visited_urls or "[]"))
    except (TypeError, ValueError):
        visited = set()
    visited.add(current_url)
    if next_url and pagination_key(next_url) in {pagination_key(value) for value in visited}:
        next_url = None
    if items:
        identities=sorted({(pagination_key(item.get('url')),str(item.get('seller') or item.get('store') or ''))
                           for item in items if item.get('url')})
        if identities:
            fingerprint='page-sha256:'+hashlib.sha256(json.dumps(identities,ensure_ascii=False).encode()).hexdigest()
            if fingerprint in visited:next_url=None
            visited.add(fingerprint)
    cursor.visited_urls = json.dumps(sorted(visited))
    cursor.next_url = next_url or initial_url
    cursor.completed = not bool(next_url)
    cursor.updated_at = now
    cursor.pages_completed = (cursor.pages_completed or 0) + 1
    cursor.candidates_found = (cursor.candidates_found or 0) + len(items)
    progress["pages_advanced"] = progress.get("pages_advanced", 0) + 1
    if used_browser:
        for item in items:
            item["discovery_method"] = "browser_pages"
    return items


def _asin(url):
    match = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?]|$)", str(url or ""), re.I)
    return match.group(1).upper() if match else None


def enqueue_seller_offer_page(db, identity, store_key, candidate, batch=None, *, match=None):
    if store_key not in MULTI_SELLER_STORES or not (match or resolve_candidate(identity, candidate)).accepted:
        return None
    if not valid_product_url(candidate.get("url"), store_key):
        return None
    parsed = urlparse(candidate["url"])
    base_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))
    key = hashlib.sha256(base_url.encode("utf-8")).hexdigest()[:32]
    return _cursor(db, identity.sku, store_key, "seller_offers", key, base_url, batch)


def discover_html_pages(db, identity, store, timeout, progress=None):
    """Advance one search page per term and a few Amazon seller pages per run."""
    store_key = store["key"]
    if store_key not in STORE_HOSTS:
        return []

    progress = progress if progress is not None else {}
    candidates = []
    save_page = progress.get("save_page")
    batch = _page_batch(db, identity.sku, store_key, ("search", "seller_offers"))
    def accept_page(page_items):
        candidates.extend(page_items)
        if store_key == "amazon":
            for item in page_items:
                if _asin(item.get("url")) and resolve_candidate(identity, item).accepted:
                    asin = _asin(item["url"])
                    _cursor(db, identity.sku, "amazon", "seller_offers", asin, amazon_offer_url(asin), batch)
        elif store_key in MULTI_SELLER_STORES:
            for item in page_items:
                enqueue_seller_offer_page(db, identity, store_key, item, batch)
        if save_page and page_items:
            save_page(page_items)

    def fetch(url, **kwargs):
        return fetch_search_page(store_key, url, timeout, **kwargs)

    def following_page(term, items, following):
        from services.specialty_search_index import covered_description_page
        exact = batch.get(('search', identity.sku))
        if (term != identity.sku and exact and exact.completed and exact.last_status in {'OK', 'OK_BROWSER'}
                and (not progress.get('collection_after') or exact.last_attempted_at
                     and exact.last_attempted_at >= progress['collection_after'])
                and covered_description_page(store_key, identity, term, items, candidates, timeout)):
            return None
        return following

    terms = tuple(dict.fromkeys((identity.sku, *identity.search_terms)))[:3]
    search_cursors = [(term, search_url(store_key, term)) for term in terms]
    search_cursors = [(term, initial, _cursor(db, identity.sku, store_key, 'search', term, initial, batch))
                      for term, initial in search_cursors]
    if store_key == 'shopee':
        # One signed-in search tab serves these terms. Finish an already
        # started continuation before submitting another query to that tab.
        search_cursors.sort(key=lambda entry: not (
            not entry[2].completed and entry[2].last_status == 'OK_BROWSER'
            and entry[2].next_url != entry[1]
        ))
    width = min(len(terms), progress.get('seller_page_workers', 1))
    with ExitStack() as stack:
        pool = None
        if progress.get('parallel_pages') and width > 1 and store_key not in {'shopee', 'mercado_livre'}:
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=width, thread_name_prefix='public-search'))
        pending = []
        for term, initial, cursor in search_cursors:
            if store_key == 'shopee' and store_key in progress.get('browser_stores', ()):
                break
            # Failed cursors can run a browser recovery. Finish earlier terms
            # before applying its pagination or counting another browser attempt.
            if cursor.last_status not in {None, 'OK', 'OK_BROWSER'}:
                for finish in pending:
                    accept_page(finish())
                pending.clear()
            items = _advance(cursor, initial, fetch, progress, pool=pool, pending_reads=pending,
                             next_page=lambda rows, url, term=term: following_page(term, rows, url))
            if items:
                accept_page(items)
        # Persist in query order so the exact SKU remains the reference for
        # deciding whether a description has more useful pages.
        for finish in pending:
            accept_page(finish())

    if store_key == "amazon" or store_key in MULTI_SELLER_STORES:
        cutoff = datetime.utcnow() - REFRESH_AFTER
        due = [row for row in batch.values() if row.kind == "seller_offers"
               and (not row.completed or row.updated_at and row.updated_at < cutoff)]
        # New cursors come after existing IDs with the same attempt timestamp.
        due.sort(key=lambda row: (row.last_attempted_at or datetime.min, row.id is None, row.id or 0))
        width = progress.get("seller_page_workers", 1)
        base_limit = AMAZON_OFFER_PAGES_PER_RUN if store_key == "amazon" else SELLER_OFFER_PAGES_PER_RUN
        limit = base_limit * 4 if progress.get("parallel_pages") else base_limit
        pages = _seller_page_batch(due, limit)
        with ExitStack() as stack:
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=width)) if width > 1 and len(pages) > 1 else None
            # One additional public read per worker can wait in the executor
            # while the owner validates and commits the preceding page. Keep
            # the account-backed marketplace on its existing access boundary.
            window = 2 * width if pool and progress.get('parallel_pages') and store_key != 'mercado_livre' else width
            for offset in range(0, len(pages), window):
                pending_reads = []
                for cursor in pages[offset:offset + window]:
                    if store_key == "amazon":
                        initial = amazon_offer_url(cursor.key)
                        def fetch(url, asin=cursor.key, **kwargs):
                            return fetch_amazon_offer_page(asin, url, identity, timeout, **kwargs)
                    else:
                        initial = cursor.initial_url or cursor.next_url
                        def fetch(url, **kwargs):
                            return fetch_seller_offer_page(store_key, url, identity, timeout, **kwargs)
                    items = _advance(cursor, initial, fetch, progress, pool=pool, pending_reads=pending_reads)
                    candidates.extend(items)
                    if save_page and items:
                        save_page(items)
                # Only this thread owns the DB session and browser fallbacks.
                for finish in pending_reads:
                    items = finish()
                    candidates.extend(items)
                    if save_page and items:
                        save_page(items)

    return candidates


def discover_indexed_pages(db, identity, store, timeout, progress=None):
    """Advance each independent domain search; cursors resume beyond the first page."""
    progress = progress if progress is not None else {}
    items = []
    batch = _page_batch(db, identity.sku, store["key"], ("indexed_search",))
    # The manufacturer's code anchors this search. Marketplace cards are validated
    # separately, so kits and unrelated compatibility mentions cannot add offers.
    cursors = []
    for engine in SEARCH_ENGINES:
        initial = indexed_search_url(engine, store["key"], identity.sku)
        cursor = _cursor(db, identity.sku, store["key"], "indexed_search", engine, initial, batch)
        cursors.append((engine, initial, cursor))

    # Independent public search engines have separate host budgets. Fetch their
    # due HTTP pages together; only the caller may mutate cursors or run fallback.
    from services.extraction_resources import check_cancelled, submit_in_context
    from services.marketplace_intervention import suspension
    due = [(engine, cursor.next_url or initial) for engine, initial, cursor in cursors
           if not cursor.completed and cursor.last_status in {None, "OK", "OK_BROWSER"}]
    def fetch_http(engine, url):
        check_cancelled()
        diagnostics = {}
        result = fetch_indexed_page(engine, store["key"], url, timeout, diagnostics=diagnostics)
        return result, diagnostics

    with ExitStack() as stack:
        requests = {}
        if len(due) > 1 and not suspension(store["key"]):
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(due)))
            requests = {(engine, url): submit_in_context(pool, fetch_http, engine, url) for engine, url in due}
        for engine, initial, cursor in cursors:
            check_cancelled()
            def fetch(url, diagnostics, use_browser=False):
                future = requests.get((engine, url))
                if future is not None and not use_browser:
                    result, details = future.result()
                    diagnostics.update(details)
                    return result
                return fetch_indexed_page(engine, store["key"], url, timeout, diagnostics=diagnostics,
                                          **({"use_browser": True} if use_browser else {}))
            items.extend(_advance(cursor, initial, fetch, progress))
    return items


def _seller_page_batch(cursors, limit):
    now = datetime.utcnow()
    eligible = [cursor for cursor in cursors if (
        cursor.completed or cursor.last_attempted_at is None
        or cursor.last_status in {None, "OK", "OK_BROWSER"}
        or browser_retry_due(cursor, now)
    )]
    from services.mercado_livre_browser import public_http_available
    deferred = [cursor for cursor in eligible if getattr(cursor, 'store', None) == 'mercado_livre'
                and not public_http_available(cursor.next_url or cursor.initial_url)
                and not browser_available(cursor.next_url or cursor.initial_url)]
    # No network work can happen during the two confirmed login pauses. Record
    # the explicit limitation for every pending URL now, rather than spending
    # dozens of queue rounds cycling through groups of four inaccessible pages.
    deferred_ids = {id(cursor) for cursor in deferred}
    return [cursor for cursor in eligible if id(cursor) not in deferred_ids][:limit] + deferred


def browser_retry_due(cursor, now=None):
    if getattr(cursor, 'completed', False):
        return False
    now = now or datetime.utcnow()
    if getattr(cursor, "kind", None) is not None and cursor.kind not in OPERATIONAL_KINDS:
        return False
    if getattr(cursor, 'last_status', None) == 'SEARCH_MISMATCH':
        # _advance deliberately excludes these pages from browser recovery.
        # Classifying them as actionable creates a permanent no-op queue loop.
        return False
    if getattr(cursor, 'kind', None) == 'indexed_search':
        # A store-session validation cannot unlock Bing/DuckDuckGo. Their
        # failed HTTP cursors have no browser fallback and used to stay due
        # forever simply because browser_attempted_at was empty.
        return False
    from services.marketplace_intervention import suspension as pending,released_after
    if pending(getattr(cursor,'store',None)):return False
    if getattr(cursor,'store',None) in {'mercado_livre','shopee'} and not cursor.completed and cursor.last_status not in {None,'OK','OK_BROWSER'}:
        if released_after(cursor.store,cursor.last_attempted_at):return True
    if getattr(cursor,'store',None)=='shopee' and not cursor.completed:
        from services.marketplace_session import validated_after
        if validated_after('shopee',cursor.browser_attempted_at or cursor.last_attempted_at):return True
    if getattr(cursor, 'store', None) == 'mercado_livre' and not cursor.completed and cursor.last_status not in {None, 'OK', 'OK_BROWSER'}:
        from services.mercado_livre_session import validated_after
        if validated_after(cursor.browser_attempted_at or cursor.last_attempted_at):
            return True
    if not browser_available(cursor.next_url or getattr(cursor, "initial_url", None)):
        return False
    return bool(
        not cursor.completed
        and cursor.last_status not in {None, "OK", "OK_BROWSER"}
        and (
            cursor.browser_attempted_url != (cursor.next_url or getattr(cursor, "initial_url", None))
            or not cursor.browser_attempted_at
            or now - cursor.browser_attempted_at >= REFRESH_AFTER
        )
    )


def coverage_by_store(db, sku, stores, sellers=None):
    cursors, sources = coverage_rows(db, sku, stores, sellers)
    return summarize_store_coverage(stores, cursors, sources)


def coverage_rows(db, sku, stores, sellers=None):
    keys = [store["key"] for store in stores]
    if not keys:
        return [], []
    cursors = db.query(ScrapeCursor).filter(ScrapeCursor.sku == sku, ScrapeCursor.store.in_(keys),
                                            ScrapeCursor.kind.in_(OPERATIONAL_KINDS)).all()
    sources = db.query(ProductSource).filter(
        ProductSource.sku == sku, ProductSource.store.in_(keys), ProductSource.active.is_(True),
    ).all()
    if sellers:
        from services.seller_selection import seller_matches
        sources=[source for source in sources if seller_matches(sellers,source,source.store,allow_unknown=True)]
    return cursors, sources


def summarize_store_coverage(stores, cursors, sources):
    result = []
    for store in stores:
        key = store["key"]
        pages = [cursor for cursor in cursors if cursor.store == key]
        found = [source for source in sources if source.store == key]
        failed = [cursor for cursor in pages if not cursor.completed and cursor.last_status not in {None, "OK", "OK_BROWSER"}]
        failed_sources = [
            source for source in found
            if source.validation_status in {"blocked", "timeout", "parser_error"}
        ]
        limited_sources = [source for source in found if source.validation_status == 'partial']
        result.append({
            "store": key,
            "label": store["label"],
            "searches": sum(cursor.kind == "search" for cursor in pages),
            "indexed_searches": sum(cursor.kind == "indexed_search" for cursor in pages),
            "seller_pages": sum(cursor.kind == "seller_offers" for cursor in pages),
            "pages_completed": sum(cursor.pages_completed or 0 for cursor in pages),
            "candidates_found": sum(cursor.candidates_found or 0 for cursor in pages),
            "open_pages": sum(not cursor.completed for cursor in pages),
            "unattempted_pages": sum(not cursor.completed and cursor.last_attempted_at is None for cursor in pages),
            "failed_pages": len(failed),
            "browser_pending": sum(browser_retry_due(cursor) for cursor in pages),
            "browser_recovered": sum(cursor.last_status == "OK_BROWSER" for cursor in pages),
            "sources": len(found),
            "sellers": len({source.seller for source in found if source.seller}),
            "sources_without_identified_seller": sum(not source.seller for source in found),
            "failed_sources": len(failed_sources),
            "limited_sources": len(limited_sources),
            "failed_sources_without_price": sum(source.listing_price is None for source in failed_sources),
            "coverage_status": (
                "pending" if any(not cursor.completed and (cursor.last_attempted_at is None or cursor.last_status in {"OK", "OK_BROWSER"}) for cursor in pages)
                else "limited" if failed or failed_sources or limited_sources
                else "searched" if pages
                else "not_searched"
            ),
            "failures": [
                {"kind": cursor.kind, "status": cursor.last_status, "reason": cursor.failure_reason}
                for cursor in failed[:5]
            ],
            "source_failures": [
                {
                    "seller": source.seller,
                    "status": source.validation_status,
                    "reason": source.failure_reason,
                    "listing_price_available": source.listing_price is not None,
                }
                for source in failed_sources[:5]
            ],
            "limitations": [{"seller": source.seller, "reason": source.failure_reason} for source in limited_sources[:5]],
        })
    return result
