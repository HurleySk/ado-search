from __future__ import annotations

import asyncio
import re as re_module
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import click

from ado_search.config import default_config, load_config, save_config
from ado_search.db import Database
from ado_search.search import search, format_results


def _default_data_dir() -> Path:
    return Path.cwd() / ".ado-search"


class _Conn:
    """Resolved connection info from config."""
    __slots__ = ("cfg", "org", "project", "auth_method", "pat", "data_path")

    def __init__(self, cfg, org, project, auth_method, pat, data_path):
        self.cfg = cfg
        self.org = org
        self.project = project
        self.auth_method = auth_method
        self.pat = pat
        self.data_path = data_path


def _load_conn(data_dir: str | None, *, require_project: bool = True) -> _Conn:
    """Load config, resolve PAT, and return connection info.

    Exits with error if not initialized, or if a default project is required
    but the config only lists projects = ["*"].
    """
    from ado_search.projects import default_project

    data_path = Path(data_dir) if data_dir else _default_data_dir()
    config_path = data_path / "config.toml"

    if not config_path.exists():
        click.echo("Error: Not initialized. Run 'ado-search init' first.", err=True)
        raise SystemExit(1)

    cfg = load_config(config_path)
    org = cfg["organization"]["url"]
    try:
        project = default_project(cfg)
    except ValueError as e:
        if require_project:
            click.echo(f"Error: {e}", err=True)
            raise SystemExit(1)
        project = ""
    auth_method = cfg["auth"]["method"]

    pat = ""
    if auth_method == "pat":
        from ado_search.auth import get_pat
        pat = get_pat(cfg)

    return _Conn(cfg, org, project, auth_method, pat, data_path)


def _ensure_index(data_path: Path, db: Database, *, force: bool = False) -> None:
    """Rebuild DB index from JSONL if stale or missing."""
    db_path = data_path / "index.db"
    wi_jsonl = data_path / "work-items.jsonl"
    wiki_jsonl = data_path / "wiki-pages.jsonl"

    if not wi_jsonl.exists() and not wiki_jsonl.exists():
        return

    needs_reindex = force
    if not needs_reindex:
        db_mtime = db_path.stat().st_mtime
        for jsonl in [wi_jsonl, wiki_jsonl]:
            if jsonl.exists() and jsonl.stat().st_mtime > db_mtime:
                needs_reindex = True
                break

    if needs_reindex:
        db.reindex_from_jsonl(wi_jsonl, wiki_jsonl)


@contextmanager
def _open_db(data_path: Path):
    """Open and initialize the database, closing it on exit."""
    db = Database(data_path / "index.db")
    db.initialize()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def _conn_db(data_dir: str | None, *, require_project: bool = True):
    """Load connection, open DB, ensure index is current."""
    conn = _load_conn(data_dir, require_project=require_project)
    with _open_db(conn.data_path) as db:
        _ensure_index(conn.data_path, db)
        yield conn, db


@click.group()
@click.version_option(package_name="ado-search")
def main():
    """Sync and search Azure DevOps data for AI agents."""
    # Windows stdio defaults to cp1252; ADO content is not.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass


@main.command()
@click.option("--org", prompt="Organization URL", help="e.g. https://dev.azure.com/contoso")
@click.option("--project", prompt="Project name", help="Azure DevOps project name")
@click.option("--auth-method", type=click.Choice(["az-cli", "az-powershell", "pat"]),
              default="az-cli", help="Authentication method")
@click.option("--pat", default=None, help="Personal access token (or set ADO_PAT env var)")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
def init(org: str, project: str, auth_method: str, pat: str | None, data_dir: str | None):
    """Initialize ado-search configuration."""
    data_path = Path(data_dir) if data_dir else _default_data_dir()
    data_path.mkdir(parents=True, exist_ok=True)

    cfg = default_config()
    cfg["organization"]["url"] = org
    cfg["organization"]["project"] = project
    cfg["auth"]["method"] = auth_method
    if pat:
        cfg["auth"]["pat"] = pat

    config_path = data_path / "config.toml"
    save_config(cfg, config_path)

    with _open_db(data_path):
        pass

    click.echo(f"Initialized ado-search at {data_path}")
    click.echo(f"  Organization: {org}")
    click.echo(f"  Project: {project}")
    click.echo(f"  Auth method: {auth_method}")


@main.command()
@click.option("--data-dir", type=click.Path(exists=True), default=None)
@click.option("--dry-run", is_flag=True, help="Show what would be synced without writing")
@click.option("--include-attachments", is_flag=True, default=False,
              help="Download attachments (overrides config when set)")
@click.option("--full", is_flag=True, help="Ignore last_sync and re-fetch all items")
@click.option("--project", "only_projects", multiple=True,
              help="Sync only this project (repeatable; must be configured)")
def sync(data_dir: str | None, dry_run: bool, include_attachments: bool, full: bool,
         only_projects: tuple[str, ...]):
    """Sync work items and wiki pages from Azure DevOps."""
    from ado_search.projects import (
        ALL_PROJECTS, area_paths_for, configured_projects, expand_projects,
        fetch_remote_projects, record_watermark, same_project, watermark_for,
    )

    with _conn_db(data_dir, require_project=False) as (conn, db):
        sync_cfg = conn.cfg["sync"]
        effective_attachments = include_attachments or sync_cfg.get("include_attachments", False)

        projects = configured_projects(conn.cfg)
        if ALL_PROJECTS in projects:
            remote = asyncio.run(fetch_remote_projects(
                auth_method=conn.auth_method, org=conn.org, pat=conn.pat,
            ))
            projects = expand_projects(projects, remote)
        if only_projects:
            unknown = sorted(o for o in only_projects
                             if not any(same_project(o, p) for p in projects))
            if unknown:
                click.echo(f"Error: not a configured project: {', '.join(unknown)}", err=True)
                raise SystemExit(2)
            projects = [p for p in projects if any(same_project(p, o) for o in only_projects)]
        if not projects:
            click.echo("Error: no projects configured.", err=True)
            raise SystemExit(1)

        from ado_search.sync_workitems import sync_work_items
        from ado_search.sync_wiki import sync_wiki

        suffix = " (with attachments)" if effective_attachments else ""
        all_area_paths = sync_cfg.get("area_paths", [])
        failed: list[str] = []
        for project in projects:
            last_sync = "" if full else watermark_for(conn.cfg, project)
            area_paths = area_paths_for(all_area_paths, project)
            click.echo(f"Syncing work items for {project}...{suffix}")
            if all_area_paths and not area_paths:
                click.echo(f"  No configured area_paths under {project}; syncing all its areas")
            try:
                wi_stats = asyncio.run(sync_work_items(
                    org=conn.org, project=project,
                    auth_method=conn.auth_method, pat=conn.pat,
                    data_dir=conn.data_path,
                    work_item_types=sync_cfg.get("work_item_types", []),
                    area_paths=area_paths,
                    states=sync_cfg.get("states", []),
                    last_sync=last_sync,
                    max_concurrent=sync_cfg.get("performance", {}).get("max_concurrent", 5),
                    include_comments=sync_cfg.get("include_comments", False),
                    include_attachments=effective_attachments,
                    dry_run=dry_run,
                ))
            except Exception as e:
                click.echo(f"  Error syncing {project}: {e}", err=True)
                failed.append(project)
                continue
            click.echo(f"  Work items: {wi_stats['fetched']} synced, {wi_stats['errors']} errors")
            if not dry_run:
                record_watermark(conn.cfg, project, datetime.now(timezone.utc).strftime("%Y-%m-%d"))

        if conn.project and any(same_project(conn.project, p) for p in projects):
            click.echo("Syncing wiki pages...")
            try:
                wiki_stats = asyncio.run(sync_wiki(
                    org=conn.org, project=conn.project,
                    auth_method=conn.auth_method, pat=conn.pat,
                    data_dir=conn.data_path,
                    wiki_names=sync_cfg.get("wiki_names", []),
                    max_concurrent=sync_cfg.get("performance", {}).get("max_concurrent", 5),
                    dry_run=dry_run,
                ))
            except Exception as e:
                click.echo(f"  Error syncing wiki pages: {e}", err=True)
                failed.append("wiki")
            else:
                click.echo(f"  Wiki pages: {wiki_stats['fetched']} synced, {wiki_stats['errors']} errors")
        elif not conn.project:
            click.echo("Skipping wiki pages (no default project; set organization.project)")

        if not dry_run:
            wi_jsonl = conn.data_path / "work-items.jsonl"
            wiki_jsonl = conn.data_path / "wiki-pages.jsonl"
            db.reindex_from_jsonl(wi_jsonl, wiki_jsonl)
            save_config(conn.cfg, conn.data_path / "config.toml")

        if failed:
            click.echo(f"Sync finished with errors in: {', '.join(failed)}", err=True)
            raise SystemExit(1)
        if not dry_run:
            click.echo("Sync complete.")


@main.command("search")
@click.argument("query")
@click.option("--type", "type_filter", default=None, help="Filter by work item type")
@click.option("--state", "state_filter", default=None, help="Filter by state")
@click.option("--area", "area_filter", default=None, help="Filter by area path (prefix match)")
@click.option("--assigned-to", default=None, help="Filter by assignee email")
@click.option("--tag", "tag_filter", default=None, help="Filter by tag")
@click.option("--project", "project_filter", default=None, help="Filter by project")
@click.option("--limit", default=20, type=int, help="Max results (default 20)")
@click.option("--format", "fmt", type=click.Choice(["compact", "detail", "json", "paths"]),
              default="compact", help="Output format")
@click.option("--data-dir", type=click.Path(), default=None)
def search_cmd(query, type_filter, state_filter, area_filter, assigned_to, tag_filter,
               project_filter, limit, fmt, data_dir):
    """Search indexed Azure DevOps data."""
    data_path = Path(data_dir) if data_dir else _default_data_dir()

    wi_jsonl = data_path / "work-items.jsonl"
    wiki_jsonl = data_path / "wiki-pages.jsonl"
    if not wi_jsonl.exists() and not wiki_jsonl.exists():
        click.echo("Error: No data found. Run 'ado-search sync' first.", err=True)
        raise SystemExit(1)

    db_is_new = not (data_path / "index.db").exists()
    with _open_db(data_path) as db:
        _ensure_index(data_path, db, force=db_is_new)

        results = search(
            db, query, data_dir=data_path,
            type_filter=type_filter, state_filter=state_filter,
            area_filter=area_filter, assigned_to_filter=assigned_to,
            tag_filter=tag_filter, project_filter=project_filter, limit=limit,
        )

        if not results:
            click.echo(f'No results for "{query}"')
            return

        if fmt != "json":
            click.echo(f'Results for "{query}" ({len(results)} matches):')

        click.echo(format_results(results, fmt=fmt, data_dir=data_path))


VALID_GREP_FIELDS = [
    "title", "description", "acceptance_criteria", "dev_notes", "notes",
    "comments", "tags", "assigned_to", "area", "iteration", "state_history",
]


@main.command("grep")
@click.argument("pattern")
@click.option("--field", "-f", "fields", multiple=True,
              type=click.Choice(VALID_GREP_FIELDS, case_sensitive=False),
              help="Fields to search (repeatable, default: title,description,dev_notes,notes,comments)")
@click.option("--type", "-t", "type_filter", default=None, help="Filter by work item type")
@click.option("--state", "-s", "state_filter", default=None, help="Filter by state")
@click.option("--area", "-a", "area_filter", default=None, help="Filter by area path (prefix)")
@click.option("--assigned-to", default=None, help="Filter by assignee email")
@click.option("--tag", "tag_filter", default=None, help="Filter by tag")
@click.option("--project", "project_filter", default=None, help="Filter by project")
@click.option("--brief", "-b", is_flag=True, help="Show only item IDs and matched field names")
@click.option("--format", "fmt", type=click.Choice(["compact", "brief", "json"]),
              default=None, help="Output format (default: compact)")
@click.option("--ignore-case", "-i", is_flag=True, help="Case-insensitive matching")
@click.option("--context", "-C", "context_chars", type=int, default=60,
              help="Characters of context around each match (default: 60)")
@click.option("--limit", "-n", type=int, default=50, help="Max results (default: 50)")
@click.option("--data-dir", type=click.Path(), default=None)
def grep_cmd(pattern, fields, type_filter, state_filter, area_filter, assigned_to,
             tag_filter, project_filter, brief, fmt, ignore_case, context_chars, limit, data_dir):
    """Search work items with regex patterns across fields."""
    if brief and fmt is None:
        fmt = "brief"
    elif fmt is None:
        fmt = "compact"

    flags = re_module.IGNORECASE if ignore_case else 0
    try:
        compiled = re_module.compile(pattern, flags)
    except re_module.error as e:
        click.echo(f"Error: Invalid regex pattern: {e}", err=True)
        raise SystemExit(2)

    data_path = Path(data_dir) if data_dir else _default_data_dir()
    wi_jsonl = data_path / "work-items.jsonl"

    if not wi_jsonl.exists():
        click.echo("Error: No data found. Run 'ado-search sync' first.", err=True)
        raise SystemExit(2)

    candidate_ids = None
    has_filters = any([type_filter, state_filter, area_filter, assigned_to, tag_filter,
                       project_filter])
    if has_filters:
        db_is_new = not (data_path / "index.db").exists()
        with _open_db(data_path) as db:
            _ensure_index(data_path, db, force=db_is_new)
            candidate_ids = db.get_filtered_ids(
                type_filter=type_filter, state_filter=state_filter,
                area_filter=area_filter, assigned_to_filter=assigned_to,
                tag_filter=tag_filter, project_filter=project_filter,
            )
        if candidate_ids is not None and not candidate_ids:
            click.echo("No items match the specified filters.")
            raise SystemExit(1)

    from ado_search.grep import grep_work_items, format_grep_results

    results, warnings = grep_work_items(
        jsonl_path=wi_jsonl,
        pattern=compiled,
        fields=list(fields) if fields else None,
        candidate_ids=candidate_ids,
        context_chars=context_chars,
        limit=limit,
    )

    for w in warnings:
        click.echo(f"Warning: {w}", err=True)

    if not results:
        click.echo("No matches found.")
        raise SystemExit(1)

    click.echo(format_grep_results(results, fmt=fmt))


@main.command("children")
@click.argument("parent_id", type=int)
@click.option("--recursive", "-r", is_flag=True, help="Show all descendants, not just direct children")
@click.option("--type", "-t", "type_filter", default=None, help="Filter by work item type")
@click.option("--state", "-s", "state_filter", default=None, help="Filter by state")
@click.option("--format", "fmt", type=click.Choice(["compact", "tree", "json"]),
              default="compact", help="Output format")
@click.option("--include-closed-date", is_flag=True,
              help="Enrich output with closed date from state history")
@click.option("--data-dir", type=click.Path(), default=None)
def children_cmd(parent_id, recursive, type_filter, state_filter, fmt,
                 include_closed_date, data_dir):
    """List children of a work item by parent ID."""
    data_path = Path(data_dir) if data_dir else _default_data_dir()

    wi_jsonl = data_path / "work-items.jsonl"
    if not wi_jsonl.exists():
        click.echo("Error: No data found. Run 'ado-search sync' first.", err=True)
        raise SystemExit(1)

    db_is_new = not (data_path / "index.db").exists()
    with _open_db(data_path) as db:
        _ensure_index(data_path, db, force=db_is_new)

        parent = db.get_work_item(parent_id)
        if parent is None:
            click.echo(f"Error: Work item #{parent_id} not found in local data.", err=True)
            raise SystemExit(2)

        from ado_search.children import query_children, format_children

        items = query_children(
            db, parent_id,
            recursive=recursive,
            type_filter=type_filter,
            state_filter=state_filter,
            include_closed_date=include_closed_date,
        )

        if not items:
            click.echo(f"No children found for #{parent_id}.")
            raise SystemExit(1)

        if fmt != "json":
            mode = "descendants" if recursive else "children"
            click.echo(f"{len(items)} {mode} of #{parent_id} ({parent['type']}: {parent['title']}):")
            click.echo()

        click.echo(format_children(items, fmt=fmt, parent_id=parent_id))


@main.command()
@click.argument("item_id")
@click.option("--data-dir", type=click.Path(), default=None)
def show(item_id: str, data_dir: str | None):
    """Show full content of a work item or wiki page."""
    data_path = Path(data_dir) if data_dir else _default_data_dir()

    db_is_new = not (data_path / "index.db").exists()
    with _open_db(data_path) as db:
        _ensure_index(data_path, db, force=db_is_new)

        # Try as work item ID
        try:
            wi_id = int(item_id)
        except ValueError:
            wi_id = None

        if wi_id is not None:
            item = db.get_work_item(wi_id)
            if item:
                from ado_search.markdown import make_snippet, work_item_to_markdown
                meta = dict(item)
                meta["description_full"] = meta.pop("description", "")
                meta["description_snippet"] = make_snippet(meta["description_full"])
                # Load comments from JSONL (not stored in DB)
                comments = None
                attachments = None
                inline_images = None
                from ado_search.jsonl import read_jsonl_item
                wi_jsonl = data_path / "work-items.jsonl"
                if wi_jsonl.exists():
                    jsonl_item = read_jsonl_item(wi_jsonl, key="id", value=wi_id)
                    if jsonl_item:
                        if jsonl_item.get("comments"):
                            # Map from JSONL format to raw ADO format expected by markdown
                            comments = [
                                {"createdBy": {"displayName": c["author"]},
                                 "createdDate": c["date"],
                                 "text": c["text"]}
                                for c in jsonl_item["comments"]
                            ]
                        if jsonl_item.get("attachments"):
                            attachments = jsonl_item["attachments"]
                        if jsonl_item.get("inline_images"):
                            inline_images = jsonl_item["inline_images"]
                md = work_item_to_markdown(
                    {}, meta=meta, comments=comments,
                    attachments=attachments, inline_images=inline_images,
                )
                click.echo(md)
                return

        # Try as wiki path
        wiki_path = item_id if item_id.startswith("/") else f"/{item_id}"
        page = db.get_wiki_page(wiki_path)
        if page:
            from ado_search.markdown import wiki_page_to_markdown
            click.echo(wiki_page_to_markdown(page["title"], page["content"]))
            return

        click.echo(f"Error: Item '{item_id}' not found.", err=True)
        raise SystemExit(1)


@main.command()
@click.argument("ids", nargs=-1, type=int, required=True)
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without writing")
@click.option("--include-attachments", is_flag=True, default=False,
              help="Download attachments (overrides config when set)")
@click.option("--include-comments", is_flag=True, default=False,
              help="Fetch comments (overrides config when set)")
def fetch(ids: tuple[int, ...], data_dir: str | None, dry_run: bool,
          include_attachments: bool, include_comments: bool):
    """Fetch specific work items by ID and add to local store."""
    with _conn_db(data_dir) as (conn, db):
        sync_cfg = conn.cfg["sync"]
        effective_attachments = include_attachments or sync_cfg.get("include_attachments", False)
        effective_comments = include_comments or sync_cfg.get("include_comments", False)
        if effective_attachments:
            effective_comments = True

        from ado_search.sync_workitems import fetch_specific_work_items

        suffixes = []
        if effective_attachments:
            suffixes.append("attachments")
        if effective_comments:
            suffixes.append("comments")
        suffix = f" (with {', '.join(suffixes)})" if suffixes else ""
        click.echo(f"Fetching {len(ids)} work item(s): {list(ids)}{suffix}")
        stats = asyncio.run(fetch_specific_work_items(
            item_ids=list(ids),
            org=conn.org,
            project=conn.project,
            auth_method=conn.auth_method,
            pat=conn.pat,
            data_dir=conn.data_path,
            max_concurrent=sync_cfg.get("performance", {}).get("max_concurrent", 5),
            dry_run=dry_run,
            include_comments=effective_comments,
            include_attachments=effective_attachments,
        ))

        if not dry_run:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(f"Fetched {stats['fetched']} work item(s), {stats['errors']} error(s).")


@main.command()
@click.option("--type", "work_item_type", required=True, help="Work item type (Bug, User Story, etc.)")
@click.option("--title", required=True, help="Work item title")
@click.option("--description", default=None, help="Description (HTML or @file.html)")
@click.option("--acceptance-criteria", default=None, help="Acceptance criteria (HTML or @file.html)")
@click.option("--state", default=None, help="Initial state")
@click.option("--reason", default=None, help="Resolved/closed reason (e.g., Duplicate, Fixed)")
@click.option("--area", default=None, help="Area path")
@click.option("--iteration", default=None, help="Iteration path")
@click.option("--assigned-to", default=None, help="Assignee email or display name")
@click.option("--tags", default=None, help="Tags (semicolon-separated)")
@click.option("--priority", type=click.IntRange(1, 4), default=None, help="Priority (1-4)")
@click.option("--story-points", type=float, default=None, help="Story points / effort")
@click.option("--field", "extra_fields", multiple=True,
              help="Additional field as Key=Value (repeatable)")
@click.option("--parent", type=int, default=None,
              help="Parent work item ID (creates hierarchy link)")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without creating")
@click.option("--no-mentions", is_flag=True,
              help="Leave #ID as plain text (no work item mention or link)")
@click.option("--strict-mentions", is_flag=True,
              help="Abort without writing if any #ID names no work item")
def create(work_item_type, title, description, acceptance_criteria, state, reason,
           area, iteration, assigned_to, tags, priority, story_points, extra_fields,
           parent, data_dir, dry_run, no_mentions, strict_mentions):
    """Create a new work item in Azure DevOps.

    #ID in an HTML field (description, acceptance criteria, any HTML --field)
    becomes a work item mention and adds a Related link to that item, as in
    the web UI. Write &#35; for a literal #.
    """
    from ado_search.write_workitems import create_work_item, resolve_fields, resolve_value

    description = resolve_value(description)
    acceptance_criteria = resolve_value(acceptance_criteria)

    field_values = resolve_fields(
        description=description, acceptance_criteria=acceptance_criteria,
        state=state, reason=reason, area=area, iteration=iteration,
        assigned_to=assigned_to, tags=tags, priority=priority,
        story_points=story_points, extra_fields=extra_fields,
    )

    with _conn_db(data_dir) as (conn, db):
        record = asyncio.run(create_work_item(
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            work_item_type=work_item_type, title=title,
            field_values=field_values, parent=parent,
            resolve_mentions_flag=not no_mentions,
            strict_mentions=strict_mentions,
            dry_run=dry_run,
        ))

        if not dry_run and record:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(
                f"Created work item #{record['id']}: {record.get('title', title)} "
                f"({record.get('type', work_item_type)}, {record.get('state', 'New')})"
            )


@main.command()
@click.argument("work_item_id", type=int)
@click.option("--title", default=None, help="New title")
@click.option("--state", default=None, help="New state")
@click.option("--reason", default=None, help="Resolved/closed reason (e.g., Duplicate, Fixed)")
@click.option("--description", default=None, help="New description (HTML or @file.html)")
@click.option("--acceptance-criteria", default=None, help="New acceptance criteria (HTML or @file.html)")
@click.option("--area", default=None, help="New area path")
@click.option("--iteration", default=None, help="New iteration path")
@click.option("--assigned-to", default=None, help="New assignee")
@click.option("--tags", default=None, help="New tags (semicolon-separated)")
@click.option("--priority", type=int, default=None, help="New priority (1-4)")
@click.option("--story-points", type=float, default=None, help="New story points")
@click.option("--field", "extra_fields", multiple=True,
              help="Additional field as Key=Value (repeatable)")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without updating")
@click.option("--no-mentions", is_flag=True,
              help="Leave #ID as plain text (no work item mention or link)")
@click.option("--strict-mentions", is_flag=True,
              help="Abort without writing if any #ID names no work item")
def update(work_item_id, title, state, reason, description, acceptance_criteria, area,
           iteration, assigned_to, tags, priority, story_points, extra_fields,
           data_dir, dry_run, no_mentions, strict_mentions):
    """Update an existing work item in Azure DevOps.

    #ID in an HTML field links as in create.
    """
    from ado_search.write_workitems import resolve_fields, resolve_value, update_work_item

    description = resolve_value(description)
    acceptance_criteria = resolve_value(acceptance_criteria)

    field_values = resolve_fields(
        title=title, description=description, acceptance_criteria=acceptance_criteria,
        state=state, reason=reason, area=area, iteration=iteration,
        assigned_to=assigned_to, tags=tags, priority=priority,
        story_points=story_points, extra_fields=extra_fields,
    )

    if not field_values:
        click.echo("Error: No fields to update. Provide at least one option.", err=True)
        raise SystemExit(1)

    with _conn_db(data_dir) as (conn, db):
        record = asyncio.run(update_work_item(
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            work_item_id=work_item_id,
            field_values=field_values,
            resolve_mentions_flag=not no_mentions,
            strict_mentions=strict_mentions,
            dry_run=dry_run,
        ))

        if not dry_run and record:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(
                f"Updated work item #{record.get('id', work_item_id)}: "
                f"{record.get('title', '')} "
                f"({record.get('type', '')}, {record.get('state', '')})"
            )


@main.command("add-comment")
@click.argument("work_item_id", type=int)
@click.argument("text")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without posting")
@click.option("--no-mentions", is_flag=True,
              help="Skip @mention and #ID resolution (post raw text as-is)")
@click.option("--strict-mentions", is_flag=True,
              help="Abort without posting if any @mention is unresolved or ambiguous, "
                   "or any #ID names no work item")
def add_comment_cmd(work_item_id, text, data_dir, dry_run, no_mentions, strict_mentions):
    """Add a comment to an Azure DevOps work item.

    TEXT can be an inline HTML string or @path/to/file.html to read from a file
    (start with @@ to post text that begins with a mention, e.g. "@@Jane Doe, see above").
    @Display Name and @email patterns are auto-resolved to ADO mention links.
    #ID becomes a work item mention and adds a Related link to that item, as
    in the web UI. Write &#64; for a literal @ and &#35; for a literal #.
    """
    from ado_search.write_workitems import add_comment, resolve_value

    text = resolve_value(text)

    with _conn_db(data_dir) as (conn, db):
        record = asyncio.run(add_comment(
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            work_item_id=work_item_id, text=text,
            resolve_mentions_flag=not no_mentions,
            strict_mentions=strict_mentions,
            dry_run=dry_run,
        ))

        if not dry_run and record:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(f"Added comment to work item #{record.get('id', work_item_id)}")


@main.command("edit-comment")
@click.argument("work_item_id", type=int)
@click.argument("comment_id", type=int)
@click.argument("text")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without editing")
@click.option("--no-mentions", is_flag=True,
              help="Skip @mention and #ID resolution (save raw text as-is)")
@click.option("--strict-mentions", is_flag=True,
              help="Abort without editing if any @mention is unresolved or ambiguous, "
                   "or any #ID names no work item")
def edit_comment_cmd(work_item_id, comment_id, text, data_dir, dry_run, no_mentions, strict_mentions):
    """Replace the text of a comment on an Azure DevOps work item.

    COMMENT_ID is the id shown by list-comments. TEXT takes the same forms as
    add-comment (inline HTML, @file.html, @@ for a leading mention) and
    replaces the whole comment.
    """
    from ado_search.write_workitems import edit_comment, resolve_value

    text = resolve_value(text)

    with _conn_db(data_dir) as (conn, db):
        record = asyncio.run(edit_comment(
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            work_item_id=work_item_id, comment_id=comment_id, text=text,
            resolve_mentions_flag=not no_mentions,
            strict_mentions=strict_mentions,
            dry_run=dry_run,
        ))

        if not dry_run and record:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(f"Edited comment {comment_id} on work item #{record.get('id', work_item_id)}")


@main.command("add-link")
@click.argument("source_id", type=int)
@click.argument("target_id", type=int)
@click.option("--type", "link_type", required=True,
              help="Link type: related, parent, child, duplicate, duplicate-of, depends-on, predecessor, successor (or raw ADO type)")
@click.option("--comment", default=None, help="Optional comment on the link")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without creating the link")
def add_link_cmd(source_id, target_id, link_type, comment, data_dir, dry_run):
    """Add a link between two Azure DevOps work items.

    SOURCE_ID is the work item to modify. TARGET_ID is the work item to link to.
    """
    from ado_search.write_workitems import add_link

    with _conn_db(data_dir) as (conn, db):
        record = asyncio.run(add_link(
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            source_id=source_id, target_id=target_id,
            link_type=link_type, comment=comment, dry_run=dry_run,
        ))

        if not dry_run and record:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(
                f"Added '{link_type}' link from #{source_id} to #{target_id}"
            )


@main.command("remove-link")
@click.argument("source_id", type=int)
@click.argument("target_id", type=int)
@click.option("--type", "link_type", required=True,
              help="Link type: related, parent, child, duplicate, duplicate-of, depends-on, predecessor, successor (or raw ADO type)")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
@click.option("--dry-run", is_flag=True, help="Preview without removing the link")
def remove_link_cmd(source_id, target_id, link_type, data_dir, dry_run):
    """Remove a link between two Azure DevOps work items.

    SOURCE_ID is the work item to modify. TARGET_ID is the linked work item.
    """
    from ado_search.write_workitems import remove_link

    with _conn_db(data_dir) as (conn, db):
        record = asyncio.run(remove_link(
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            source_id=source_id, target_id=target_id,
            link_type=link_type, dry_run=dry_run,
        ))

        if not dry_run and record:
            _ensure_index(conn.data_path, db, force=True)
            click.echo(
                f"Removed '{link_type}' link from #{source_id} to #{target_id}"
            )


@main.command("list-links")
@click.argument("work_item_id", type=int)
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
def list_links_cmd(work_item_id, data_dir):
    """List links on an Azure DevOps work item (live from ADO)."""
    conn = _load_conn(data_dir)

    from ado_search.auth import OP_SHOW
    from ado_search.runner import fetch_and_parse

    raw = asyncio.run(fetch_and_parse(
        conn.auth_method, OP_SHOW, f"#{work_item_id}",
        org=conn.org, project=conn.project, pat=conn.pat,
        work_item_id=work_item_id,
    ))

    if isinstance(raw, str):
        click.echo(f"Error: {raw}", err=True)
        raise SystemExit(1)

    relations = raw.get("relations") or []
    skip_types = {"AttachedFile", "Hyperlink", "ArtifactLink"}
    links = []
    for rel in relations:
        rel_type = rel.get("rel", "")
        if rel_type in skip_types:
            continue
        url = rel.get("url", "")
        if "_apis/wit/workItems/" not in url:
            continue
        attrs = rel.get("attributes", {})
        name = attrs.get("name", rel_type)
        target_id = url.rsplit("/", 1)[-1]
        link_comment = attrs.get("comment", "")
        links.append({"name": name, "rel": rel_type, "target_id": target_id, "comment": link_comment})

    if not links:
        click.echo(f"No links on work item #{work_item_id}")
        return

    click.echo(f"Links on work item #{work_item_id}:")
    for link in links:
        line = f"  [{link['name']}] #{link['target_id']}"
        if link["comment"]:
            line += f"  ({link['comment']})"
        click.echo(line)


@main.command("list-comments")
@click.argument("work_item_id", type=int)
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
def list_comments_cmd(work_item_id, data_dir):
    """List comments on an Azure DevOps work item, with their ids (live from ADO)."""
    conn = _load_conn(data_dir)

    from ado_search.auth import OP_COMMENTS
    from ado_search.runner import fetch_and_parse
    from ado_search.markdown import strip_html

    data = asyncio.run(fetch_and_parse(
        conn.auth_method, OP_COMMENTS, f"comments for #{work_item_id}",
        org=conn.org, project=conn.project, pat=conn.pat,
        work_item_id=work_item_id,
    ))

    if isinstance(data, str):
        click.echo(f"Error: {data}", err=True)
        raise SystemExit(1)

    comments = data.get("comments", [])

    if not comments:
        click.echo(f"No comments on work item #{work_item_id}")
        return

    click.echo(f"Comments on work item #{work_item_id} ({len(comments)}):")
    for c in comments:
        author = c.get("createdBy", {}).get("displayName", "Unknown")
        date = c.get("createdDate", "")[:10]
        text = strip_html(c.get("text", ""))
        click.echo(f"\n  [{date}] {author} (id {c.get('id', '?')}):")
        for line in text.split("\n"):
            click.echo(f"    {line}")


@main.command("get-fields")
@click.argument("work_item_id", type=int)
@click.option("--field", "field_names", multiple=True,
              help="Field reference name, e.g. System.Description (repeatable; default: type, "
                   "title, state, assignee, tags, story points, description, acceptance criteria)")
@click.option("--out", "out_path", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Write the JSON to this file (UTF-8) instead of stdout")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
def get_fields_cmd(work_item_id, field_names, out_path, data_dir):
    """Print raw field values of a work item as JSON (live from ADO).

    Values are what ADO stores, so the description and acceptance criteria keep
    their HTML. Identity fields show the person's uniqueName (email); a field
    with no value is null. Nothing is written to ADO or the local store.
    """
    import json

    from ado_search.fields import get_fields

    conn = _load_conn(data_dir, require_project=False)
    values = asyncio.run(get_fields(
        org=conn.org, project=conn.project,
        auth_method=conn.auth_method, pat=conn.pat,
        work_item_id=work_item_id, fields=field_names,
    ))

    text = json.dumps(values, indent=2, ensure_ascii=False)
    if out_path is None:
        click.echo(text)
        return
    out_path.write_text(text + "\n", encoding="utf-8")
    click.echo(f"Wrote {len(values)} field(s) of work item #{work_item_id} to {out_path}")


def _live_conn(data_dir: str | None, project: str | None):
    """Connection for live reads/writes; --project overrides the configured default."""
    from ado_search.testplans import Conn

    conn = _load_conn(data_dir, require_project=not project)
    return Conn(org=conn.org, project=project or conn.project,
                auth_method=conn.auth_method, pat=conn.pat)


def _emit(records, as_json: bool, text: str, out_path: Path | None = None) -> None:
    import json

    body = json.dumps(records, indent=2, ensure_ascii=False) if as_json else text
    if out_path is None:
        click.echo(body)
        return
    out_path.write_text(body + "\n", encoding="utf-8")
    click.echo(f"Wrote {out_path}")


_project_opt = click.option("--project", default=None,
                            help="Project name (default: the configured project)")
_json_opt = click.option("--json", "as_json", is_flag=True, help="Print the records as JSON")
_out_opt = click.option("--out", "out_path", type=click.Path(dir_okay=False, path_type=Path),
                        default=None, help="Write the output to this file (UTF-8) instead of stdout")
_data_dir_opt = click.option("--data-dir", type=click.Path(), default=None,
                             help="Data directory (default: ./.ado-search)")


@main.command("test-plans")
@click.option("--owner", default=None, help="Keep plans whose owner name or email contains this text")
@click.option("--active", is_flag=True, help="Only active plans")
@_project_opt
@_json_opt
@_out_opt
@_data_dir_opt
def test_plans_cmd(owner, active, project, as_json, out_path, data_dir):
    """List test plans (live from ADO): id, state, owner, area, iteration, dates, root suite."""
    from ado_search.testplans import format_plans, list_plans

    conn = _live_conn(data_dir, project)
    plans = asyncio.run(list_plans(conn, owner=owner, active=active))
    _emit(plans, as_json, format_plans(plans), out_path)


@main.command("test-suites")
@click.argument("plan_id", type=int)
@_project_opt
@_json_opt
@_out_opt
@_data_dir_opt
def test_suites_cmd(plan_id, project, as_json, out_path, data_dir):
    """Print a test plan's suite tree (live): type (static, requirement, query), linked requirement, query."""
    from ado_search.testplans import format_suites, list_suites

    conn = _live_conn(data_dir, project)
    suites = asyncio.run(list_suites(conn, plan_id))
    _emit(suites, as_json, format_suites(plan_id, suites), out_path)


@main.command("test-cases")
@click.argument("plan_id", type=int)
@click.argument("suite_id", type=int)
@click.option("--field", "field_names", multiple=True,
              help="Work item field reference name (repeatable; default: title, state, created by/date, "
                   "assignee, area, tags, priority, automation status, steps, parameters)")
@_project_opt
@_json_opt
@_out_opt
@_data_dir_opt
def test_cases_cmd(plan_id, suite_id, field_names, project, as_json, out_path, data_dir):
    """List the test cases in one suite (live) with their steps and tester/configuration assignments."""
    from ado_search.testplans import format_cases, list_suite_cases

    conn = _live_conn(data_dir, project)
    cases = asyncio.run(list_suite_cases(conn, plan_id, suite_id, field_names or None))
    _emit(cases, as_json, format_cases(plan_id, suite_id, cases), out_path)


@main.command("test-points")
@click.argument("plan_id", type=int)
@click.argument("suite_id", type=int)
@_project_opt
@_json_opt
@_out_opt
@_data_dir_opt
def test_points_cmd(plan_id, suite_id, project, as_json, out_path, data_dir):
    """List the test points in one suite (live): configuration, tester, latest outcome and run."""
    from ado_search.testplans import format_points, list_points

    conn = _live_conn(data_dir, project)
    points = asyncio.run(list_points(conn, plan_id, suite_id))
    _emit(points, as_json, format_points(plan_id, suite_id, points), out_path)


@main.command("test-runs")
@click.option("--plan", "plan_id", type=int, default=None, help="Only runs of this test plan")
@click.option("--limit", type=click.IntRange(min=1), default=None, help="Stop after this many runs")
@_project_opt
@_json_opt
@_out_opt
@_data_dir_opt
def test_runs_cmd(plan_id, limit, project, as_json, out_path, data_dir):
    """List test runs (live): state, manual/automated, owner, dates, outcome counts."""
    from ado_search.testplans import format_runs, list_runs

    conn = _live_conn(data_dir, project)
    runs = asyncio.run(list_runs(conn, plan_id, limit))
    _emit(runs, as_json, format_runs(runs), out_path)


@main.command("test-results")
@click.argument("run_id", type=int)
@_project_opt
@_json_opt
@_out_opt
@_data_dir_opt
def test_results_cmd(run_id, project, as_json, out_path, data_dir):
    """List one test run's results (live): test case, outcome, tester, comment, linked bugs."""
    from ado_search.testplans import format_results, list_results

    conn = _live_conn(data_dir, project)
    results = asyncio.run(list_results(conn, run_id))
    _emit(results, as_json, format_results(run_id, results), out_path)


@main.command("wiki-show")
@click.argument("page_path", required=False)
@click.option("--wiki", default=None, help="Wiki name (default: the project's only wiki)")
@_project_opt
@_out_opt
@_data_dir_opt
def wiki_show_cmd(page_path, wiki, project, out_path, data_dir):
    """Print one wiki page's markdown (live), or list the wiki's page paths when PAGE_PATH is omitted."""
    from ado_search.wiki_pages import get_page, list_pages, resolve_wiki

    conn = _live_conn(data_dir, project)

    async def run():
        name = await resolve_wiki(conn, wiki)
        if not page_path:
            return "\n".join(await list_pages(conn, name))
        content, _, _ = await get_page(conn, name, page_path)
        return content

    text = asyncio.run(run())
    if out_path is None:
        click.echo(text)
    else:
        out_path.write_text(text, encoding="utf-8")
        click.echo(f"Wrote {out_path}")


@main.command("wiki-update")
@click.argument("page_path")
@click.argument("file_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--wiki", default=None, help="Wiki name (default: the project's only wiki)")
@click.option("--comment", default=None, help="Revision comment stored with the change")
@click.option("--create", is_flag=True, help="Create the page if it does not exist")
@click.option("--dry-run", is_flag=True, help="Print the diff against the live page; change nothing")
@_project_opt
@_data_dir_opt
def wiki_update_cmd(page_path, file_path, wiki, comment, create, dry_run, project, data_dir):
    """Replace a wiki page's content with FILE_PATH (UTF-8 markdown).

    Reads the live page first and sends its ETag with If-Match, so a page edited
    in between is refused rather than overwritten. --dry-run prints the diff only.
    """
    from ado_search.wiki_pages import resolve_wiki, update_page

    conn = _live_conn(data_dir, project)
    content = file_path.read_text(encoding="utf-8")

    async def run():
        name = await resolve_wiki(conn, wiki)
        return name, await update_page(conn, name, page_path, content, comment=comment,
                                       create=create, dry_run=dry_run)

    name, out = asyncio.run(run())
    where = f"{conn.project}/{name}:{page_path}"
    if not out["changed"]:
        click.echo(f"No changes: {where} already matches {file_path.name}")
        return
    if out["diff"]:
        click.echo(out["diff"].rstrip("\n"))
    if dry_run:
        click.echo(f"\nDry run: {'would create' if out['created'] else 'would update'} {where}")
    else:
        click.echo(f"\n{'Created' if out['created'] else 'Updated'} {where} (ETag {out['etag']})")


@main.command("wiki-attach")
@click.argument("file_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--name", default=None, help="Attachment name (default: the file's name)")
@click.option("--wiki", default=None, help="Wiki name (default: the project's only wiki)")
@_project_opt
@_data_dir_opt
def wiki_attach_cmd(file_path, name, wiki, project, data_dir):
    """Upload FILE_PATH as a wiki attachment and print its path.

    Prints the attachment path (/.attachments/NAME, URL-encoded) on stdout, for
    use in a page as ![alt](/.attachments/NAME). A name already taken in the
    wiki is refused, never overwritten; pass --name to use another.
    """
    from ado_search.wiki_pages import attach_file, resolve_wiki

    conn = _live_conn(data_dir, project)

    async def run():
        wiki_name = await resolve_wiki(conn, wiki)
        return wiki_name, await attach_file(conn, wiki_name, file_path, name)

    wiki_name, out = asyncio.run(run())
    click.echo(f"Uploaded {file_path.name} ({out['size']:,} bytes) to {conn.project}/{wiki_name}; "
               f"embed with ![{out['name']}]({out['markdown_path']})", err=True)
    click.echo(out["markdown_path"])


@main.command("analytics")
@click.argument("entity")
@click.option("--query", default=None,
              help="Raw OData query string, e.g. \"$select=WorkItemId,Title&$filter=State eq 'Active'\"")
@click.option("--project", default=None,
              help="Project name (default: none, an organization-level query)")
@click.option("--out", "out_path", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Write the JSON to this file (UTF-8) instead of stdout")
@click.option("--max-rows", type=click.IntRange(min=1), default=None,
              help="Stop after this many rows")
@_data_dir_opt
def analytics_cmd(entity, query, project, out_path, max_rows, data_dir):
    """Query Azure DevOps Analytics (OData) live, read-only.

    ENTITY is an entity set such as WorkItems, WorkItemSnapshot, Iterations,
    Areas, Projects or Teams. Pages through @odata.nextLink and prints
    {"value": [rows]} as JSON; a one-line row count goes to stderr. Nothing is
    written to ADO or the local store.
    """
    import json

    from ado_search.analytics import query_analytics
    from ado_search.testplans import Conn

    cfg = _load_conn(data_dir, require_project=False)
    conn = Conn(org=cfg.org, project=project or "", auth_method=cfg.auth_method, pat=cfg.pat)
    out = asyncio.run(query_analytics(conn, entity, query=query, max_rows=max_rows))

    rows = out["value"]
    text = json.dumps({"value": rows}, indent=2, ensure_ascii=False)
    summary = f"{len(rows)} row(s) from {entity} ({out['pages']} page(s))"
    if out["truncated"]:
        summary += f", stopped at --max-rows {max_rows}"
    if out_path is None:
        click.echo(text)
    else:
        out_path.write_text(text + "\n", encoding="utf-8")
        summary += f", written to {out_path}"
    click.echo(summary, err=True)


def _parse_since(ctx, param, value):
    if value is None:
        return None
    from ado_search.mentions import parse_utc
    try:
        return parse_utc(value)
    except ValueError:
        raise click.BadParameter(f"not an ISO datetime: {value!r} (e.g. 2026-10-15T00:00:00Z)")


@main.command("mentions")
@click.option("--since", callback=_parse_since, default=None, metavar="DATETIME",
              help="Keep only comments created or modified after this ISO datetime "
                   "(UTC unless it has an offset), e.g. 2026-10-15T00:00:00Z")
@click.option("--limit", type=click.IntRange(min=1), default=50, show_default=True,
              help="Max comments to show")
@click.option("--json", "as_json", is_flag=True, help="Print the records as a JSON array")
@click.option("--include-own", is_flag=True,
              help="Keep comments you wrote yourself (dropped by default)")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
def mentions_cmd(since, limit, as_json, include_own, data_dir):
    """List comments that @mention you, newest first (live from ADO).

    "You" is the authenticated user (connectionData). Work items come from the
    WIQL macro @RecentMentions, which ADO keeps for 30 days. Each record shows
    the work item's id, title, state, type and assignee, then the comment's id,
    author, created date (UTC) and plain text. Nothing is written to ADO or the
    local store.
    """
    import json

    from ado_search.mentions import find_mentions, format_mentions

    conn = _load_conn(data_dir)
    me, records, errors = asyncio.run(find_mentions(
        org=conn.org, project=conn.project,
        auth_method=conn.auth_method, pat=conn.pat,
        since=since, include_own=include_own,
        max_concurrent=conn.cfg.get("sync", {}).get("performance", {}).get("max_concurrent", 5),
    ))
    for err in errors:
        click.echo(f"Warning: {err}", err=True)

    shown = records[:limit]
    if as_json:
        click.echo(json.dumps(shown, indent=2, ensure_ascii=False))
    else:
        click.echo(format_mentions(shown, me, total=len(records), since=since))


@main.command("upload-attachment")
@click.argument("work_item_id", type=int)
@click.argument("file_path", type=click.Path(exists=True, path_type=Path))
@click.option("--dry-run", is_flag=True, help="Preview without uploading")
@click.option("--data-dir", type=click.Path(), default=None,
              help="Data directory (default: ./.ado-search)")
def upload_attachment_cmd(work_item_id, file_path, dry_run, data_dir):
    """Upload a file as an attachment to an Azure DevOps work item."""
    from ado_search.upload_attachment import upload_attachment

    with _conn_db(data_dir) as (conn, db):
        result = asyncio.run(upload_attachment(
            work_item_id, Path(file_path),
            org=conn.org, project=conn.project,
            auth_method=conn.auth_method, pat=conn.pat,
            data_dir=conn.data_path,
            dry_run=dry_run,
        ))

        if dry_run:
            return

        if not result:
            click.echo(f"Error attaching file to #{work_item_id}", err=True)
            raise SystemExit(1)

        _ensure_index(conn.data_path, db, force=True)
        click.echo(f"Attached {Path(file_path).name!r} to work item #{work_item_id}")
