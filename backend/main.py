
import sys

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8', errors='backslashreplace')

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import models.product  # noqa: F401
import models.auth  # noqa: F401
from database import Base, SessionLocal, engine
from routes.auth import auth_router
from routes.integrations import integration_router
from routes.lead_time import lead_time_router
from routes.analysis import analysis_router
from routes.database_transfer import database_transfer_router
from routes.sku_metadata import sku_metadata_router
from routes.products import process_extraction_queue_item, product_router
from services.auth_service import ensure_owner_user
from services.extraction_queue import (
    configure_extraction_processor,
    start_extraction_queue,
)
from services.extraction_scheduler import start_extraction_scheduler
from services.sku_metadata_seed import seed_sku_business_metadata

from services.backend_instance import PROJECT_ID, claim_database


def _ensure_sqlite_columns():
    if not str(engine.url).startswith("sqlite"):
        return

    with engine.begin() as connection:
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_quote_sku_captured ON lead_time_quotes(sku, captured_at, status)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_quote_sku_status_cep ON lead_time_quotes(sku, status, postal_code)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_quote_cep_uf ON lead_time_quotes(postal_code, uf)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_observation_offer_latest ON offer_observations(offer_key, observed_at DESC, id DESC)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_observation_sku_date ON offer_observations(sku, observed_at DESC, id DESC)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_source_offer_validation ON product_sources(sku, url, seller, validation_status)')
        for table, columns in {
            'auth_users': {'logistics_postal_code': "VARCHAR(8) NOT NULL DEFAULT '01001000'"},
            'extraction_jobs': {'owner_user_id': 'INTEGER', 'api_with_scraping': 'BOOLEAN NOT NULL DEFAULT 1', 'postal_codes_json':'TEXT', 'stores_json':'TEXT','sellers_json':'TEXT'},
            'extraction_job_items': {'plan_json':'TEXT', 'progress_json':'TEXT','results_json':'TEXT','waiting_stores_json':'TEXT','resume_stores_json':'TEXT', 'store_phase':"VARCHAR(20) NOT NULL DEFAULT 'legacy'"},
            'extraction_schedule': {'owner_user_id': 'INTEGER', 'execution_filters_json': 'TEXT'},
            'crawler_control': {'priority_json':'TEXT', 'api_with_scraping': 'BOOLEAN NOT NULL DEFAULT 1','precise_sku_workers':'INTEGER NOT NULL DEFAULT 8','quick_sku_workers':'INTEGER NOT NULL DEFAULT 4','quote_workers':'INTEGER NOT NULL DEFAULT 12','quick_timeout_seconds':'INTEGER NOT NULL DEFAULT 5','discovery_stores_per_round':'INTEGER NOT NULL DEFAULT 3'},
        }.items():
            existing = {row[1] for row in connection.exec_driver_sql(f'PRAGMA table_info({table})')}
            for column, definition in columns.items():
                if column not in existing:
                    connection.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
        control_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(crawler_control)")}
        if 'adaptive_parallelism' not in control_columns:
            connection.exec_driver_sql('ALTER TABLE crawler_control ADD COLUMN adaptive_parallelism BOOLEAN NOT NULL DEFAULT 1')
        if 'hardware_acceleration' not in control_columns:
            connection.exec_driver_sql('ALTER TABLE crawler_control ADD COLUMN hardware_acceleration BOOLEAN NOT NULL DEFAULT 0')
        if 'precise_parallel_pages' not in control_columns:
            connection.exec_driver_sql('ALTER TABLE crawler_control ADD COLUMN precise_parallel_pages BOOLEAN NOT NULL DEFAULT 0')
        if 'reuse_public_browser' not in control_columns:
            connection.exec_driver_sql('ALTER TABLE crawler_control ADD COLUMN reuse_public_browser BOOLEAN NOT NULL DEFAULT 1')
        if 'browser_failure_cooldown_seconds' not in control_columns:
            connection.exec_driver_sql('ALTER TABLE crawler_control ADD COLUMN browser_failure_cooldown_seconds INTEGER NOT NULL DEFAULT 30')
        if "playwright_product_fallback" not in control_columns:
            connection.exec_driver_sql(
                "ALTER TABLE crawler_control ADD COLUMN playwright_product_fallback BOOLEAN NOT NULL DEFAULT 1"
            )
        product_columns = {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(products)")
        }
        if "sku" not in product_columns:
            connection.exec_driver_sql("ALTER TABLE products ADD COLUMN sku VARCHAR")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_products_sku ON products (sku)"
            )

        price_columns = {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(price_history)")
        }
        if "source" not in price_columns:
            connection.exec_driver_sql("ALTER TABLE price_history ADD COLUMN source VARCHAR")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_price_history_source ON price_history (source)"
            )

        additive_columns = {
            "discovery_source": "VARCHAR",
            "cash_price": "FLOAT",
            "installment_price": "FLOAT",
            "installment_count": "INTEGER",
            "installment_value": "FLOAT",
            "payment_difference": "FLOAT",
            "shipping_cost": "FLOAT",
            "shipping_method": "VARCHAR",
            "delivery_min_days": "INTEGER",
            "delivery_max_days": "INTEGER",
            "delivery_days_type": "VARCHAR",
            "handling_min_days": "INTEGER",
            "handling_max_days": "INTEGER",
            "destination_zip": "VARCHAR",
            "availability": "VARCHAR",
            "fulfillment_type": "VARCHAR",
            "fulfilled_by": "VARCHAR",
            "fulfillment_evidence": "VARCHAR",
            "logistics_source": "VARCHAR",
            "logistics_captured_at": "DATETIME",
            "is_cached": "BOOLEAN NOT NULL DEFAULT 0",
        }
        for column_name, column_type in additive_columns.items():
            if column_name not in price_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE price_history ADD COLUMN {column_name} {column_type}"
                )

        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_price_history_discovery_source "
            "ON price_history (discovery_source)"
        )
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_price_latest_offer ON price_history(product_id, destination_zip, timestamp DESC, id DESC)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_price_product_latest ON price_history(product_id, timestamp DESC, id DESC)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_price_source_seller ON price_history(source, store)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_price_timestamp ON price_history(timestamp)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_price_url_latest ON price_history(url, timestamp DESC, id DESC)')

        known_sku_columns = {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(known_skus)")
        }
        known_sku_additive_columns = {
            "internal_code": "VARCHAR",
            "external_id": "VARCHAR",
            "reference_price": "FLOAT",
            "subfamily": "VARCHAR",
            "category": "VARCHAR",
            "cluster": "VARCHAR",
            "portfolio": "VARCHAR",
            "market_type": "VARCHAR",
            "updated_at": "DATETIME",
            "ean": "VARCHAR",
            "mpn": "VARCHAR",
            "model": "VARCHAR",
            "brand": "VARCHAR",
        }
        for column_name, column_type in known_sku_additive_columns.items():
            if column_name not in known_sku_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE known_skus ADD COLUMN {column_name} {column_type}"
                )
        for column_name in (
            "subfamily", "category", "cluster", "portfolio", "market_type", "ean", "mpn", "model", "brand"
        ):
            connection.exec_driver_sql(
                f"CREATE INDEX IF NOT EXISTS ix_known_skus_{column_name} "
                f"ON known_skus ({column_name})"
            )

        schedule_columns = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(extraction_schedule)"
            )
        }
        schedule_additive_columns = {
            "start_time": "VARCHAR NOT NULL DEFAULT '09:00'",
            "end_time": "VARCHAR NOT NULL DEFAULT '18:00'",
            "days": "VARCHAR NOT NULL DEFAULT '1'",
            "repeat_every_hours": "INTEGER NOT NULL DEFAULT 0",
            "force_refresh": "BOOLEAN NOT NULL DEFAULT 1",
            "only_stale": "BOOLEAN NOT NULL DEFAULT 0",
            "last_run_key": "VARCHAR",
            "last_run": "DATETIME",
        }
        for column_name, column_type in schedule_additive_columns.items():
            if column_name not in schedule_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE extraction_schedule ADD COLUMN {column_name} {column_type}"
                )
        connection.exec_driver_sql(
            "UPDATE extraction_schedule SET policy = 'custom' WHERE policy != 'custom'"
        )

        job_columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(extraction_jobs)")
        }
        if "mode" not in job_columns:
            connection.exec_driver_sql(
                "ALTER TABLE extraction_jobs ADD COLUMN mode VARCHAR(20) NOT NULL DEFAULT 'quick'"
            )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_extraction_jobs_mode ON extraction_jobs (mode)"
        )

        source_columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(product_sources)")
        }
        if "last_attempted_at" not in source_columns:
            connection.exec_driver_sql(
                "ALTER TABLE product_sources ADD COLUMN last_attempted_at DATETIME"
            )
        for column_name, column_type in {
            "listing_price": "FLOAT",
            "listing_name": "TEXT",
            "listing_method": "VARCHAR",
            "listing_seen_at": "DATETIME",
        }.items():
            if column_name not in source_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE product_sources ADD COLUMN {column_name} {column_type}"
                )

        cursor_columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(scrape_cursors)")
        }
        for column_name, column_type in {
            "initial_url": "TEXT",
            "last_attempted_at": "DATETIME",
            "last_checked_at": "DATETIME",
            "last_status": "VARCHAR",
            "failure_reason": "VARCHAR",
            "browser_attempted_at": "DATETIME",
            "browser_attempted_url": "TEXT",
            "visited_urls": "TEXT",
            "pages_completed": "INTEGER NOT NULL DEFAULT 0",
            "candidates_found": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if column_name not in cursor_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE scrape_cursors ADD COLUMN {column_name} {column_type}"
                )
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_cursor_sku_store_checked ON scrape_cursors(sku, store, last_checked_at)')
        connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_source_sku_store_attempted ON product_sources(sku, store, last_attempted_at)')

        auth_user_columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(auth_users)")
        }
        if "role" not in auth_user_columns:
            connection.exec_driver_sql(
                "ALTER TABLE auth_users ADD COLUMN role VARCHAR(20) NOT NULL DEFAULT 'viewer'"
            )
        if "avatar_data_url" not in auth_user_columns:
            connection.exec_driver_sql(
                "ALTER TABLE auth_users ADD COLUMN avatar_data_url TEXT"
            )
        connection.exec_driver_sql(
            "UPDATE auth_users SET role = CASE "
            "WHEN username = 'DEUSM2' OR is_owner = 1 THEN 'developer' "
            "WHEN is_admin = 1 THEN 'governor' "
            "ELSE 'viewer' END "
            "WHERE role IS NULL OR role = '' OR "
            "(role = 'viewer' AND (is_admin = 1 OR is_owner = 1))"
        )


def initialize_database():
    from services.availability_migration import ensure_nullable_price
    from services.price_observations import backfill_observations

    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE crawler_control ADD COLUMN IF NOT EXISTS hardware_acceleration BOOLEAN NOT NULL DEFAULT FALSE"
            )
            connection.exec_driver_sql(
                "ALTER TABLE crawler_control ADD COLUMN IF NOT EXISTS precise_parallel_pages BOOLEAN NOT NULL DEFAULT FALSE"
            )
            for table, column in (('extraction_schedule', 'execution_filters_json'), ('crawler_control', 'priority_json'), ('extraction_job_items', 'plan_json')):
                connection.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} TEXT')
    ensure_nullable_price(engine)
    with SessionLocal() as db:
        backfill_observations(db)
        seed_sku_business_metadata(db, create_missing=False)
        ensure_owner_user(db)


def validate_installation_database():
    try:
        lease = claim_database(engine)
    except BlockingIOError:
        with engine.connect() as db:
            db.exec_driver_sql("SELECT id FROM auth_users LIMIT 1")
        return
    try:
        initialize_database()
    finally:
        if lease:
            lease.close()

app = FastAPI(title="NeveTracker")

origins = [
    "https://hudok139.github.io",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    # iniciar.bat may move Vite to the next available loopback port.
    allow_origin_regex=r"http://(?:localhost|127\.0\.0\.1):(?:517[3-9]|51[89]\d|52[0-6]\d|527[0-3])",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

app.include_router(product_router, prefix="/products", tags=["Products"])
app.include_router(sku_metadata_router, prefix='/products/skus/metadata', tags=['Products'])
app.include_router(lead_time_router, prefix='/products/lead-time', tags=['Lead Time'])
app.include_router(analysis_router, prefix='/analysis', tags=['Analysis'])
app.include_router(database_transfer_router, prefix='/products/database', tags=['Database'])
app.include_router(auth_router, prefix="/auth", tags=["Auth"])
app.include_router(
    integration_router,
    prefix="/integrations",
    tags=["Integrations"],
)


@app.on_event("startup")
def start_background_services():
    # Workers are process-lifetime threads. Windows releases this file handle
    # even after a forced termination, allowing checkpoint recovery on restart.
    app.state.database_lease = claim_database(engine)
    initialize_database()
    from services.database_maintenance import start_database_maintenance
    start_database_maintenance(engine)
    configure_extraction_processor(process_extraction_queue_item)
    start_extraction_queue()
    start_extraction_scheduler()
    from services.lead_time_service import start_lead_time_worker
    start_lead_time_worker()


@app.get("/")
async def root():
    return {"status": "API Online", "project": PROJECT_ID}
