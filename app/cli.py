from __future__ import annotations

import argparse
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
        config = config_for_settings(settings)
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
    print(
        "  offer: "
        f"{config.offer.meal_price_min_eur:.2f}-{config.offer.meal_price_max_eur:.2f} "
        f"{config.offer.currency}, {config.offer.weekly_menu_dishes} dishes"
    )
    print(f"  simulation_mode: {settings.simulation_mode}")
    print(f"  provider_mode: {providers['mode']} (configured: {providers['configured']})")
    return 0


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

    version = subparsers.add_parser("version", help="Print the application version")
    version.set_defaults(func=_cmd_version)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
