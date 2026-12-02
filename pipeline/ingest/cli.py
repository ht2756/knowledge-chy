"""Typer CLI for Wave-01 ingestion, reconciliation, governance, and timeline query."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from .governor import govern_batch
from .loader import load_excel, preflight_excel
from .reconciler import reconcile_batch
from .timeline_query import query_timeline

app = typer.Typer(
    name="pipeline.ingest",
    help="Wave-01 Excel ingestion, building identity reconciliation, governance, and timeline CLI.",
    no_args_is_help=True,
)


@app.command("load")
def load_cmd(
    xlsx_path: Path = typer.Argument(..., help="Path to source Excel workbook (.xlsx)"),
    source: str = typer.Option("legacy", "--source", help="Source namespace (e.g. legacy)"),
    sheet: Optional[str] = typer.Option(None, "--sheet", help="Worksheet name override"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Run read-only Excel preflight without database writes"
    ),
    database_url: Optional[str] = typer.Option(None, "--database-url", help="Override DATABASE_URL"),
) -> None:
    """Preflight and idempotently load an Excel workbook into ``import_batch`` + ``raw_rows``."""
    try:
        if dry_run:
            pf = preflight_excel(xlsx_path, sheet_name=sheet)
            typer.echo(json.dumps({"dry_run": True, **pf.to_dict()}, ensure_ascii=False, indent=2))
            if pf.missing_required_headers:
                raise typer.Exit(code=1)
            return

        res = load_excel(
            xlsx_path,
            source_namespace=source,
            sheet_name=sheet,
            database_url=database_url,
        )
        typer.echo(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    except typer.Exit:
        raise
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("reconcile")
def reconcile_cmd(
    batch: int = typer.Option(..., "--batch", help="Target import_batch.batch_id"),
    chunk_size: int = typer.Option(500, "--chunk-size", help="Commit chunk size"),
    database_url: Optional[str] = typer.Option(None, "--database-url", help="Override DATABASE_URL"),
) -> None:
    """Run deterministic 4-step building identity reconciliation for a loaded batch."""
    try:
        res = reconcile_batch(batch, chunk_size=chunk_size, database_url=database_url)
        typer.echo(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("govern")
def govern_cmd(
    batch: int = typer.Option(..., "--batch", help="Target reconciled import_batch.batch_id"),
    publish_mode: Optional[str] = typer.Option(None, "--publish-mode", help="incremental or full (one source namespace)"),
    source_manifest: Optional[Path] = typer.Option(None, "--source-manifest", help="Independent reviewed JSON inventory of the resulting namespace"),
    mapping_version: str = typer.Option(
        "wave01-v1", "--mapping-version", help="Governance mapping version tag"
    ),
    allow_below_threshold: bool = typer.Option(
        False,
        "--allow-below-threshold",
        help="Trial mode: compute mapping stats without publishing or overwriting timeline",
    ),
    database_url: Optional[str] = typer.Option(None, "--database-url", help="Override DATABASE_URL"),
) -> None:
    """Seed standards, assign tracks, map grades, and atomically publish timeline."""
    try:
        res = govern_batch(
            batch,
            publish_mode=publish_mode,
            source_manifest=source_manifest,
            mapping_version=mapping_version,
            enforce_min_rate=not allow_below_threshold,
            database_url=database_url,
        )
        typer.echo(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("timeline")
def timeline_cmd(
    track: str = typer.Option(..., "--track", help="Track name (repair_fund / safety)"),
    org: Optional[str] = typer.Option(None, "--org", help="Caller org_code (required unless --audit-role)"),
    case_fixture: Optional[str] = typer.Option(
        None, "--case-fixture", help="Golden fixture ID (e.g. S0-外墙-001)"
    ),
    building_id: Optional[int] = typer.Option(None, "--building-id", help="Internal building_id"),
    audit_role: bool = typer.Option(
        False, "--audit-role", help="Explicit audit role allowed to view unassigned/cross-org records"
    ),
    database_url: Optional[str] = typer.Option(None, "--database-url", help="Override DATABASE_URL"),
) -> None:
    """Query published building track timeline with strict ``inspections.org_code`` isolation."""
    try:
        res = query_timeline(
            track=track,
            org_code=org,
            building_id=building_id,
            case_fixture=case_fixture,
            audit_role=audit_role,
            database_url=database_url,
        )
        typer.echo(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    except PermissionError as exc:
        typer.echo(f"PERMISSION DENIED: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def main() -> None:
    app()
