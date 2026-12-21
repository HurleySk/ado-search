from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote

ADO_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798"

# Operation constants — single source of truth for operation names
OP_QUERY = "query"
OP_SHOW = "show"
OP_WIKI_LIST = "wiki-list"
OP_WIKI_PAGE_LIST = "wiki-page-list"
OP_WIKI_PAGE_SHOW = "wiki-page-show"
OP_COMMENTS = "comments"
OP_UPDATES = "updates"
OP_ODATA_QUERY = "odata-query"
OP_ATTACHMENT = "attachment"
OP_CREATE = "create"
OP_UPDATE = "update"
OP_ADD_COMMENT = "add-comment"
OP_EDIT_COMMENT = "edit-comment"
OP_ADD_LINK = "add-link"
OP_UPLOAD_ATTACHMENT = "upload-attachment"
OP_IDENTITY_LOOKUP = "identity-lookup"
OP_PROJECT_LIST = "project-list"
OP_GET_FIELDS = "get-fields"
OP_CONNECTION_DATA = "connection-data"
OP_WIKI_PAGE_PUT = "wiki-page-put"
OP_WIKI_ATTACHMENT_PUT = "wiki-attachment-put"
OP_TEST_PLAN_LIST = "test-plan-list"
OP_TEST_SUITE_LIST = "test-suite-list"
OP_TEST_SUITE_CASES = "test-suite-cases"
OP_TEST_POINT_LIST = "test-point-list"
OP_TEST_RUN_LIST = "test-run-list"
OP_TEST_RESULT_LIST = "test-result-list"
OP_ANALYTICS = "analytics"
OP_FIELD_DEF = "field-def"

PROJECT_LIST_TOP = 1000

# pwsh writes redirected stdout in the console code page, which turns
# characters such as curly quotes into "?" or plain quotes.
_PS_UTF8_STDOUT = "try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch {}; "


@dataclass
class OperationDef:
    """Defines an ADO REST API operation."""
    method: str = "GET"
    # URL path template — interpolated with resolve_url kwargs
    path: str = ""
    # Extra query parameters appended to the URL
    query_params: list[str] = field(default_factory=list)
    # If True, the 'url' kwarg is used as-is (e.g., OData)
    raw_url: bool = False
    # If True, the request has a JSON body (only for POST operations)
    has_body: bool = False
    # For az CLI: use az rest (True) or a specific az subcommand (False)
    use_az_rest: bool = True
    # For az CLI non-rest: the subcommand parts
    az_cli_cmd: list[str] = field(default_factory=list)
    # For az CLI non-rest: builds extra args from kwargs (org, project already handled)
    az_cli_args: Callable[..., list[str]] | None = None
    # For az CLI non-rest: whether to include --project in the command
    az_cli_include_project: bool = True
    # For az rest: pass query_params via --url-parameters instead of query string
    az_rest_url_parameters: bool = False


def _resolve_url(op: OperationDef, *, org: str, project: str, **kwargs) -> str:
    """Build the full API URL from an operation definition."""
    if op.raw_url:
        return kwargs.get("url", "")

    url_project = quote(project or "", safe="")
    url_wiki = quote(kwargs.get("wiki") or "", safe="")
    work_item_id = kwargs.get("work_item_id", "")
    comment_id = kwargs.get("comment_id", "")
    work_item_type = kwargs.get("work_item_type", "")
    path = kwargs.get("path", "")

    api_path = (
        op.path
        .replace("{url_project}", url_project)
        .replace("{url_wiki}", url_wiki)
        .replace("{work_item_id}", str(work_item_id))
        .replace("{comment_id}", str(comment_id))
        .replace("{work_item_type}", quote(str(work_item_type), safe=""))
        .replace("{plan_id}", str(kwargs.get("plan_id") or ""))
        .replace("{suite_id}", str(kwargs.get("suite_id") or ""))
        .replace("{run_id}", str(kwargs.get("run_id") or ""))
    )

    api_url = f"{org}/{api_path}"

    # Build query params
    params = list(op.query_params)
    if "{path}" in " ".join(op.query_params):
        params = [p.replace("{path}", quote(path or "", safe="/")) for p in params]
    if "{encoded_path}" in " ".join(op.query_params):
        params = [p.replace("{encoded_path}", quote(path or "", safe="")) for p in params]
    # Caller-supplied "name=value" pairs, already URL-encoded (paging tokens, filters)
    params.extend(kwargs.get("params") or [])

    if params:
        api_url += "?" + "&".join(params)

    return api_url


OPERATIONS: dict[str, OperationDef] = {
    OP_QUERY: OperationDef(
        method="POST",
        path="{url_project}/_apis/wit/wiql",
        query_params=["api-version=7.1"],
        has_body=True,
        use_az_rest=False,
        az_cli_cmd=["boards", "query"],
        az_cli_args=lambda wiql, **_: ["--wiql", wiql],
    ),
    OP_SHOW: OperationDef(
        path="{url_project}/_apis/wit/workitems/{work_item_id}",
        query_params=["$expand=all", "api-version=7.1"],
        use_az_rest=False,
        az_cli_cmd=["boards", "work-item", "show"],
        az_cli_args=lambda work_item_id, **_: ["--id", str(work_item_id)],
        az_cli_include_project=False,
    ),
    OP_WIKI_LIST: OperationDef(
        path="{url_project}/_apis/wiki/wikis",
        query_params=["api-version=7.1"],
        use_az_rest=False,
        az_cli_cmd=["devops", "wiki", "list"],
        az_cli_args=lambda **_: [],
    ),
    OP_WIKI_PAGE_LIST: OperationDef(
        path="{url_project}/_apis/wiki/wikis/{url_wiki}/pages",
        query_params=["path=/", "recursionLevel=full", "api-version=7.1"],
        az_rest_url_parameters=True,
    ),
    OP_WIKI_PAGE_SHOW: OperationDef(
        path="{url_project}/_apis/wiki/wikis/{url_wiki}/pages",
        query_params=["path={path}", "includeContent=true", "api-version=7.1"],
        az_rest_url_parameters=True,
    ),
    OP_UPDATES: OperationDef(
        path="{url_project}/_apis/wit/workitems/{work_item_id}/updates",
        query_params=["api-version=7.1"],
    ),
    OP_COMMENTS: OperationDef(
        path="{url_project}/_apis/wit/workitems/{work_item_id}/comments",
        query_params=["api-version=7.1-preview.4"],
        use_az_rest=False,
        az_cli_cmd=["devops", "invoke"],
        az_cli_args=lambda work_item_id, **_: [
            "--area", "wit", "--resource", "comments",
            "--route-parameters", f"id={work_item_id}",
            "--api-version", "7.1-preview.4",
        ],
        az_cli_include_project=False,
    ),
    OP_ODATA_QUERY: OperationDef(
        raw_url=True,
    ),
    OP_ATTACHMENT: OperationDef(
        raw_url=True,
    ),
    OP_CREATE: OperationDef(
        method="POST",
        path="{url_project}/_apis/wit/workitems/${work_item_type}",
        query_params=["api-version=7.1"],
        has_body=True,
        use_az_rest=False,
        az_cli_cmd=["boards", "work-item", "create"],
        az_cli_args=lambda title, work_item_type, fields=None, **_: [
            "--title", title, "--type", work_item_type,
            *(["--fields", *fields] if fields else []),
        ],
    ),
    OP_UPDATE: OperationDef(
        method="PATCH",
        path="{url_project}/_apis/wit/workitems/{work_item_id}",
        query_params=["api-version=7.1"],
        has_body=True,
        use_az_rest=False,
        az_cli_cmd=["boards", "work-item", "update"],
        az_cli_args=lambda work_item_id, title=None, fields=None, **_: [
            "--id", str(work_item_id),
            *(["--title", title] if title else []),
            *(["--fields", *fields] if fields else []),
        ],
        az_cli_include_project=False,
    ),
    OP_ADD_COMMENT: OperationDef(
        method="POST",
        path="{url_project}/_apis/wit/workitems/{work_item_id}/comments",
        query_params=["api-version=7.1-preview.4"],
        has_body=True,
    ),
    OP_EDIT_COMMENT: OperationDef(
        method="PATCH",
        path="{url_project}/_apis/wit/workItems/{work_item_id}/comments/{comment_id}",
        query_params=["api-version=7.1-preview.4"],
        has_body=True,
    ),
    OP_ADD_LINK: OperationDef(
        method="PATCH",
        path="{url_project}/_apis/wit/workitems/{work_item_id}",
        query_params=["api-version=7.1"],
        has_body=True,
    ),
    OP_UPLOAD_ATTACHMENT: OperationDef(
        method="POST",
        path="{url_project}/_apis/wit/attachments",
        query_params=["fileName={path}", "api-version=7.1"],
        has_body=True,
    ),
    OP_IDENTITY_LOOKUP: OperationDef(
        method="POST",
        path="_apis/IdentityPicker/Identities",
        query_params=["api-version=5.1-preview.1"],
        has_body=True,
    ),
    OP_PROJECT_LIST: OperationDef(
        path="_apis/projects",
        query_params=[f"$top={PROJECT_LIST_TOP}", "api-version=7.1"],
    ),
    OP_GET_FIELDS: OperationDef(
        path="_apis/wit/workitems/{work_item_id}",
        query_params=["api-version=7.1"],
    ),
    OP_CONNECTION_DATA: OperationDef(
        path="_apis/connectionData",
        query_params=["api-version=7.1-preview"],
    ),
    # The operations below run through request_full (headers needed for
    # continuation tokens and the wiki ETag), never through az rest.
    OP_WIKI_PAGE_PUT: OperationDef(
        method="PUT",
        path="{url_project}/_apis/wiki/wikis/{url_wiki}/pages",
        query_params=["path={path}", "api-version=7.1"],
        has_body=True,
    ),
    # Body is the file's bytes base64-encoded as text, sent as application/octet-stream.
    OP_WIKI_ATTACHMENT_PUT: OperationDef(
        method="PUT",
        path="{url_project}/_apis/wiki/wikis/{url_wiki}/attachments",
        query_params=["name={encoded_path}", "api-version=7.1"],
        has_body=True,
    ),
    OP_TEST_PLAN_LIST: OperationDef(
        path="{url_project}/_apis/testplan/plans",
        query_params=["includePlanDetails=true", "api-version=7.1"],
    ),
    OP_TEST_SUITE_LIST: OperationDef(
        path="{url_project}/_apis/testplan/Plans/{plan_id}/suites",
        query_params=["expand=defaultTesters", "api-version=7.1"],
    ),
    OP_TEST_SUITE_CASES: OperationDef(
        path="{url_project}/_apis/testplan/Plans/{plan_id}/Suites/{suite_id}/TestCase",
        query_params=["returnIdentityRef=true", "expand=true", "api-version=7.1"],
    ),
    OP_TEST_POINT_LIST: OperationDef(
        path="{url_project}/_apis/testplan/Plans/{plan_id}/Suites/{suite_id}/TestPoint",
        query_params=["includePointDetails=true", "returnIdentityRef=true", "api-version=7.1"],
    ),
    OP_TEST_RUN_LIST: OperationDef(
        path="{url_project}/_apis/test/runs",
        query_params=["includeRunDetails=true", "api-version=7.1"],
    ),
    OP_TEST_RESULT_LIST: OperationDef(
        path="{url_project}/_apis/test/Runs/{run_id}/results",
        query_params=["detailsToInclude=WorkItems", "api-version=7.1"],
    ),
    # Analytics OData (analytics.dev.azure.com); the caller builds the full URL.
    OP_ANALYTICS: OperationDef(
        raw_url=True,
    ),
    # Work item field definition (_apis/wit/fields/{ref}); the caller builds the full URL.
    OP_FIELD_DEF: OperationDef(
        raw_url=True,
    ),
}


def build_az_cli_command(
    operation: str,
    *,
    org: str,
    project: str,
    wiql: str | None = None,
    work_item_id: int | None = None,
    wiki: str | None = None,
    path: str | None = None,
    url: str | None = None,
    work_item_type: str | None = None,
    title: str | None = None,
    fields: list[str] | None = None,
    body: str | bytes | None = None,
    content_type: str | None = None,
    comment_id: int | None = None,
) -> list[str]:
    op = OPERATIONS.get(operation)
    if op is None:
        raise ValueError(f"Unknown operation: {operation}")

    kwargs = dict(wiql=wiql, work_item_id=work_item_id, wiki=wiki, path=path, url=url,
                  work_item_type=work_item_type, title=title, fields=fields,
                  comment_id=comment_id)

    # Operations that use specific az CLI subcommands
    if not op.use_az_rest and op.az_cli_args is not None:
        cmd = ["az", *op.az_cli_cmd, *op.az_cli_args(**kwargs), "--org", org]
        if op.az_cli_include_project:
            cmd.extend(["--project", project])
        cmd.extend(["--output", "json"])
        return cmd

    # Operations that use az rest
    api_url = _resolve_url(op, org=org, project=project, **kwargs)

    # Some operations pass query params via --url-parameters instead of query string
    if op.az_rest_url_parameters:
        url_project = quote(project or "", safe="")
        url_wiki = quote(wiki or "", safe="")
        base_url = f"{org}/{url_project}/_apis/wiki/wikis/{url_wiki}/pages"
        url_params = [p.replace("{path}", path or "") for p in op.query_params]
        return ["az", "rest", "--method", "get",
                "--resource", ADO_RESOURCE_ID,
                "--url", base_url,
                "--url-parameters", *url_params,
                "--output", "json"]

    cmd = ["az", "rest", "--method", op.method.lower(),
           "--resource", ADO_RESOURCE_ID,
           "--url", api_url]
    if body is not None:
        cmd.extend(["--body", body if isinstance(body, str) else body.decode("utf-8")])
    if content_type:
        cmd.extend(["--headers", f"Content-Type={content_type}"])
    cmd.extend(["--output", "json"])
    return cmd


def build_powershell_command(
    operation: str,
    *,
    org: str,
    project: str,
    wiql: str | None = None,
    work_item_id: int | None = None,
    wiki: str | None = None,
    path: str | None = None,
    url: str | None = None,
    work_item_type: str | None = None,
    body: str | bytes | None = None,
    content_type: str | None = None,
    comment_id: int | None = None,
    **_extra,
) -> list[str]:
    op = OPERATIONS.get(operation)
    if op is None:
        raise ValueError(f"Unknown operation: {operation}")

    token_expr = f"(Get-AzAccessToken -ResourceUrl '{ADO_RESOURCE_ID}').Token"
    ct = content_type or "application/json"
    headers = f'@{{Authorization = "Bearer $token"; "Content-Type" = "{ct}"}}'

    api_url = _resolve_url(op, org=org, project=project, wiki=wiki, path=path,
                           work_item_id=work_item_id, url=url,
                           work_item_type=work_item_type, comment_id=comment_id)

    # Escape for PowerShell
    if op.raw_url:
        safe_url = _escape_ps(api_url)
    else:
        safe_url = api_url  # already URL-encoded, no PS escaping needed

    method = op.method.capitalize()  # Get, Post, Patch

    if body is not None:
        body_str = body.decode("utf-8") if isinstance(body, bytes) else body
        escaped_body = _escape_ps(body_str)
        script = (
            f"$token = {token_expr}; "
            f"$headers = {headers}; "
            f"$body = '{escaped_body}'; "
            f"Invoke-RestMethod -Uri '{safe_url}' -Method {method} -Headers $headers -Body $body | ConvertTo-Json -Depth 10"
        )
    elif op.has_body and operation == OP_QUERY:
        wiql_body = '{{"query": "{wiql}"}}'.replace("{wiql}", _escape_ps(wiql))
        script = (
            f"$token = {token_expr}; "
            f"$headers = {headers}; "
            f"$body = '{wiql_body}'; "
            f"Invoke-RestMethod -Uri '{safe_url}' -Method Post -Headers $headers -Body $body | ConvertTo-Json -Depth 10"
        )
    else:
        script = (
            f"$token = {token_expr}; "
            f"$headers = {headers}; "
            f"Invoke-RestMethod -Uri '{safe_url}' -Method Get -Headers $headers | ConvertTo-Json -Depth 10"
        )

    return ["pwsh", "-NoProfile", "-Command", _PS_UTF8_STDOUT + script]


def _escape_ps(s: str | None) -> str:
    if s is None:
        return ""
    return s.replace('"', '`"').replace("'", "''")


def build_command(operation: str, auth_method: str, **kwargs) -> list[str]:
    """Dispatch to az-cli or PowerShell command builder based on auth method."""
    if auth_method == "az-cli":
        return build_az_cli_command(operation, **kwargs)
    if auth_method == "pat":
        raise ValueError("PAT auth uses direct HTTP, not shell commands. Use pat_request() instead.")
    return build_powershell_command(operation, **kwargs)


def get_pat(config: dict | None = None) -> str:
    """Get PAT from env var or config. Env var takes precedence."""
    import os
    pat = os.environ.get("ADO_PAT", "")
    if not pat and config:
        pat = config.get("auth", {}).get("pat", "")
    if not pat:
        raise ValueError("No PAT found. Set ADO_PAT env var or auth.pat in config.toml")
    return pat


def pat_request(
    operation: str,
    *,
    org: str,
    project: str,
    pat: str,
    wiql: str | None = None,
    work_item_id: int | None = None,
    wiki: str | None = None,
    path: str | None = None,
    url: str | None = None,
    work_item_type: str | None = None,
    body: str | bytes | None = None,
    content_type: str | None = None,
    comment_id: int | None = None,
    **_extra,
) -> dict | list:
    """Make a direct HTTP request using PAT Basic auth. Returns parsed JSON."""
    import base64
    import json
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError

    op = OPERATIONS.get(operation)
    if op is None:
        raise ValueError(f"Unknown operation: {operation}")

    api_url = _resolve_url(op, org=org, project=project, wiki=wiki, path=path,
                           work_item_id=work_item_id, url=url,
                           work_item_type=work_item_type, comment_id=comment_id)

    creds = base64.b64encode(f":{pat}".encode()).decode()
    ct = content_type or "application/json"
    headers = {
        "Authorization": f"Basic {creds}",
        "Content-Type": ct,
    }

    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else body.encode("utf-8")
    elif op.has_body and operation == OP_QUERY:
        data = json.dumps({"query": wiql}).encode()

    method = op.method
    req = Request(api_url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} for {operation}: {e.read().decode('utf-8', errors='replace')[:500]}")


@dataclass
class FullResponse:
    """Status, lower-cased response headers and raw body text of one request."""
    status: int
    headers: dict[str, str]
    text: str


def _url_kwargs(kwargs: dict) -> dict:
    keys = ("wiki", "path", "work_item_id", "url", "work_item_type", "comment_id",
            "plan_id", "suite_id", "run_id", "params")
    return {k: kwargs[k] for k in keys if k in kwargs}


def pat_request_full(
    operation: str,
    *,
    org: str,
    project: str,
    pat: str,
    body: str | bytes | None = None,
    content_type: str | None = None,
    extra_headers: dict[str, str] | None = None,
    **kwargs,
) -> FullResponse:
    """PAT request that keeps the status and response headers. HTTP errors are returned, not raised."""
    import base64
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError

    op = OPERATIONS.get(operation)
    if op is None:
        raise ValueError(f"Unknown operation: {operation}")

    api_url = _resolve_url(op, org=org, project=project, **_url_kwargs(kwargs))
    creds = base64.b64encode(f":{pat}".encode()).decode()
    headers = {"Authorization": f"Basic {creds}", "Content-Type": content_type or "application/json"}
    headers.update(extra_headers or {})
    data = None if body is None else (body if isinstance(body, bytes) else body.encode("utf-8"))

    req = Request(api_url, data=data, headers=headers, method=op.method)
    try:
        with urlopen(req, timeout=60) as resp:
            return FullResponse(resp.status, {k.lower(): v for k, v in resp.headers.items()},
                                resp.read().decode("utf-8"))
    except HTTPError as e:
        return FullResponse(e.code, {k.lower(): v for k, v in (e.headers or {}).items()},
                            e.read().decode("utf-8", errors="replace"))


def build_full_request_command(
    operation: str,
    auth_method: str,
    *,
    org: str,
    project: str,
    body_file: Path | None = None,
    content_type: str | None = None,
    extra_headers: dict[str, str] | None = None,
    **kwargs,
) -> list[str]:
    """pwsh Invoke-WebRequest that prints {status, headers, content} as JSON.

    Used for az-cli and az-powershell auth when the caller needs response
    headers (az rest drops them). A body is read from ``body_file`` so large
    content never goes on the command line.
    """
    op = OPERATIONS.get(operation)
    if op is None:
        raise ValueError(f"Unknown operation: {operation}")

    api_url = _resolve_url(op, org=org, project=project, **_url_kwargs(kwargs))
    if auth_method == "az-powershell":
        token_expr = f"(Get-AzAccessToken -ResourceUrl '{ADO_RESOURCE_ID}').Token"
    else:
        token_expr = (
            f"(az account get-access-token --resource '{ADO_RESOURCE_ID}' "
            f"--query accessToken -o tsv).Trim()"
        )
    def sq(s: str) -> str:
        # Single-quoted PowerShell literal: only ' needs escaping (doubled).
        return "'" + str(s).replace("'", "''") + "'"

    header_items = ['Authorization = "Bearer $token"']
    for name, value in (extra_headers or {}).items():
        header_items.append(f"{sq(name)} = {sq(value)}")
    request = (
        f"Invoke-WebRequest -Uri {sq(api_url)} -Method {op.method.capitalize()} "
        f"-Headers $headers -ContentType {sq(content_type or 'application/json')} "
        "-SkipHttpErrorCheck -UseBasicParsing"
    )
    if body_file is not None:
        request += f" -InFile {sq(body_file)}"
    script = (
        f"$token = {token_expr}; "
        f"$headers = @{{{'; '.join(header_items)}}}; "
        f"$r = {request}; "
        "$h = @{}; foreach ($k in $r.Headers.Keys) { $h[$k.ToLower()] = ($r.Headers[$k] -join ', ') }; "
        "@{status = [int]$r.StatusCode; headers = $h; content = [string]$r.Content} | ConvertTo-Json -Depth 5 -Compress"
    )
    return ["pwsh", "-NoProfile", "-Command", _PS_UTF8_STDOUT + script]


def pat_download_binary(*, url: str, pat: str, dest_path: Path) -> None:
    """Download a binary file using PAT auth, streaming to disk."""
    import base64
    import shutil
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError

    creds = base64.b64encode(f":{pat}".encode()).decode()
    headers = {"Authorization": f"Basic {creds}"}
    req = Request(url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=120) as resp:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            with open(dest_path, "wb") as f:
                shutil.copyfileobj(resp, f)
    except HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} downloading {url}: {e.read().decode('utf-8', errors='replace')[:500]}")


def build_upload_command(
    url: str,
    file_path: Path,
    auth_method: str,
    content_type: str = "application/octet-stream",
) -> list[str]:
    """Build a PowerShell command to POST a binary file to an ADO endpoint.

    Uses Invoke-RestMethod -InFile so binary content is never decoded as text.
    Works for both az-powershell and az-cli auth (token sourced differently).
    """
    safe_url = url.replace("'", "''")
    safe_file = str(file_path).replace("'", "''")

    if auth_method == "az-powershell":
        token_expr = f"(Get-AzAccessToken -ResourceUrl '{ADO_RESOURCE_ID}').Token"
    else:  # az-cli
        token_expr = (
            f"(az account get-access-token --resource '{ADO_RESOURCE_ID}' "
            f"--query accessToken -o tsv).Trim()"
        )

    script = (
        f"$token = {token_expr}; "
        f"$headers = @{{Authorization = \"Bearer $token\"}}; "
        f"Invoke-RestMethod -Uri '{safe_url}' -Method Post -Headers $headers "
        f"-InFile '{safe_file}' -ContentType '{content_type}' | ConvertTo-Json -Depth 10"
    )
    return ["pwsh", "-NoProfile", "-Command", _PS_UTF8_STDOUT + script]


def build_download_command(
    url: str, dest_path: Path, auth_method: str, org: str,
) -> list[str]:
    """Build a shell command to download a binary file."""
    if auth_method == "az-cli":
        return [
            "az", "rest", "--method", "get",
            "--resource", ADO_RESOURCE_ID,
            "--url", url,
            "--output-file", str(dest_path),
        ]
    # az-powershell
    token_expr = f"(Get-AzAccessToken -ResourceUrl '{ADO_RESOURCE_ID}').Token"
    safe_url = _escape_ps(url)
    safe_dest = str(dest_path).replace("'", "''")
    script = (
        f"$token = {token_expr}; "
        f"$headers = @{{Authorization = \"Bearer $token\"}}; "
        f"Invoke-WebRequest -Uri '{safe_url}' -Headers $headers -OutFile '{safe_dest}'"
    )
    return ["pwsh", "-NoProfile", "-Command", script]
