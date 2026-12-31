from __future__ import annotations

import argparse
from pathlib import Path
import sys
from collections.abc import Sequence

from app import __version__
from app.core.config_loader import config_for_settings, sanitize_providers
from app.core.errors import GrowthOSError
from app.db.bootstrap import init_db, migrate_db
from app.settings import get_settings


def _cmd_init_db(_: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        result = init_db(settings)
    except GrowthOSError as exc:
        print(f"Database initialization FAILED: {exc}", file=sys.stderr)
        return 1
    print("Database initialized")
    print(f"  database_url: {settings.safe_database_url()}")
    print(f"  schema_version: {result.schema_version}")
    state = "created" if result.campaign_created else "already exists"
    print(f"  default_campaign: {result.campaign_name} (id={result.campaign_id}, {state})")
    return 0


def _cmd_migrate(_: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        schema_version = migrate_db(settings)
    except GrowthOSError as exc:
        print(f"Migration FAILED: {exc}", file=sys.stderr)
        return 1
    print("Migrations complete")
    print(f"  database_url: {settings.safe_database_url()}")
    print(f"  schema_version: {schema_version}")
    return 0


def _cmd_seed_default_campaign(_: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        result = init_db(settings)
    except GrowthOSError as exc:
        print(f"Default campaign seed FAILED: {exc}", file=sys.stderr)
        return 1
    state = "created" if result.campaign_created else "already exists"
    print(f"Default campaign {state}: {result.campaign_name} (id={result.campaign_id})")
    print(f"  schema_version: {result.schema_version}")
    return 0


def _cmd_config_check(_: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        from app.research.scoring_config import load_scoring_rules

        config = config_for_settings(settings)
        rules = load_scoring_rules(settings)
    except GrowthOSError as exc:
        print(f"Configuration check FAILED: {exc}", file=sys.stderr)
        return 1

    providers = sanitize_providers(config.providers)
    print("Configuration check passed")
    print(f"  config_dir: {settings.resolved_config_dir}")
    print(f"  default_city: {config.cities.default_city}")
    print(f"  cities: {', '.join(city.key for city in config.cities.cities)}")
    print(f"  default_campaign_city: {config.campaign_defaults.city}")
    print(f"  target_industries: {', '.join(config.campaign_defaults.target_industries)}")
    print(f"  personas: {', '.join(config.personas.keys())}")
    print(f"  scoring_weights_total: {config.scoring.weights.total():g}")
    print(f"  scoring_rules_version: {rules.version}")
    print(
        "  offer: "
        f"{config.offer.meal_price_min_eur:.2f}-{config.offer.meal_price_max_eur:.2f} "
        f"{config.offer.currency}, {config.offer.weekly_menu_dishes} dishes"
    )
    print(f"  simulation_mode: {settings.simulation_mode}")
    print(f"  provider_mode: {providers['mode']} (configured: {providers['configured']})")
    return 0


def _cmd_research_delete_old_texts(args: argparse.Namespace) -> int:
    from app.research.config import load_research_config
    from app.research.process_lock import ProcessLock
    from app.research.store import ResearchStore, research_db_path

    settings = get_settings()
    path = research_db_path(settings)
    if not path.is_file():
        print(f"No research database at {path}")
        return 0
    try:
        days = args.days or load_research_config(settings).text_retention_days
        with ProcessLock(path), ResearchStore(path, live_db=settings.sqlite_path()) as store:
            count = store.delete_old_texts(days, dry_run=not args.yes)
    except GrowthOSError as exc:
        print(f"Deleting old texts FAILED: {exc}", file=sys.stderr)
        return 1
    if args.yes:
        print(f"Deleted {count} page texts last retrieved more than {days} days ago")
    else:
        print(f"{count} page texts were last retrieved more than {days} days ago. Nothing was deleted; add --yes to delete them")
    return 0


def _cmd_calculator_sync(_: argparse.Namespace) -> int:
    from app.db.session import create_engine_from_settings, create_session_factory
    from app.modules.lead_magnet.sync import store_from, sync_once

    settings = get_settings()
    try:
        store = store_from(settings)
    except GrowthOSError as exc:
        print(f"Fetching FAILED: {exc}", file=sys.stderr)
        return 1
    if store is None:
        print("Set CALCULATOR_SYNC_URL and CALCULATOR_SYNC_KEY first (Credentials Manager)", file=sys.stderr)
        return 1
    engine = create_engine_from_settings(settings)
    result = sync_once(create_session_factory(engine), store)
    engine.dispose()
    print(f"Imported {result.imported}, already known {result.repeated}, refused {result.refused}" + (f". {result.error}" if result.error else ""))
    return 1 if result.error or result.refused else 0


def _cmd_research_import_evidence(args: argparse.Namespace) -> int:
    from app.db.session import create_engine_from_settings, create_session_factory
    from app.research.manual_import import import_evidence

    engine = create_engine_from_settings(get_settings())
    try:
        with create_session_factory(engine)() as session:
            rows = import_evidence(session, args.file, apply=args.apply)
    except (OSError, ValueError, GrowthOSError) as exc:
        print(f"Import FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    for row in rows:
        print(f"line {row.line}: company {row.company_id} {row.field}: {row.result} ({row.detail})")
    if not args.apply:
        print("Nothing was written. Add --apply to import.")
    return 1 if any(row.result == "refused" for row in rows) else 0


def _cmd_research_import_sources(args: argparse.Namespace) -> int:
    from app.research.sourced_run import import_sources

    try:
        rows = import_sources(args.file, args.city)
    except (OSError, ValueError, GrowthOSError) as exc:
        print(f"Import FAILED: {exc}", file=sys.stderr)
        return 1
    for row in rows:
        print(f"line {row.line}: {row.company} {row.field}: {row.result} {row.detail}")
    print({result: sum(r.result == result for r in rows) for result in ("imported", "already there", "refused")})
    return 0


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _cmd_version(_: argparse.Namespace) -> int:
    print(f"Bella&Bona Growth OS {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Bella&Bona Growth OS CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    config_check = subparsers.add_parser("config-check", help="Validate YAML configuration files")
    config_check.set_defaults(func=_cmd_config_check)

    init_db_parser = subparsers.add_parser(
        "init-db", help="Create the schema and seed the default campaign (idempotent)"
    )
    init_db_parser.set_defaults(func=_cmd_init_db)

    migrate_parser = subparsers.add_parser("migrate", help="Apply pending schema migrations")
    migrate_parser.set_defaults(func=_cmd_migrate)

    seed_parser = subparsers.add_parser(
        "seed-default-campaign", help="Seed the default campaign from campaign_defaults.yaml"
    )
    seed_parser.set_defaults(func=_cmd_seed_default_campaign)

    delete_texts = subparsers.add_parser(
        "research-delete-old-texts", help="Delete old page texts from the research database; addresses, dates and quotations stay"
    )
    delete_texts.add_argument("--days", type=_positive_int, help="Age in days (default: text_retention_days in config/research.yaml)")
    delete_texts.add_argument("--yes", action="store_true", help="Delete them. Without it they are only counted")
    delete_texts.set_defaults(func=_cmd_research_delete_old_texts)

    calculator_sync = subparsers.add_parser("calculator-sync", help="Fetch the enquiries of the public calculator once")
    calculator_sync.set_defaults(func=_cmd_calculator_sync)

    import_rows = subparsers.add_parser("research-import-evidence", help="Import externally researched evidence from a CSV file")
    import_rows.add_argument("file", type=Path)
    import_rows.add_argument("--apply", action="store_true", help="Write the rows. Without it they are only checked")
    import_rows.set_defaults(func=_cmd_research_import_evidence)

    sources = subparsers.add_parser("research-import-sources", help="Import public statements; each quotation is checked against its page")
    sources.add_argument("file", type=Path)
    sources.add_argument("--city", required=True, help="City key of the campaign, as in the city configuration")
    sources.set_defaults(func=_cmd_research_import_sources)

    version = subparsers.add_parser("version", help="Print the application version")
    version.set_defaults(func=_cmd_version)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
