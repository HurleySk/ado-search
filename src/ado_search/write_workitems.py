from __future__ import annotations

import asyncio
import html
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import click

from ado_search.auth import (
    OP_ADD_COMMENT, OP_ADD_LINK, OP_CONNECTION_DATA, OP_CREATE, OP_EDIT_COMMENT, OP_FIELD_DEF,
    OP_GET_FIELDS, OP_IDENTITY_LOOKUP, OP_SHOW, OP_UPDATE,
)
from ado_search.runner import run_operation
from ado_search.sync_common import finalize_jsonl


def resolve_value(text: str | None) -> str | None:
    """Resolve a CLI value that may reference a file via ``@path``.

    * ``None`` → ``None``
    * ``@some/file.html`` → contents of that file (UTF-8)
    * ``@@literal`` → ``@literal`` (escape hatch)
    * anything else → returned as-is
    """
    if text is None:
        return None
    if text.startswith("@@"):
        return text[1:]  # strip leading @, keep the rest
    if text.startswith("@"):
        path = Path(text[1:])
        if not path.is_file():
            raise click.BadParameter(
                f"File not found: {path} (start the text with @@ if it begins with an @mention)"
            )
        return path.read_text(encoding="utf-8")
    return text


# Maps CLI option names to ADO field reference names
FIELD_MAP = {
    "title":               "System.Title",
    "description":         "System.Description",
    "acceptance_criteria":  "Microsoft.VSTS.Common.AcceptanceCriteria",
    "state":               "System.State",
    "reason":              "Microsoft.VSTS.Common.ResolvedReason",
    "area":                "System.AreaPath",
    "iteration":           "System.IterationPath",
    "assigned_to":         "System.AssignedTo",
    "tags":                "System.Tags",
    "priority":            "Microsoft.VSTS.Common.Priority",
    "story_points":        "Microsoft.VSTS.Scheduling.StoryPoints",
}


LINK_TYPE_MAP: dict[str, str] = {
    "related":      "System.LinkTypes.Related",
    "parent":       "System.LinkTypes.Hierarchy-Reverse",
    "child":        "System.LinkTypes.Hierarchy-Forward",
    "duplicate":    "System.LinkTypes.Duplicate-Forward",
    "duplicate-of": "System.LinkTypes.Duplicate-Reverse",
    "depends-on":   "System.LinkTypes.Dependency-Forward",
    "successor":    "System.LinkTypes.Dependency-Forward",
    "predecessor":  "System.LinkTypes.Dependency-Reverse",
}


def _build_link_url(org: str, project: str, target_id: int) -> str:
    """Build the ADO REST API URL for a target work item (used in relation payloads)."""
    return f"{org}/{project}/_apis/wit/workItems/{target_id}"


def build_json_patch(fields: dict[str, Any]) -> list[dict]:
    """Convert {ado_field: value} to JSON Patch operations for ADO REST API."""
    return [
        {"op": "add", "path": f"/fields/{k}", "value": v}
        for k, v in fields.items()
        if v is not None
    ]


def build_az_fields(fields: dict[str, Any]) -> list[str]:
    """Convert {ado_field: value} to 'Key=Value' strings for az boards --fields."""
    return [f"{k}={v}" for k, v in fields.items() if v is not None]


def resolve_fields(
    *,
    title: str | None = None,
    description: str | None = None,
    acceptance_criteria: str | None = None,
    state: str | None = None,
    reason: str | None = None,
    area: str | None = None,
    iteration: str | None = None,
    assigned_to: str | None = None,
    tags: str | None = None,
    priority: int | None = None,
    story_points: float | None = None,
    extra_fields: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Map named CLI options through FIELD_MAP and merge --field Key=Value entries.

    Named options take precedence over extra_fields for the same ADO field.
    """
    # Start with extra_fields (lower precedence)
    result: dict[str, Any] = {}
    for entry in extra_fields:
        if "=" not in entry:
            continue
        k, _, v = entry.partition("=")
        result[k.strip()] = v.strip()

    # Named options override
    named = {
        "title": title,
        "description": description,
        "acceptance_criteria": acceptance_criteria,
        "state": state,
        "reason": reason,
        "area": area,
        "iteration": iteration,
        "assigned_to": assigned_to,
        "tags": tags,
        "priority": priority,
        "story_points": story_points,
    }
    for cli_name, value in named.items():
        if value is not None:
            ado_field = FIELD_MAP[cli_name]
            result[ado_field] = value

    return result


async def create_work_item(
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str = "",
    data_dir: Path,
    work_item_type: str,
    title: str,
    field_values: dict[str, Any],
    parent: int | None = None,
    resolve_mentions_flag: bool = True,
    strict_mentions: bool = False,
    dry_run: bool = False,
) -> dict:
    """Create a work item in ADO and merge into local JSONL store.

    ``#ID`` in an HTML field becomes a work item mention plus a Related link,
    as in the web UI; with ``strict_mentions`` a ``#ID`` that names no work
    item aborts before anything is created.

    Returns the normalized JSONL record for the new item.
    """
    if dry_run:
        click.echo(f"Would create {work_item_type}: {title}")
        if field_values:
            for k, v in field_values.items():
                click.echo(f"  {k} = {v}")
        if parent:
            click.echo(f"  Parent: #{parent}")
        return {}

    mentioned: list[int] = []
    if resolve_mentions_flag:
        field_values, mentioned = await _resolve_field_work_item_mentions(
            field_values, org=org, auth_method=auth_method, pat=pat,
            strict_mentions=strict_mentions, not_done="Work item not created",
        )

    # Build the full field set (title is always included)
    all_fields = {FIELD_MAP["title"]: title, **field_values}

    if auth_method == "az-cli":
        # az boards work-item create uses --title, --type, --fields Key=Value
        az_fields = build_az_fields({k: v for k, v in all_fields.items()
                                     if k != FIELD_MAP["title"]})
        result = await run_operation(
            auth_method, OP_CREATE,
            org=org, project=project, pat=pat,
            title=title, work_item_type=work_item_type,
            fields=az_fields or None,
        )
    else:
        # PAT and powershell use JSON Patch body
        patch = build_json_patch(all_fields)
        if parent:
            target_url = _build_link_url(org, project, parent)
            patch.append({
                "op": "add",
                "path": "/relations/-",
                "value": {
                    "rel": LINK_TYPE_MAP["parent"],
                    "url": target_url,
                    "attributes": {},
                },
            })
        body = json.dumps(patch)
        result = await run_operation(
            auth_method, OP_CREATE,
            org=org, project=project, pat=pat,
            work_item_type=work_item_type,
            body=body,
            content_type="application/json-patch+json",
        )

    item_id = result.parse_json()["id"] if result.returncode == 0 else 0

    # az-cli can't set relations during create — add parent link as follow-up
    if parent and auth_method == "az-cli" and item_id:
        await add_link(
            org=org, project=project, auth_method=auth_method, pat=pat,
            data_dir=data_dir, source_id=item_id, target_id=parent,
            link_type="parent",
        )

    if item_id:
        await link_mentioned_work_items(item_id, mentioned, org=org, project=project,
                                        auth_method=auth_method, pat=pat)

    return await _check_and_refetch(result, "creating work item", item_id,
                                    org=org, project=project, auth_method=auth_method,
                                    pat=pat, data_dir=data_dir)


async def update_work_item(
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str = "",
    data_dir: Path,
    work_item_id: int,
    field_values: dict[str, Any],
    resolve_mentions_flag: bool = True,
    strict_mentions: bool = False,
    dry_run: bool = False,
) -> dict:
    """Update a work item in ADO and refresh local JSONL store.

    ``#ID`` mentions in HTML fields resolve and link as in :func:`create_work_item`.

    Returns the normalized JSONL record for the updated item.
    """
    if dry_run:
        click.echo(f"Would update work item #{work_item_id}:")
        for k, v in field_values.items():
            click.echo(f"  {k} = {v}")
        return {}

    mentioned: list[int] = []
    if resolve_mentions_flag:
        field_values, mentioned = await _resolve_field_work_item_mentions(
            field_values, org=org, auth_method=auth_method, pat=pat,
            strict_mentions=strict_mentions, not_done="Work item not updated",
        )

    # For az-cli, split title out (it has its own --title flag)
    field_values = dict(field_values)  # don't mutate caller's dict
    title_value = field_values.pop(FIELD_MAP["title"], None)

    if auth_method == "az-cli":
        az_fields = build_az_fields(field_values)
        result = await run_operation(
            auth_method, OP_UPDATE,
            org=org, project=project, pat=pat,
            work_item_id=work_item_id,
            title=title_value,
            fields=az_fields or None,
        )
    else:
        all_fields = field_values
        if title_value is not None:
            all_fields[FIELD_MAP["title"]] = title_value
        patch = build_json_patch(all_fields)
        body = json.dumps(patch)
        result = await run_operation(
            auth_method, OP_UPDATE,
            org=org, project=project, pat=pat,
            work_item_id=work_item_id,
            body=body,
            content_type="application/json-patch+json",
        )

    if result.returncode == 0:
        await link_mentioned_work_items(work_item_id, mentioned, org=org, project=project,
                                        auth_method=auth_method, pat=pat)

    return await _check_and_refetch(result, f"updating work item #{work_item_id}",
                                    work_item_id, org=org, project=project,
                                    auth_method=auth_method, pat=pat, data_dir=data_dir)


_MENTION_START_RE = re.compile(r'(?<![="\w@.])@(?=\w)')
_MENTION_EMAIL_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
_MENTION_TOKEN_RE = re.compile(r"\([\w.'-]+\)|[\w'-]+(?:\.[\w'-]+)*\.?")
_MENTION_SEP_RE = re.compile(r" |\xa0|&nbsp;")
_MENTION_MAX_TOKENS = 5
# Existing anchors, code blocks, and tags are never scanned for mentions.
_MENTION_PROTECTED_RE = re.compile(
    r"<(a|code|pre)\b[^>]*>.*?</\1\s*>|<[^>]*>", re.IGNORECASE | re.DOTALL,
)


@dataclass
class _Mention:
    start: int  # index of the "@"
    spans: list[tuple[str, int]]  # (query text, end index), longest first


@dataclass
class MentionResolution:
    text: str
    mentioned: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    ambiguous: dict[str, list[str]] = field(default_factory=dict)


def _mention_spans(text: str, pos: int) -> list[tuple[str, int]]:
    """Candidate name spans starting at ``pos`` (just after ``@``), longest first.

    A name is up to five words separated by single spaces, e.g.
    ``Jane Q. Doe (CTR)``; an email address is a single span.
    """
    m = _MENTION_EMAIL_RE.match(text, pos)
    if m:
        return [(m.group(0), m.end())]
    ends: list[int] = []
    i = pos
    while len(ends) < _MENTION_MAX_TOKENS:
        tok = _MENTION_TOKEN_RE.match(text, i)
        if not tok:
            break
        ends.append(tok.end())
        sep = _MENTION_SEP_RE.match(text, tok.end())
        if not sep:
            break
        i = sep.end()
    spans: list[tuple[str, int]] = []
    for end in reversed(ends):
        spans.append((text[pos:end], end))
        if text[end - 1] == "." and end - 1 > pos:
            spans.append((text[pos:end - 1], end - 1))
    return spans


def _find_mentions(text: str) -> list[_Mention]:
    """Locate @mentions outside HTML tags, existing anchors, and code blocks."""
    protected = [m.span() for m in _MENTION_PROTECTED_RE.finditer(text)]
    mentions: list[_Mention] = []
    for m in _MENTION_START_RE.finditer(text):
        if any(a <= m.start() < b for a, b in protected):
            continue
        spans = _mention_spans(text, m.end())
        if spans:
            mentions.append(_Mention(m.start(), spans))
    return mentions


def _mention_words(value: str) -> list[str]:
    return value.replace("&nbsp;", " ").replace("\xa0", " ").casefold().split()


def _identity_matches(query: str, identity: dict, *, exact: bool = False) -> bool:
    """True when ``query`` names ``identity`` by whole words, not a bare prefix.

    ``Jane`` and ``Jane Doe`` match ``Jane Doe (CTR)``; ``Jan`` does not. The
    mail address, or its local part, also matches.
    """
    q = _mention_words(query)
    name = _mention_words(identity.get("displayName", ""))
    mail = identity.get("mail", "").casefold()
    if q and mail and " ".join(q) in (mail, mail.split("@")[0]):
        return True
    if exact:
        bare = [w for w in name if not (w.startswith("(") and w.endswith(")"))]
        return q in (name, bare)
    return bool(q) and name[:len(q)] == q


async def _lookup_identities(
    query: str, *, org: str, auth_method: str, pat: str,
) -> list[dict]:
    """Search ADO identities via the Identity Picker API."""
    body = json.dumps({
        "query": query.replace("&nbsp;", " ").replace("\xa0", " "),
        "identityTypes": ["user"],
        "operationScopes": ["ims"],
        "properties": ["DisplayName", "Mail"],
        "options": {"MinResults": 5, "MaxResults": 10},
    })
    result = await run_operation(
        auth_method, OP_IDENTITY_LOOKUP,
        org=org, project="", pat=pat,
        body=body, content_type="application/json",
    )
    if result.returncode != 0:
        return []
    try:
        data = result.parse_json()
    except (json.JSONDecodeError, ValueError):
        return []
    identities = (data.get("results") or [{}])[0].get("identities") or []
    return [
        {
            "localId": i.get("localId", ""),
            "displayName": i.get("displayName", ""),
            "mail": i.get("mail") or "",
        }
        for i in identities
        if i.get("localId")
    ]


def _mention_html(identity: dict) -> str:
    return (
        f'<a href="#" data-vss-mention="version:2.0,{identity["localId"]}">'
        f'@{html.escape(identity["displayName"], quote=False)}</a>'
    )


async def resolve_mention_html(
    text: str, *, org: str, auth_method: str, pat: str,
) -> MentionResolution:
    """Replace ``@Name`` mentions with ADO mention HTML.

    Each mention takes the longest run of up to five words that names exactly
    one identity, so ``@Jane Doe (CTR), please`` consumes ``Jane Doe (CTR)``.
    A name shared by several people is reported as ambiguous and left as text.
    """
    mentions = _find_mentions(text)
    res = MentionResolution(text=text)
    if not mentions:
        return res

    queries = list(dict.fromkeys(q for m in mentions for q, _ in m.spans))
    found = await asyncio.gather(*(
        _lookup_identities(q, org=org, auth_method=auth_method, pat=pat) for q in queries
    ))
    lookup = dict(zip(queries, found))

    replacements: list[tuple[int, int, str]] = []
    for mention in mentions:
        for query, end in mention.spans:
            matches = list({
                i["localId"]: i for i in lookup[query] if _identity_matches(query, i)
            }.values())
            if len(matches) > 1:
                exact = [i for i in matches if _identity_matches(query, i, exact=True)]
                if len(exact) != 1:
                    res.ambiguous.setdefault(query, sorted(i["displayName"] for i in matches))
                    break
                matches = exact
            if matches:
                replacements.append((mention.start, end, _mention_html(matches[0])))
                if matches[0]["displayName"] not in res.mentioned:
                    res.mentioned.append(matches[0]["displayName"])
                break
        else:
            name = mention.spans[-1][0]
            if name not in res.unresolved:
                res.unresolved.append(name)

    for start, end, anchor in reversed(replacements):
        text = text[:start] + anchor + text[end:]
    res.text = text
    return res


def _report_mentions(res: MentionResolution) -> None:
    if res.mentioned:
        click.echo(f"Mentioned: {', '.join(res.mentioned)}", err=True)
    for name in res.unresolved:
        click.echo(f"Warning: Could not resolve @{name} — left as plain text", err=True)
    for name, options in res.ambiguous.items():
        click.echo(
            f"Warning: @{name} is ambiguous ({'; '.join(options)}) — left as plain text",
            err=True,
        )


async def resolve_mentions(
    text: str, *, org: str, auth_method: str, pat: str,
) -> str:
    """Detect @name patterns in text and replace with ADO mention HTML."""
    res = await resolve_mention_html(text, org=org, auth_method=auth_method, pat=pat)
    _report_mentions(res)
    return res.text


# -- #ID work item mentions --
# The web UI turns "#123" into a version:1.0 mention anchor and adds a Related
# link whose comment reads "{name} mentioned work item #123 in #{host}".
# "&#35;" (or any "&#...;" entity) is never a mention.
_WI_MENTION_RE = re.compile(r"(?<![\w&#/])#(\d{1,10})(?!\w)")
_RELATED = LINK_TYPE_MAP["related"]
# Fields whose type is known without asking ADO.
_HTML_FIELDS = frozenset({
    "System.Description",
    "System.History",
    "Microsoft.VSTS.Common.AcceptanceCriteria",
    "Microsoft.VSTS.TCM.ReproSteps",
    "Microsoft.VSTS.TCM.SystemInfo",
})
_PLAIN_FIELDS = frozenset(set(FIELD_MAP.values()) - _HTML_FIELDS)


@dataclass
class WorkItemMentionResolution:
    text: str
    linked: list[int] = field(default_factory=list)  # work items the text now mentions
    unresolved: list[int] = field(default_factory=list)  # #IDs that name no readable work item


def _find_work_item_mentions(text: str) -> list[tuple[int, int, int]]:
    """``(start, end, id)`` of each ``#ID`` outside HTML tags, anchors, and code blocks."""
    protected = [m.span() for m in _MENTION_PROTECTED_RE.finditer(text)]
    return [
        (m.start(), m.end(), int(m.group(1)))
        for m in _WI_MENTION_RE.finditer(text)
        if not any(a <= m.start() < b for a, b in protected)
    ]


def _work_item_mention_html(org: str, project: str, item_id: int) -> str:
    href = f"{org.rstrip('/')}/{quote(project, safe='')}/_workitems/edit/{item_id}/"
    return f'<a href="{href}" data-vss-mention="version:1.0">#{item_id}</a>'


async def _work_item_project(item_id: int, *, org: str, auth_method: str, pat: str) -> str | None:
    """The team project of work item ``item_id``, or None when it cannot be read."""
    result = await run_operation(
        auth_method, OP_GET_FIELDS, org=org, project="", pat=pat, work_item_id=item_id,
    )
    if result.returncode != 0:
        return None
    try:
        return (result.parse_json().get("fields") or {}).get("System.TeamProject") or None
    except (json.JSONDecodeError, ValueError, AttributeError):
        return None


async def resolve_work_item_mentions(
    text: str, *, org: str, auth_method: str, pat: str,
) -> WorkItemMentionResolution:
    """Replace ``#ID`` with ADO work item mention HTML, as the web UI does.

    Each ID is read from ADO first; one that does not exist (or cannot be
    read) is left as text and listed in ``unresolved``.
    """
    found = _find_work_item_mentions(text)
    res = WorkItemMentionResolution(text=text)
    if not found:
        return res
    ids = list(dict.fromkeys(i for _, _, i in found))
    projects = await asyncio.gather(*(
        _work_item_project(i, org=org, auth_method=auth_method, pat=pat) for i in ids
    ))
    known = {i: p for i, p in zip(ids, projects) if p}
    for start, end, item_id in reversed(found):
        if item_id in known:
            text = text[:start] + _work_item_mention_html(org, known[item_id], item_id) + text[end:]
    res.text = text
    res.linked = [i for i in ids if i in known]
    res.unresolved = [i for i in ids if i not in known]
    return res


def _id_list(ids: list[int]) -> str:
    return ", ".join(f"#{i}" for i in ids)


def _report_work_item_mentions(res: WorkItemMentionResolution) -> None:
    for item_id in res.unresolved:
        click.echo(f"Warning: Could not find work item #{item_id} -- left as plain text", err=True)


def _raise_unresolved_work_items(unresolved: list[int], *, not_done: str) -> None:
    raise click.ClickException(
        f"{not_done}: no work item {_id_list(unresolved)} could be read; fix the number, "
        "write &#35; for a literal #, or pass --no-mentions."
    )


async def _is_html_field(ref: str, *, org: str, auth_method: str, pat: str) -> bool:
    if ref in _HTML_FIELDS:
        return True
    if ref in _PLAIN_FIELDS:
        return False
    url = f"{org.rstrip('/')}/_apis/wit/fields/{quote(ref, safe='')}?api-version=7.1"
    result = await run_operation(auth_method, OP_FIELD_DEF, org=org, project="", pat=pat, url=url)
    if result.returncode != 0:
        return False
    try:
        return str(result.parse_json().get("type") or "").casefold() == "html"
    except (json.JSONDecodeError, ValueError, AttributeError):
        return False


async def _resolve_field_work_item_mentions(
    field_values: dict[str, Any], *, org: str, auth_method: str, pat: str,
    strict_mentions: bool, not_done: str,
) -> tuple[dict[str, Any], list[int]]:
    """Resolve ``#ID`` mentions in the HTML fields of ``field_values``.

    Returns the new field values and the work items they mention.
    """
    out = dict(field_values)
    linked: list[int] = []
    unresolved: list[int] = []
    for ref, value in field_values.items():
        if not isinstance(value, str) or not _find_work_item_mentions(value):
            continue
        if not await _is_html_field(ref, org=org, auth_method=auth_method, pat=pat):
            continue
        res = await resolve_work_item_mentions(value, org=org, auth_method=auth_method, pat=pat)
        out[ref] = res.text
        linked += [i for i in res.linked if i not in linked]
        unresolved += [i for i in res.unresolved if i not in unresolved]
    _report_work_item_mentions(WorkItemMentionResolution(text="", unresolved=unresolved))
    if strict_mentions and unresolved:
        _raise_unresolved_work_items(unresolved, not_done=not_done)
    return out, linked


async def _related_link_ids(
    item_id: int, *, org: str, project: str, auth_method: str, pat: str,
) -> set[int] | None:
    """IDs of the work items ``item_id`` has a Related link to, or None when unreadable."""
    result = await run_operation(
        auth_method, OP_SHOW, org=org, project=project, pat=pat, work_item_id=item_id,
    )
    if result.returncode != 0:
        return None
    try:
        relations = result.parse_json().get("relations") or []
    except (json.JSONDecodeError, ValueError, AttributeError):
        return None
    ids: set[int] = set()
    for rel in relations:
        if rel.get("rel") != _RELATED:
            continue
        tail = (rel.get("url") or "").rstrip("/").rsplit("/", 1)[-1]
        if tail.isdigit():
            ids.add(int(tail))
    return ids


async def _my_display_name(*, org: str, auth_method: str, pat: str) -> str:
    from ado_search.mentions import identity_from_connection_data

    result = await run_operation(auth_method, OP_CONNECTION_DATA, org=org, project="", pat=pat)
    if result.returncode != 0:
        return ""
    try:
        return identity_from_connection_data(result.parse_json()).display_name
    except (json.JSONDecodeError, ValueError, AttributeError, click.ClickException):
        return ""


def mention_link_comment(name: str, target_id: int, host_id: int) -> str:
    """The comment ADO's web UI puts on a link it adds for a #mention."""
    who = f"{name} mentioned" if name else "Mentioned"
    return f"{who} work item #{target_id} in #{host_id}"


async def link_mentioned_work_items(
    host_id: int, targets: list[int], *,
    org: str, project: str, auth_method: str, pat: str,
) -> list[int]:
    """Add a Related link from ``host_id`` to each mentioned work item it lacks one to.

    Matches the web UI: one Related link per mentioned item, none to itself,
    commented "{you} mentioned work item #T in #H". Returns the IDs linked now.
    A failure is reported on stderr and never undoes the write that mentioned them.
    """
    targets = [t for t in dict.fromkeys(targets) if t != host_id]
    if not targets:
        return []
    existing = await _related_link_ids(
        host_id, org=org, project=project, auth_method=auth_method, pat=pat,
    )
    if existing is None:
        click.echo(
            f"Warning: could not read the links on #{host_id}; not linked: {_id_list(targets)}",
            err=True,
        )
        return []
    missing = [t for t in targets if t not in existing]
    if not missing:
        return []
    name = await _my_display_name(org=org, auth_method=auth_method, pat=pat)
    patch = [
        {
            "op": "add",
            "path": "/relations/-",
            "value": {
                "rel": _RELATED,
                "url": f"{org.rstrip('/')}/_apis/wit/workItems/{t}",
                "attributes": {"comment": mention_link_comment(name, t, host_id)},
            },
        }
        for t in missing
    ]
    result = await run_operation(
        auth_method, OP_ADD_LINK,
        org=org, project=project, pat=pat,
        work_item_id=host_id,
        body=json.dumps(patch),
        content_type="application/json-patch+json",
    )
    if result.returncode != 0:
        now = await _related_link_ids(
            host_id, org=org, project=project, auth_method=auth_method, pat=pat,
        )
        failed = [t for t in missing if now is None or t not in now]
        if failed:
            click.echo(
                f"Warning: could not link #{host_id} to {_id_list(failed)}: {result.stderr.strip()}",
                err=True,
            )
        return []
    click.echo(f"Linked (Related): {_id_list(missing)}", err=True)
    return missing


async def add_comment(
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str = "",
    data_dir: Path,
    work_item_id: int,
    text: str,
    resolve_mentions_flag: bool = True,
    strict_mentions: bool = False,
    dry_run: bool = False,
) -> dict:
    """Post a comment on an ADO work item and refresh local JSONL store.

    ``#ID`` becomes a work item mention plus a Related link to that item, as
    in the web UI. With ``strict_mentions``, an unresolved or ambiguous
    @mention, or a ``#ID`` that names no work item, aborts before anything is
    posted.

    Returns the normalized JSONL record for the work item.
    """
    if dry_run:
        click.echo(f"Would add comment to work item #{work_item_id}:\n{_preview(text)}")
        return {}

    mentioned: list[int] = []
    if resolve_mentions_flag:
        text, mentioned = await _resolve_comment_mentions(
            text, org=org, auth_method=auth_method, pat=pat,
            strict_mentions=strict_mentions, not_done="Comment not posted",
        )

    body = json.dumps({"text": text})

    result = await run_operation(
        auth_method, OP_ADD_COMMENT,
        org=org, project=project, pat=pat,
        work_item_id=work_item_id,
        body=body,
        content_type="application/json",
    )
    if result.returncode == 0:
        await link_mentioned_work_items(work_item_id, mentioned, org=org, project=project,
                                        auth_method=auth_method, pat=pat)

    return await _check_and_refetch(result, f"adding comment to #{work_item_id}",
                                    work_item_id, org=org, project=project,
                                    auth_method=auth_method, pat=pat, data_dir=data_dir)


async def edit_comment(
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str = "",
    data_dir: Path,
    work_item_id: int,
    comment_id: int,
    text: str,
    resolve_mentions_flag: bool = True,
    strict_mentions: bool = False,
    dry_run: bool = False,
) -> dict:
    """Replace the text of a work item comment and refresh local JSONL store.

    @mentions and ``#ID`` mentions resolve as in :func:`add_comment`; with
    ``strict_mentions``, an unresolved or ambiguous one aborts before anything
    is changed.

    Returns the normalized JSONL record for the work item.
    """
    if dry_run:
        click.echo(f"Would edit comment {comment_id} on work item #{work_item_id}:\n{_preview(text)}")
        return {}

    mentioned: list[int] = []
    if resolve_mentions_flag:
        text, mentioned = await _resolve_comment_mentions(
            text, org=org, auth_method=auth_method, pat=pat,
            strict_mentions=strict_mentions, not_done="Comment not edited",
        )

    body = json.dumps({"text": text})

    result = await run_operation(
        auth_method, OP_EDIT_COMMENT,
        org=org, project=project, pat=pat,
        work_item_id=work_item_id,
        comment_id=comment_id,
        body=body,
        content_type="application/json",
    )
    if result.returncode == 0:
        await link_mentioned_work_items(work_item_id, mentioned, org=org, project=project,
                                        auth_method=auth_method, pat=pat)

    return await _check_and_refetch(result, f"editing comment {comment_id} on #{work_item_id}",
                                    work_item_id, org=org, project=project,
                                    auth_method=auth_method, pat=pat, data_dir=data_dir)


def _preview(text: str) -> str:
    return text[:200] + ("…" if len(text) > 200 else "")


async def _resolve_comment_mentions(
    text: str, *, org: str, auth_method: str, pat: str,
    strict_mentions: bool, not_done: str,
) -> tuple[str, list[int]]:
    """Resolve @mentions and #ID mentions in comment text.

    Returns the new text and the work items it mentions. Raises under
    ``strict_mentions`` on any unresolved or ambiguous mention.
    """
    res = await resolve_mention_html(text, org=org, auth_method=auth_method, pat=pat)
    _report_mentions(res)
    wi = await resolve_work_item_mentions(res.text, org=org, auth_method=auth_method, pat=pat)
    _report_work_item_mentions(wi)
    if strict_mentions and (res.unresolved or res.ambiguous):
        raise click.ClickException(
            f"{not_done}: fix the @mentions above (use the full display "
            "name or email), write &#64; for a literal @, or pass --no-mentions."
        )
    if strict_mentions and wi.unresolved:
        _raise_unresolved_work_items(wi.unresolved, not_done=not_done)
    return wi.text, wi.linked


async def add_link(
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str = "",
    data_dir: Path,
    source_id: int,
    target_id: int,
    link_type: str,
    comment: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Add a link between two ADO work items and refresh local JSONL store.

    link_type can be a friendly name (e.g. 'related', 'parent', 'child')
    or a raw ADO relation type string (e.g. 'System.LinkTypes.Related').

    Returns the normalized JSONL record for the source work item.
    """
    rel_type = LINK_TYPE_MAP.get(link_type.lower(), link_type)

    if dry_run:
        click.echo(f"Would add '{rel_type}' link from #{source_id} to #{target_id}")
        if comment:
            click.echo(f"  Comment: {comment}")
        return {}

    target_url = _build_link_url(org, project, target_id)
    value: dict[str, Any] = {
        "rel": rel_type,
        "url": target_url,
        "attributes": {},
    }
    if comment:
        value["attributes"]["comment"] = comment

    patch = [{"op": "add", "path": "/relations/-", "value": value}]
    body = json.dumps(patch)

    result = await run_operation(
        auth_method, OP_ADD_LINK,
        org=org, project=project, pat=pat,
        work_item_id=source_id,
        body=body,
        content_type="application/json-patch+json",
    )

    return await _check_and_refetch(result, f"adding link from #{source_id} to #{target_id}",
                                    source_id, org=org, project=project,
                                    auth_method=auth_method, pat=pat, data_dir=data_dir)


async def remove_link(
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str = "",
    data_dir: Path,
    source_id: int,
    target_id: int,
    link_type: str,
    dry_run: bool = False,
) -> dict:
    """Remove a link between two ADO work items and refresh local JSONL store.

    Fetches the source work item to find the matching relation index, then
    sends a JSON Patch remove operation.

    Returns the normalized JSONL record for the source work item.
    """
    rel_type = LINK_TYPE_MAP.get(link_type.lower(), link_type)

    show_result = await run_operation(
        auth_method, OP_SHOW,
        org=org, project=project, pat=pat,
        work_item_id=source_id,
    )
    if show_result.returncode != 0:
        click.echo(f"Error fetching work item #{source_id}: {show_result.stderr}", err=True)
        raise SystemExit(1)

    try:
        item = show_result.parse_json()
    except (json.JSONDecodeError, ValueError):
        click.echo(f"Error: invalid response for work item #{source_id}", err=True)
        raise SystemExit(1)

    relations = item.get("relations") or []
    target_suffix = f"/{target_id}"
    match_index = None
    for i, rel in enumerate(relations):
        if rel.get("rel") == rel_type and rel.get("url", "").endswith(target_suffix):
            match_index = i
            break

    if match_index is None:
        click.echo(
            f"Error: no '{rel_type}' link from #{source_id} to #{target_id} found",
            err=True,
        )
        raise SystemExit(1)

    if dry_run:
        click.echo(f"Would remove '{rel_type}' link from #{source_id} to #{target_id}")
        return {}

    patch = [{"op": "remove", "path": f"/relations/{match_index}"}]
    body = json.dumps(patch)

    result = await run_operation(
        auth_method, OP_ADD_LINK,
        org=org, project=project, pat=pat,
        work_item_id=source_id,
        body=body,
        content_type="application/json-patch+json",
    )

    return await _check_and_refetch(result, f"removing link from #{source_id} to #{target_id}",
                                    source_id, org=org, project=project,
                                    auth_method=auth_method, pat=pat, data_dir=data_dir)


async def _check_and_refetch(
    result: "CommandResult",
    error_label: str,
    item_id: int,
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str,
    data_dir: Path,
) -> dict:
    """Check command result for errors, then refetch and merge into JSONL."""
    if result.returncode != 0:
        click.echo(f"Error {error_label}: {result.stderr}", err=True)
        raise SystemExit(1)
    return await _refetch_and_merge(item_id, org=org, project=project,
                                    auth_method=auth_method, pat=pat, data_dir=data_dir)


async def _refetch_and_merge(
    item_id: int,
    *,
    org: str,
    project: str,
    auth_method: str,
    pat: str,
    data_dir: Path,
) -> dict:
    """Re-fetch a work item and merge it into the local JSONL store."""
    from ado_search.sync_workitems import fetch_item

    semaphore = asyncio.Semaphore(1)
    record = await fetch_item(
        item_id,
        auth_method=auth_method,
        org=org,
        project=project,
        pat=pat,
        semaphore=semaphore,
    )

    if isinstance(record, str):
        click.echo(f"Warning: Item #{item_id} was modified but re-fetch failed: {record}", err=True)
        return {"id": item_id}

    wi_jsonl = data_dir / "work-items.jsonl"
    finalize_jsonl(wi_jsonl, {record["id"]: record}, key="id", sort_key="id", is_incremental=True)
    return record
