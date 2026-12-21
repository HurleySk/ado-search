# Changelog

## [1.22.0] - 2026-12-21

### Added

- **`#ID` work item mentions, as in the web UI** -- `add-comment`, `edit-comment`, `create` and `update` turn each `#ID` that names a readable work item into a work item mention anchor (`<a href="{org}/{project}/_workitems/edit/{id}/" data-vss-mention="version:1.0">#{id}</a>`) and, once the write succeeds, add a `Related` link to every mentioned item the work item is not already related to, commented `{you} mentioned work item #ID in #HOST`, never to itself. `create`/`update` resolve them in HTML fields only: description, acceptance criteria, repro steps, system info, history, and any `--field` whose type ADO reports as `html`. A `#ID` that names no work item stays text with a warning; `--strict-mentions` (now also on `create` and `update`) aborts before writing. HTML entities such as `&#35;`, existing anchors, `<code>` and `<pre>` are skipped. `--no-mentions` (now also on `create` and `update`) turns it off. A failed link is reported on stderr and does not undo the write.

## [1.21.0] - 2026-11-18

### Added

- **`wiki-attach FILE [--name NAME] [--wiki NAME] [--project NAME]`** -- uploads a local file (an image, typically) as a wiki attachment (`PUT _apis/wiki/wikis/{wiki}/attachments?name=...`, body base64-encoded as the service requires, all three auth methods) and prints its path, `/.attachments/NAME` URL-encoded, on stdout, with an `![NAME](...)` embed line on stderr. `--name` overrides the attachment name (default: the file's name); `--wiki` defaults to the project's only wiki. A name already taken in the wiki is an error naming the file, never an overwrite.

## [1.20.0] - 2026-11-10

### Added

- **`analytics ENTITY [--query TEXT] [--project NAME] [--out FILE] [--max-rows N]`** -- runs a read-only Analytics OData query (`analytics.dev.azure.com/{org}[/{project}]/_odata/v4.0-preview/{ENTITY}`) with the configured auth and prints `{"value": [...]}` as JSON, with a one-line row count on stderr. `--query` is the raw OData query string, URL-encoded except for OData punctuation (`$ ( ) , ' / = &`); `--project` scopes the query to one project, otherwise it is organization-level. Follows `@odata.nextLink` to the last page or `--max-rows`, and refuses a next link that leaves the Analytics host. An HTTP error exits non-zero with the status and Analytics' message. Nothing is written to ADO or the local store.

### Changed

- **HTTP errors from `run_operation_full`** keep up to 2,000 characters of the response body (was 500).

## [1.19.0] - 2026-11-09

### Added

- **Test Plans, live** -- `test-plans [--owner TEXT] [--active]`, `test-suites PLAN`, `test-cases PLAN SUITE [--field REF ...]`, `test-points PLAN SUITE`, `test-runs [--plan PLAN] [--limit N]` and `test-results RUN`. Plans show owner, area, iteration, dates and root suite; suites print as a tree with type (static, requirement, query), linked requirement and query; test cases show steps as action/expected pairs, shared-step references, parameters and tester/configuration assignments; points show the latest outcome and run; results show linked bugs. All take `--project`, `--json` and `--out`, and page through `x-ms-continuationtoken` or `$top`/`$skip`. Nothing is written to ADO or the local store.
- **`wiki-show [PAGE_PATH]`** -- prints one wiki page's markdown, or lists the wiki's page paths, live and in any project (`--project`, `--wiki`, `--out`).
- **`wiki-update PAGE_PATH FILE`** -- replaces a wiki page with a local UTF-8 file. Reads the page first and sends its ETag as `If-Match`, so a page changed in between is refused instead of overwritten. `--dry-run` prints the unified diff only, `--comment` stores a revision comment, `--create` allows a new page; identical content makes no request.
- **`run_operation_full`** -- runs an operation and keeps the response headers. PAT uses direct HTTP; `az-cli` and `az-powershell` use `pwsh Invoke-WebRequest` because `az rest` drops headers. Writes are not retried, and ADO's 203 sign-in response is reported as not signed in.

## [1.18.0] - 2026-10-17

### Added

- **`mentions [--since DATETIME] [--limit N] [--json] [--include-own]`** -- lists the comments that @mention the authenticated user, newest first, live from ADO. The user comes from `_apis/connectionData`; work items come from the WIQL macro `@RecentMentions`, which ADO keeps for 30 days. A comment counts when one of its mention anchors (`data-vss-mention="version:2.0,<id>"`) carries the user's id, or, when it has no anchors at all, when its text holds `@Display Name` or `@email`. Each record shows the work item id, title, state, type and assignee, then the comment id, author, created date (UTC) and plain text with mentions as `@Name`. `--since` keeps comments created or modified after an ISO datetime (UTC unless it has an offset); comments you wrote are dropped unless `--include-own`; `--limit` defaults to 50. Works with all three auth methods. Nothing is written to ADO or the local store.

## [1.17.0] - 2026-10-12

### Added

- **`get-fields WORK_ITEM_ID [--field REF ...] [--out PATH]`** -- reads a work item live (`GET _apis/wit/workitems/{id}`, all three auth methods) and prints raw field values as JSON, so the description and acceptance criteria keep their HTML for editing. Defaults to type, title, state, assignee, tags, story points, description and acceptance criteria; `--field` takes reference names (repeatable). Identity fields show the uniqueName (email); a field with no value is `null`. `--out` writes the JSON to a UTF-8 file. Nothing is written to ADO or the local store.

### Fixed

- **Curly quotes lost with `az-cli` and `az-powershell` auth on Windows** -- az writes piped output in cp1252, which was decoded as UTF-8 and turned `’` into U+FFFD; output that is not valid UTF-8 now falls back to the locale encoding. pwsh wrote the console code page (`’` became `'`); its scripts now set UTF-8 output. PAT auth was not affected.

## [1.16.0] - 2026-10-12

### Added

- **`edit-comment WORK_ITEM_ID COMMENT_ID TEXT`** -- replaces the text of an existing comment (`PATCH .../comments/{id}`, all three auth methods). Takes the same text forms and options as `add-comment` (`@file`, `@@`, `--no-mentions`, `--strict-mentions`, `--dry-run`) and refreshes the local store afterwards.
- **`list-comments` shows each comment's id**, so a comment can be found for `edit-comment`.

## [1.15.0] - 2026-10-07

### Added

- **`add-comment --strict-mentions`** -- aborts before posting when an `@mention` is unresolved or ambiguous, so a comment never goes out with a tag that silently failed.
- **Mention report** -- resolved, unresolved, and ambiguous mentions are printed to stderr.

### Fixed

- **Multi-word names tagged only the first word** -- `@Earle Oxner (CTR)` resolved `Earle` alone, so the posted comment read `@Earle Oxner (CTR) Oxner (CTR)`. A mention now takes the longest run of up to five words that names one identity.
- **Mentions tagged the wrong person** -- the first Identity Picker hit was used even on a bare prefix (`@John` tagged `Johnathan`, `@Michael` picked one of three). A name must now match whole words of the display name, or the mail address or its local part, and a name shared by several people is reported as ambiguous instead of guessed.
- **Existing mention anchors were wrapped again** -- text inside `<a>`, `<code>`, `<pre>`, and tag attributes is no longer scanned.
- **Mention anchors use `href="#"`** like the ADO web editor, so the comment's `mentions` record carries the identity id instead of the mail address.
- **Leading `@mention` error** -- the "File not found" error for text that starts with `@` now says to use `@@`.

## [1.14.0] - 2026-09-28

### Added

- **Multiple projects per data dir** -- `organization.projects = ["A", "B"]` (or `["*"]` for every project the credentials can see) syncs each project into the same `work-items.jsonl` / `index.db`. The legacy `organization.project` still works and remains the default project for write commands and wiki sync. `sync --project NAME` (repeatable) limits a run to specific projects. Each project has its own watermark in `[sync.last_sync_by_project]`; the legacy `last_sync` is migrated on first use. A project (or the wiki) that fails to sync is reported and skipped (exit code 1) without blocking the others or advancing its watermark. Project names match case-insensitively. `sync.area_paths` entries apply only to the project they start with; a project with no matching entry syncs all its areas.
- **`project` field** on every work item record (from `System.TeamProject`, falling back to the area-path root), indexed in `index.db`. Existing indexes are backfilled from the area-path root on upgrade.
- **`--project` filter** on `search` and `grep`. Compact search output prefixes titles with `[project]` when results span projects; JSON output always includes `project`.

### Fixed

- **OData sync truncated at 5,000 items** -- Analytics returns no `@odata.nextLink` for client-driven `$top`, so only the first page was fetched. Pages are now requested by `$skip` (ordered by `WorkItemId`) while full. A failed page now aborts the sync instead of finalizing partial data.
- **Full sync could delete other projects' items** -- orphan detection is now scoped to the project being synced.
- **OData sync erased `state_history`** captured earlier by the WIQL path; existing history is now kept when the incoming record has none.
- **`save_config` wrote invalid TOML** for keys with spaces and strings containing backslashes (e.g. area paths); keys are quoted and strings escaped.

## [1.13.0] - 2026-09-01

### Added

- **Custom notes fields captured** -- `Custom.DevelopmentNotes` ("Dev Notes") and `Custom.Notes` ("Notes") are now extracted into the `dev_notes` and `notes` record keys, stored in `index.db`, indexed for FTS search, greppable via `--field dev_notes` / `--field notes` (both are also in the default grep field set), and rendered by `show` as `## Dev Notes` and `## Notes` sections when non-empty. HTML is stripped the same way as `description`. The mapping lives in `markdown.CUSTOM_TEXT_FIELDS`, so adding another custom text field is a one-line change. Work items and projects without these fields are unaffected -- the values default to empty and no section is rendered.

### Changed

- **OData fast path requests the custom fields, degrading gracefully** -- the analytics probe now selects `Custom_DevelopmentNotes` and `Custom_Notes`; if the project does not expose them, the probe is retried once without them instead of falling back to the slow WIQL path.
- **`work_items` schema migration** -- `dev_notes` and `notes` columns are added to existing databases via the existing `ALTER TABLE` migration loop. The index is rebuilt from JSONL whenever the JSONL is newer, so no manual reindex is needed.

## [1.12.5] - 2026-07-25

### Fixed

- **`show <id>` reported "not found" for items containing non-cp1252 characters** -- `UnicodeEncodeError` subclasses `ValueError`, so the broad `except ValueError` around the work-item branch of `show` swallowed encoding failures and fell through to the wiki lookup. Items present in both `index.db` and `work-items.jsonl` appeared to be missing. The `try/except` is now narrowed to the `int(item_id)` conversion it was meant for, and stdout/stderr are reconfigured to UTF-8 with `errors="replace"` since Windows defaults to cp1252.

## [1.12.4] - 2026-07-21

### Fixed

- **JSONL index resilience** — `iter_jsonl()` now catches `JSONDecodeError` on individual lines and continues, printing a warning to stderr. Previously a single malformed line (from a truncated write, merge artifact, or encoding issue) caused the entire reindex to fail silently, leaving the SQLite index empty or stale. Fixes #3.

## [1.12.3] - 2026-07-01

### Fixed

- **Capture ReproSteps field for Bug work items** — Bug work items now fall back to `Microsoft.VSTS.TCM.ReproSteps` when `System.Description` is empty, ensuring repro steps are captured in the description field.

## [1.12.2] - 2026-05-15

### Fixed

- **Auto-enable comment fetching when attachments requested** — when `--include-attachments` is set, comment fetching is now automatically enabled so that inline images embedded in comments are downloaded.

## [1.12.1] - 2026-05-15

### Added

- **`--include-comments` flag on `fetch`** -- fetch comments for specific work items without changing config. When combined with `--include-attachments`, comment images are also downloaded.

### Changed

- **Refactored inline image extraction** -- consolidated 3 near-identical extract/download/rewrite blocks in `fetch_item()` into a single loop over HTML sources (description, acceptance criteria, comments). All sources download in parallel.
- **Extracted `_fetch_and_finalize()` helper** -- shared by `fetch_specific_work_items()` and `sync_work_items()`, eliminating duplicated gather/split/finalize logic.
- **CLI boilerplate reduction** -- added `_conn_db()` context manager replacing repeated `_load_conn` + `_open_db` + `_ensure_index` calls across 8 commands.

## [1.12.0] - 2026-05-15

### Added

- **Comment image extraction** — inline images pasted into work item comments (screenshots, diagrams) are now downloaded and stored alongside other inline images when both `include_comments` and `include_attachments` are enabled. Images are saved to `.ado-search/attachments/{id}/inline/` and appear as `[image: path]` in comment text and in the `## Inline Images` section of `show` output. Downloads are parallel across comments, bounded by the existing concurrency semaphore.

## [1.11.1] - 2026-05-13

### Fixed

- **`upload-attachment` Content-Type** - ADO attachments API rejects specific MIME types (e.g. xlsx). Always sends `application/octet-stream` instead of guessing via `mimetypes`.

## [1.11.0] - 2026-05-13

### Added

- **`ado-search upload-attachment <id> <file>`** - upload a local file as an attachment to an ADO work item. Step 1 POSTs the binary to `_apis/wit/attachments` to obtain an attachment URL; Step 2 PATCHes the work item with an `AttachedFile` relation. Supports all auth methods: PAT sends bytes directly via urllib; az-cli and az-powershell use `Invoke-RestMethod -InFile` to preserve binary integrity. The work item is re-fetched into the local JSONL store after attachment. Supports `--dry-run`.

## [1.10.0] - 2026-05-08

### Added

- **`ado-search remove-link <source> <target> --type <type>`** - remove a link between two work items. Fetches the source item to find the matching relation by type and target, then sends a JSON Patch remove operation. Supports the same friendly type names as `add-link` (`related`, `parent`, `child`, etc.) and `--dry-run`.

## [1.9.0] - 2026-05-08

### Added

- **@mention resolution in `add-comment`** - `@DisplayName` patterns in comment text are auto-resolved to ADO identities via the Identity Picker API and replaced with clickable mention HTML (`data-vss-mention`). Mentioned users receive notifications. Supports all auth methods (PAT, az-cli, az-powershell). Unresolved mentions are left as plain text with a warning. Use `--no-mentions` to skip resolution.

## [1.8.1] - 2026-04-28

### Added

- **`--full` flag on `sync`** - ignores `last_sync` and re-fetches all items from ADO. Useful after schema changes (e.g., adding `closed_date`) to backfill fields on existing items.

## [1.8.0] - 2026-04-28

### Added

- **`closed_date` field on work items** - syncs `Microsoft.VSTS.Common.ClosedDate` from ADO as a first-class field on both OData and WIQL/REST sync paths. Stored in JSONL and SQLite. The `children --include-closed-date` flag now reads this field directly instead of requiring state history from the Updates API, giving closed dates for all items after a single sync.

## [1.7.0] - 2026-04-28

### Added

- **`ado-search children <parent_id>`** - query work item hierarchy from local SQLite. Shows direct children by default; `--recursive` walks the full tree via recursive CTE. Output formats: `compact` (tabular), `tree` (indented hierarchy), `json`. Supports `--type` and `--state` filters. `--include-closed-date` enriches output with the date each item transitioned to Closed (from state history).
- **`idx_work_items_parent_id` index** - B-tree index on `parent_id` column for efficient hierarchy queries.

## [1.6.0] - 2026-04-24

### Added

- **`--include-attachments` flag on `fetch` and `sync`** - override the config setting per-invocation to download file attachments and inline images. Useful for targeted fetches where you need attachments for specific work items without enabling them globally. When passed, the flag `or`s with the config value - if either is true, attachments are downloaded. Log output includes "(with attachments)" when active.

## [1.5.0] - 2026-04-22

### Added

- **`--parent <id>` on `create`** - sets a parent-child hierarchy link when creating a work item. For PAT/PowerShell auth, the relation is included in the create payload. For az-cli auth, a follow-up `add-link` call is made after creation. Example: `ado-search create --type Task --title "Subtask" --parent 62434`.

## [1.4.0] - 2026-04-21

### Added

- **`ado-search grep <pattern>`** - regex pattern matching across work item fields. Searches title, full description, and comments by default. Supports `--field` scoping to any combination of fields, metadata pre-filters (`--type`, `--state`, `--area`, `--assigned-to`, `--tag`), case-insensitive matching (`-i`), configurable context window (`-C`), and result limit (`-n`).
- **Three output formats for grep:** compact (default, shows context snippets around matches), brief (`--brief`, shows only item IDs and matched field names), and JSON (`--format json`, structured output for scripting).
- **Exit codes follow grep convention:** 0 for matches found, 1 for no matches, 2 for errors.

## [1.3.0] - 2026-04-21

### Changed

- **SQLite indexes on filter columns** - `search` queries that filter by type, state, area, or assigned-to now hit B-tree indexes instead of full-table scans. Speeds up filtered searches on large datasets.
- **Batch state change inserts** - `upsert_state_changes()` uses `executemany()` instead of per-row `execute()` calls, reducing SQLite round-trips during sync.
- **Skip redundant deletes during reindex** - full reindex no longer issues per-item `DELETE FROM work_item_state_changes` after the table has already been cleared. Mirrors the existing `_skip_fts_delete` optimization.
- **Parallel attachment downloads** - file attachments and inline images are now downloaded concurrently with `asyncio.gather()` instead of sequentially, bounded by the existing semaphore.
- **Single semaphore acquire per work item fetch** - `fetch_item()` now holds the concurrency semaphore once for the show + updates/comments calls instead of acquiring it twice with a gap between.
- **Exponential ID range probing** - `_find_id_range_start()` uses exponential probing + binary search instead of linear 10K-chunk scanning. Reduces worst-case API calls from ~20 to ~8 for projects with high starting work item IDs.

## [1.2.0] - 2026-04-20

### Added

- **`ado-search add-link <source> <target> --type <type>`** - create a link between two work items. Supports friendly type names (`related`, `parent`, `child`, `duplicate`, `duplicate-of`, `depends-on`, `predecessor`, `successor`) or raw ADO relation type strings. Supports `--comment` and `--dry-run`.
- **`ado-search list-links <id>`** - fetch and display work item links live from Azure DevOps. Shows link type name and target work item ID for each relation (excludes attachments, hyperlinks, and artifact links).
- **`ado-search list-comments <id>`** - fetch and display work item comments live from Azure DevOps. Shows author, date, and plain-text body for each comment without requiring a prior sync with `include_comments`.

### Changed

- Internal refactoring: extracted shared helpers (`_check_and_refetch`, `_open_db`, `_upsert_fts`) to reduce code duplication across CLI commands, write operations, and database indexing. No behavior changes.

## [1.1.0] - 2026-04-20

### Added

- **`--reason` option on `create` and `update`** - sets `Microsoft.VSTS.Common.ResolvedReason` directly, e.g., `ado-search update 67154 --state Closed --reason Duplicate`. Previously required `--field "Microsoft.VSTS.Common.ResolvedReason=Duplicate"`.

## [1.0.1] - 2026-04-17

### Fixed

- **Sync crash on duplicate state changes** - `reindex_from_jsonl` failed with `sqlite3.IntegrityError: UNIQUE constraint failed` when a work item had multiple state transitions to the same state on the same day (date truncated to day precision). Changed `INSERT` to `INSERT OR REPLACE` in `upsert_state_changes()` so duplicate composite keys are silently resolved.

## [1.0.0] - 2026-04-17

### Fixed

- **Wiki page sync broken with PAT auth** - `_resolve_url()` was not URL-encoding wiki page path values in query parameters. When paths contained spaces (common in project wikis), Python's `urlopen` raised `InvalidURL`, causing every page fetch to fail silently. Now encodes path values with `quote(path, safe="/")` so slashes are preserved but spaces and special characters are properly percent-encoded.

## [0.10.0] - 2026-04-15

### Added

- **`@file` input for HTML fields** - `--description @desc.html` and `--acceptance-criteria @criteria.html` now read content from a file. Works on both `create` and `update` commands. Use `@@literal` to pass a string that starts with `@`.
- **`ado-search add-comment`** - new command to post a comment on a work item. Accepts inline HTML text or `@file.html`. Supports `--dry-run`. After posting, the work item is re-fetched so the comment appears in local search immediately.

## [0.9.0] - 2026-04-14

### Added

- **`ado-search create`** - create new work items directly from the CLI. Supports `--type`, `--title`, `--state`, `--description`, `--assigned-to`, `--tags`, `--priority`, `--story-points`, and more. Works with all three auth methods (az-cli, az-powershell, PAT).
- **`ado-search update`** - update existing work items by ID. All fields are optional; at least one must be provided. Supports the same field options as `create`.
- **`--field Key=Value`** repeatable option on both commands for setting arbitrary ADO fields (including custom fields) beyond the named options.
- **`--dry-run`** on both commands to preview changes without writing to ADO.
- New module `write_workitems.py` with `FIELD_MAP`, `build_json_patch()`, `resolve_fields()`, and async create/update functions.
- Generalized body handling in `auth.py` - `pat_request()` and `build_powershell_command()` now accept `body` and `content_type` parameters, enabling `application/json-patch+json` for work item mutations.

### Changed

- `_fetch_item()` in `sync_workitems.py` renamed to `fetch_item()` (public API) so it can be reused by the write pipeline for post-mutation re-fetch.

## [0.8.0] - 2026-04-14

### Added

- **Attachments sync** - optionally download file attachments from work items and store them locally in `.ado-search/attachments/{id}/`. Enable with `include_attachments = true` in config. Attachment filenames are indexed in FTS5 and searchable.
- **Inline image extraction** - images embedded in Description and Acceptance Criteria HTML fields are downloaded to `.ado-search/attachments/{id}/inline/` and referenced as `[image: path]` in stripped text output.
- `ado-search show` now displays `## Attachments` and `## Inline Images` sections when present.
- New auth helpers: `pat_download_binary()` and `build_download_command()` for streaming binary downloads via PAT, az-cli, or az-powershell.
- Incremental attachment sync - existing files with correct size are skipped on re-sync.

### Changed

- When `include_attachments = true`, OData analytics fast path is skipped in favor of WIQL/REST (OData responses don't include relations where attachments live).

## [0.7.0] - 2026-04-14

### Added

- **Story points field** - syncs `Microsoft.VSTS.Scheduling.StoryPoints` (with `Effort` fallback) as `story_points: float | None` on each work item.
- **Work item state history** - fetches revision updates from the ADO Updates API and extracts state transitions. Stored as `state_history` in JSONL and indexed in a `work_item_state_changes` table. Enables downstream cycle time and velocity analysis.
- New `Database` methods: `upsert_state_changes()`, `get_state_changes()`, `get_all_state_changes()`.

### Fixed

- Work item deletion now cleans up associated state change records.
- Story points `0` is now preserved correctly (previously could fall through to Effort field).
- Comments and updates are fetched concurrently during sync for better performance.

## [0.6.0] - 2026-04-13

### Added

- `ado-search fetch <ID> [<ID> ...]` - new command to pull specific work items by ID directly from ADO and merge them into the local store. Useful when you have a known list of IDs and want to avoid a full sync. Supports `--dry-run` and `--data-dir` options consistent with other commands.

## [0.5.2] and earlier

Initial releases - sync, search, show commands.
