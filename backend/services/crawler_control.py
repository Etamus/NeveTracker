import json
from types import SimpleNamespace

from models.product import CrawlerControl


FIXED_SETTINGS = {
    "external_discovery_fallback": True,
    "playwright_product_fallback": True,
    "playwright_shipping_fallback": True,
    "reuse_public_browser": True,
    "adaptive_parallelism": True,
    "discovery_stores_per_round": 3,
}


def _get_stored_control(db):
    control = db.get(CrawlerControl, 1)
    if control is not None:
        return control
    # Independent SKU workers can reach a new or restored database together.
    # The losing initializer must keep the settings written by the winner.
    dialect = db.get_bind().dialect.name
    if dialect in {'sqlite', 'postgresql'}:
        if dialect == 'sqlite':
            from sqlalchemy.dialects.sqlite import insert
        else:
            from sqlalchemy.dialects.postgresql import insert
        db.execute(insert(CrawlerControl).values(id=1).on_conflict_do_nothing(index_elements=['id']))
    else:
        db.add(CrawlerControl(id=1))
    db.commit()
    return db.get(CrawlerControl, 1)


def get_control(db):
    from services.extraction_resources import configure

    # Older databases and imported backups may still contain custom values.
    control = SimpleNamespace(**{**serialize_control(_get_stored_control(db)), **FIXED_SETTINGS})
    configure(control)
    return control


def serialize_control(control):
    return {
        "default_mode": control.default_mode,
        **{"priority_skus": getattr(control, 'priority_skus', []),
           "priority_stores": getattr(control, 'priority_stores', []),
           **json.loads(getattr(control, 'priority_json', None) or "{}")},
        "external_discovery_fallback": control.external_discovery_fallback,
        "playwright_product_fallback": control.playwright_product_fallback,
        "playwright_shipping_fallback": control.playwright_shipping_fallback,
        "api_with_scraping": control.api_with_scraping,
        "concurrent_requests_per_domain": control.concurrent_requests_per_domain,
        "request_timeout_seconds": control.request_timeout_seconds,
        "precise_sku_workers": control.precise_sku_workers,
        "quick_sku_workers": control.quick_sku_workers,
        "quote_workers": control.quote_workers,
        "quick_timeout_seconds": control.quick_timeout_seconds,
        "discovery_stores_per_round": control.discovery_stores_per_round,
        "adaptive_parallelism": control.adaptive_parallelism,
        "hardware_acceleration": control.hardware_acceleration,
        "precise_parallel_pages": control.precise_parallel_pages,
        "reuse_public_browser": control.reuse_public_browser,
        "browser_failure_cooldown_seconds": control.browser_failure_cooldown_seconds,
        "updated_at": control.updated_at,
    }


def update_control(db, payload):
    control = _get_stored_control(db)
    values = payload.model_dump()
    control.priority_json = json.dumps({key: values.pop(key) for key in ("priority_skus", "priority_stores")})
    for field, value in {**values, **FIXED_SETTINGS}.items():
        setattr(control, field, value)
    db.commit()
    db.refresh(control)
    from services.extraction_resources import configure
    configure(control)
    return control
