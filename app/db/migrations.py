from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import Column, Integer, MetaData, String, Table, inspect, select, text
from sqlalchemy.engine import Connection, Engine

from app.db.base import UTCDateTime, utc_now

SCHEMA_MIGRATIONS_TABLE = "schema_migrations"
CURRENT_SCHEMA_VERSION = 7

migration_metadata = MetaData()

schema_migrations_table = Table(
    SCHEMA_MIGRATIONS_TABLE,
    migration_metadata,
    Column("version", Integer, primary_key=True),
    Column("name", String(128), nullable=False),
    Column("applied_at", UTCDateTime, nullable=False),
)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[Connection], None]


def _apply_initial_schema(connection: Connection) -> None:
    from app.db import models  # noqa: F401
    from app.db.base import Base

    Base.metadata.create_all(bind=connection, checkfirst=True)


def _align_default_campaign_with_case_study(connection: Connection) -> None:
    """Additively append configured default industries/personas to the default campaign.

    Nothing is removed or reordered; campaigns that are not the default one are untouched.
    """
    import json

    from app.core.config_loader import load_config

    try:
        defaults = load_config().campaign_defaults
    except Exception:  # config unavailable: leave data alone, this step is optional
        return
    row = connection.execute(
        text("SELECT id, target_industries, persona_keys FROM campaigns WHERE is_default")
    ).all()
    for campaign_id, industries, personas in row:
        current_industries = json.loads(industries) if isinstance(industries, str) else list(industries or [])
        current_personas = json.loads(personas) if isinstance(personas, str) else list(personas or [])
        new_industries = current_industries + [k for k in defaults.target_industries if k not in current_industries]
        new_personas = current_personas + [k for k in defaults.persona_keys if k not in current_personas]
        if new_industries != current_industries or new_personas != current_personas:
            connection.execute(
                text("UPDATE campaigns SET target_industries = :i, persona_keys = :p WHERE id = :id"),
                {"i": json.dumps(new_industries), "p": json.dumps(new_personas), "id": campaign_id},
            )


_DISCOVERY_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "companies": (
        ("domain", "VARCHAR(255)"),
        ("business_category", "VARCHAR(200)"),
        ("group_key", "VARCHAR(300)"),
        ("discovery_source", "VARCHAR(60)"),
        ("discovered_at", "DATETIME"),
        ("discovery_status", "VARCHAR(20)"),
        ("exclusion_reason", "VARCHAR(200)"),
        ("research_status", "VARCHAR(30)"),
        ("employee_info", "VARCHAR(300)"),
        ("first_run_id", "INTEGER"),
        ("last_run_id", "INTEGER"),
    ),
    "company_locations": (
        ("distance_km", "FLOAT"),
        ("coordinate_quality", "VARCHAR(20)"),
        ("source_key", "VARCHAR(60)"),
    ),
}


_PHASE35_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "companies": (
        ("industry_confidence", "VARCHAR(10)"),
        ("industry_reason", "VARCHAR(300)"),
        ("industry_original", "VARCHAR(80)"),
        ("industry_manual", "BOOLEAN NOT NULL DEFAULT 0"),
        ("exclusion_category", "VARCHAR(40)"),
        ("status_reason", "VARCHAR(400)"),
        ("restored_manually", "BOOLEAN NOT NULL DEFAULT 0"),
    ),
    "company_locations": (
        ("location_confidence", "VARCHAR(20)"),
        ("location_note", "VARCHAR(200)"),
    ),
}


# CRM: the current status is the newest activity that carries one, separately for genuine and simulated entries.
_CRM_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "crm_activities": (
        ("crm_status", "VARCHAR(40)"),
        ("next_step", "VARCHAR(300)"),
        ("next_step_due_at", "DATETIME"),
        ("appointment_type", "VARCHAR(40)"),
        ("appointment_at", "DATETIME"),
        ("external_id", "VARCHAR(120)"),
    ),
    "follow_up_tasks": (("activity_id", "INTEGER REFERENCES crm_activities (id) ON DELETE SET NULL"),),
    "voice_call_sessions": (("recording_path", "VARCHAR(500)"), ("language", "VARCHAR(10)")),
    "inbound_leads": (
        ("company_id", "INTEGER REFERENCES companies (id) ON DELETE SET NULL"),
        ("external_id", "VARCHAR(120)"),
    ),
}


def _add_columns(connection: Connection, tables: dict[str, tuple[tuple[str, str], ...]]) -> None:
    inspector = inspect(connection)
    for table, columns in tables.items():
        existing = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl_type in columns:
            if name not in existing:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))


def _add_crm_schema(connection: Connection) -> None:
    """Phase 6: status, next step and appointment on activities, call recordings, and inbound leads tied to a company.

    Additive only: every column is new and empty, no row is changed.
    """
    _add_columns(connection, _CRM_COLUMNS)
    for unique, table, column in (
        ("", "crm_activities", "crm_status"),
        ("UNIQUE ", "crm_activities", "external_id"),
        ("", "follow_up_tasks", "activity_id"),
        ("", "inbound_leads", "company_id"),
        ("UNIQUE ", "inbound_leads", "external_id"),
    ):
        connection.execute(text(f"CREATE {unique}INDEX IF NOT EXISTS ix_{table}_{column} ON {table} ({column})"))


def _add_discovery_schema(connection: Connection) -> None:
    """Phase 3: discovery tables plus additive nullable columns on companies and locations."""
    from app.db import models  # noqa: F401
    from app.db.base import Base

    inspector = inspect(connection)
    for table, columns in _DISCOVERY_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl_type in columns:
            if name not in existing:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))
    Base.metadata.create_all(bind=connection, checkfirst=True)
    for index_name, table, column in (
        ("ix_companies_domain", "companies", "domain"),
        ("ix_companies_group_key", "companies", "group_key"),
        ("ix_companies_discovery_status", "companies", "discovery_status"),
    ):
        connection.execute(text(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table} ({column})"))


def _add_phase35_schema(connection: Connection) -> None:
    """Phase 3.5: classification provenance, location confidence and the per-run company ledger.

    Additive only. Existing rows keep their values; new columns start empty and are filled by the
    reclassification step (app.discovery.maintenance), never by deleting anything.
    """
    from app.db import models  # noqa: F401
    from app.db.base import Base

    inspector = inspect(connection)
    for table, columns in _PHASE35_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl_type in columns:
            if name not in existing:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))
    Base.metadata.create_all(bind=connection, checkfirst=True)
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_companies_exclusion_category ON companies (exclusion_category)"))


_CREATIVE_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "creative_briefs": (
        ("persona_key", "VARCHAR(80)"),
        ("angle_key", "VARCHAR(80)"),
        ("hook_key", "VARCHAR(80)"),
        ("format_key", "VARCHAR(60)"),
        ("batch_key", "VARCHAR(40)"),
    ),
    "creative_assets": (
        ("render_state", "VARCHAR(20)"),
        ("progress", "INTEGER"),
        ("error", "VARCHAR(500)"),
        ("copy_source", "VARCHAR(20)"),
        ("copy_note", "VARCHAR(500)"),
        ("files", "JSON"),
        ("check_status", "VARCHAR(20)"),
        ("check_report", "JSON"),
        ("impressions", "INTEGER"),
        ("clicks", "INTEGER"),
        ("leads", "INTEGER"),
        ("figures_simulated", "BOOLEAN NOT NULL DEFAULT 0"),
    ),
}


def _add_creative_studio_schema(connection: Connection) -> None:
    """Phase 7: brief keys, production state, check result and test figures. Additive only."""
    from sqlalchemy import inspect

    inspector = inspect(connection)
    for table, columns in _CREATIVE_COLUMNS.items():
        existing = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl_type in columns:
            if name not in existing:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))


def _add_content_language(connection: Connection) -> None:
    """The campaign decides which language new texts for customers start with. Existing campaigns are German."""
    from sqlalchemy import inspect

    if "content_language" not in {col["name"] for col in inspect(connection).get_columns("campaigns")}:
        connection.execute(text("ALTER TABLE campaigns ADD COLUMN content_language VARCHAR(5) NOT NULL DEFAULT 'de'"))


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="initial_schema", apply=_apply_initial_schema),
    Migration(version=2, name="case_study_default_alignment", apply=_align_default_campaign_with_case_study),
    Migration(version=3, name="discovery_engine", apply=_add_discovery_schema),
    Migration(version=4, name="discovery_data_integrity", apply=_add_phase35_schema),
    Migration(version=5, name="crm_workflow", apply=_add_crm_schema),
    Migration(version=6, name="creative_studio", apply=_add_creative_studio_schema),
    Migration(version=7, name="content_language", apply=_add_content_language),
)

if [migration.version for migration in MIGRATIONS] != list(range(1, len(MIGRATIONS) + 1)):
    raise RuntimeError("Migrations must be numbered consecutively starting at 1")
if MIGRATIONS[-1].version != CURRENT_SCHEMA_VERSION:
    raise RuntimeError(
        f"CURRENT_SCHEMA_VERSION ({CURRENT_SCHEMA_VERSION}) must match the latest migration "
        f"({MIGRATIONS[-1].version})"
    )


def ensure_migrations_table(engine: Engine) -> None:
    migration_metadata.create_all(bind=engine, checkfirst=True)


def get_applied_versions(engine: Engine) -> list[int]:
    ensure_migrations_table(engine)
    with engine.connect() as connection:
        rows = connection.execute(
            select(schema_migrations_table.c.version).order_by(schema_migrations_table.c.version)
        )
    return [int(row[0]) for row in rows]


def current_schema_version(engine: Engine) -> int:
    versions = get_applied_versions(engine)
    return max(versions) if versions else 0


def run_migrations(engine: Engine) -> int:
    from app.db.backup import backup_before_migration

    # Asked before the version table is created: a new, empty database needs no backup.
    holds_data = bool(inspect(engine).get_table_names())
    ensure_migrations_table(engine)
    applied = set(get_applied_versions(engine))
    if holds_data and any(migration.version not in applied for migration in MIGRATIONS):
        backup_before_migration(engine, max(applied, default=0))
    for migration in MIGRATIONS:
        if migration.version in applied:
            continue
        with engine.begin() as connection:
            migration.apply(connection)
            connection.execute(
                schema_migrations_table.insert().values(
                    version=migration.version,
                    name=migration.name,
                    applied_at=utc_now(),
                )
            )
    return current_schema_version(engine)
