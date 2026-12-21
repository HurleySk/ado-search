import asyncio
import json
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import click
import pytest

from ado_search.runner import CommandResult
from ado_search.write_workitems import (
    _find_work_item_mentions,
    add_comment,
    create_work_item,
    edit_comment,
    mention_link_comment,
    resolve_work_item_mentions,
    update_work_item,
)

ORG = "https://dev.azure.com/co"
RELATED = "System.LinkTypes.Related"


def _ok(data):
    return CommandResult(["mock"], 0, json.dumps(data), "")


def _fail(stderr):
    return CommandResult(["mock"], 1, "", stderr)


def _anchor(item_id, project="Wave%203"):
    return (f'<a href="{ORG}/{project}/_workitems/edit/{item_id}/" '
            f'data-vss-mention="version:1.0">#{item_id}</a>')


class FakeAdo:
    """Answers run_operation calls the way ADO would for a few work items."""

    def __init__(self, items=None, related=(), field_types=None, me="Sam Hurley (CTR)",
                 fail_link=False, related_after_fail=()):
        self.items = items if items is not None else {77672: "Wave 3"}
        self.related = list(related)
        self.field_types = field_types or {}
        self.me = me
        self.fail_link = fail_link
        self.related_after_fail = list(related_after_fail)
        self.ops = []
        self.writes = []
        self.link_patches = []

    async def __call__(self, *args, **kwargs):
        op = args[1]
        self.ops.append(op)
        if op == "get-fields":
            wid = kwargs["work_item_id"]
            if wid in self.items:
                return _ok({"id": wid, "fields": {"System.TeamProject": self.items[wid]}})
            return _fail("HTTP 404 for get-fields: TF401232: Work item does not exist")
        if op == "show":
            rels = [{"rel": RELATED, "url": f"{ORG}/guid/_apis/wit/workItems/{t}"} for t in self.related]
            rels.append({"rel": "AttachedFile", "url": f"{ORG}/_apis/wit/attachments/x"})
            return _ok({"id": kwargs["work_item_id"], "relations": rels})
        if op == "connection-data":
            return _ok({"authenticatedUser": {"id": "me-id", "providerDisplayName": self.me}})
        if op == "field-def":
            ref = unquote(kwargs["url"].split("/_apis/wit/fields/")[1].split("?")[0])
            return _ok({"referenceName": ref, "type": self.field_types.get(ref, "string")})
        if op == "add-link":
            self.link_patches.append((kwargs["work_item_id"], json.loads(kwargs["body"])))
            if self.fail_link:
                self.related = list(self.related_after_fail)
                return _fail("HTTP 400 for add-link: boom")
            return _ok({"id": kwargs["work_item_id"]})
        if op in ("add-comment", "edit-comment", "update", "create"):
            self.writes.append((op, json.loads(kwargs["body"]) if kwargs.get("body") else None))
            return _ok({"id": kwargs.get("work_item_id") or 500})
        raise AssertionError(f"unexpected operation {op}")


def _as_async(fake):
    async def side_effect(*args, **kwargs):
        return await fake(*args, **kwargs)
    return side_effect


def _run(fake, coro_fn, **kwargs):
    with patch("ado_search.write_workitems.run_operation", new_callable=AsyncMock,
               side_effect=_as_async(fake)), \
         patch("ado_search.write_workitems._refetch_and_merge", new_callable=AsyncMock,
               return_value={"id": kwargs.get("work_item_id", 500)}):
        return asyncio.run(coro_fn(org=ORG, project="Wave 3", auth_method="pat", pat="fake", **kwargs))


# -- finding #ID --


def test_find_work_item_mentions_plain_text():
    assert _find_work_item_mentions("Blocked on #77672: no status yet.") == [(11, 17, 77672)]


@pytest.mark.parametrize("text", [
    "literal &#35;77672",
    "an at sign &#64; and a quote &#8217;",
    _anchor(77672),
    '<span style="color:#000000">x</span>',
    "C#12 and abc#12",
    "##12",
    "#12abc",
    "<code>#77672</code>",
    "<pre>see #77672</pre>",
    "https://x/page/#12",
    "no numbers # here",
])
def test_find_work_item_mentions_skips(text):
    assert _find_work_item_mentions(text) == []


def test_find_work_item_mentions_in_html_text_and_punctuation():
    found = _find_work_item_mentions("<p>(#1), #22.</p><div>#333</div>")
    assert [i for _, _, i in found] == [1, 22, 333]


# -- resolving #ID --


def test_resolve_work_item_mentions_matches_web_ui_html():
    fake = FakeAdo(items={77672: "Wave 3", 9: "Other Proj"})
    with patch("ado_search.write_workitems.run_operation", new_callable=AsyncMock, side_effect=_as_async(fake)):
        res = asyncio.run(resolve_work_item_mentions(
            "Blocked on #77672 and #9, not #404; again #77672.", org=ORG, auth_method="pat", pat="x",
        ))
    assert res.text == (
        f"Blocked on {_anchor(77672)} and {_anchor(9, 'Other%20Proj')}, not #404; again {_anchor(77672)}."
    )
    assert res.linked == [77672, 9]
    assert res.unresolved == [404]
    assert fake.ops.count("get-fields") == 3


def test_resolve_work_item_mentions_no_candidates_makes_no_calls():
    fake = FakeAdo()
    with patch("ado_search.write_workitems.run_operation", new_callable=AsyncMock, side_effect=_as_async(fake)):
        res = asyncio.run(resolve_work_item_mentions("nothing here", org=ORG, auth_method="pat", pat="x"))
    assert res.text == "nothing here"
    assert fake.ops == []


def test_mention_link_comment_matches_web_ui():
    assert mention_link_comment("Jane Doe (CTR)", 77672, 77674) == (
        "Jane Doe (CTR) mentioned work item #77672 in #77674"
    )
    assert mention_link_comment("", 1, 2) == "Mentioned work item #1 in #2"


# -- comments --


def test_add_comment_posts_anchor_then_links_related(tmp_path, capsys):
    fake = FakeAdo()
    _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674,
         text="Blocked on #77672: prd has no status yet.", strict_mentions=True)
    assert fake.writes == [("add-comment", {"text": f"Blocked on {_anchor(77672)}: prd has no status yet."})]
    assert fake.ops.index("add-comment") < fake.ops.index("add-link")
    host, patch_ops = fake.link_patches[0]
    assert host == 77674
    assert patch_ops == [{
        "op": "add",
        "path": "/relations/-",
        "value": {
            "rel": RELATED,
            "url": f"{ORG}/_apis/wit/workItems/77672",
            "attributes": {"comment": "Sam Hurley (CTR) mentioned work item #77672 in #77674"},
        },
    }]
    assert "Linked (Related): #77672" in capsys.readouterr().err


def test_add_comment_skips_existing_related_link_and_self(tmp_path):
    fake = FakeAdo(items={77672: "Wave 3", 77674: "Wave 3", 5: "Wave 3"}, related=[77672])
    _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674,
         text="#77672, #77674 and #5")
    assert len(fake.link_patches) == 1
    _, patch_ops = fake.link_patches[0]
    assert [p["value"]["url"].rsplit("/", 1)[-1] for p in patch_ops] == ["5"]


def test_add_comment_already_linked_makes_no_link_call(tmp_path):
    fake = FakeAdo(related=[77672])
    _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674, text="see #77672")
    assert "add-link" not in fake.ops
    assert "connection-data" not in fake.ops


def test_add_comment_strict_aborts_on_unknown_work_item(tmp_path):
    fake = FakeAdo(items={})
    with pytest.raises(click.ClickException, match=r"Comment not posted: no work item #404"):
        _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674,
             text="see #404", strict_mentions=True)
    assert fake.writes == []
    assert "add-link" not in fake.ops


def test_add_comment_unknown_work_item_without_strict_posts_text(tmp_path, capsys):
    fake = FakeAdo(items={})
    _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674, text="step #2 done")
    assert fake.writes == [("add-comment", {"text": "step #2 done"})]
    assert "add-link" not in fake.ops
    assert "Could not find work item #2" in capsys.readouterr().err


def test_add_comment_no_mentions_leaves_hash_alone(tmp_path):
    fake = FakeAdo()
    _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674,
         text="see #77672", resolve_mentions_flag=False)
    assert fake.ops == ["add-comment"]
    assert fake.writes == [("add-comment", {"text": "see #77672"})]


def test_add_comment_failed_post_does_not_link(tmp_path):
    fake = FakeAdo()

    async def side_effect(*args, **kwargs):
        if args[1] == "add-comment":
            return _fail("HTTP 500")
        return await fake(*args, **kwargs)

    with pytest.raises(SystemExit):
        _run(side_effect, add_comment, data_dir=tmp_path, work_item_id=77674, text="see #77672")
    assert "add-link" not in fake.ops


def test_add_comment_link_failure_warns_but_keeps_comment(tmp_path, capsys):
    fake = FakeAdo(fail_link=True)
    result = _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674, text="see #77672")
    assert result == {"id": 77674}
    assert "could not link #77674 to #77672" in capsys.readouterr().err


def test_add_comment_link_failure_when_ado_linked_it_meanwhile_is_quiet(tmp_path, capsys):
    fake = FakeAdo(fail_link=True, related_after_fail=[77672])
    _run(fake, add_comment, data_dir=tmp_path, work_item_id=77674, text="see #77672")
    assert "could not link" not in capsys.readouterr().err


def test_add_comment_resolves_people_and_work_items_together(tmp_path):
    fake = FakeAdo()

    async def side_effect(*args, **kwargs):
        if args[1] == "identity-lookup":
            return _ok({"results": [{"identities": [
                {"localId": "id-j", "displayName": "Jane Doe (CTR)", "mail": "jane@co.com"},
            ]}]})
        return await fake(*args, **kwargs)

    _run(side_effect, add_comment, data_dir=tmp_path, work_item_id=77674,
         text="@Jane Doe (CTR), blocked on #77672", strict_mentions=True)
    assert fake.writes[0][1]["text"] == (
        '<a href="#" data-vss-mention="version:2.0,id-j">@Jane Doe (CTR)</a>, '
        f"blocked on {_anchor(77672)}"
    )
    assert len(fake.link_patches) == 1


def test_edit_comment_converts_and_links(tmp_path):
    fake = FakeAdo()
    _run(fake, edit_comment, data_dir=tmp_path, work_item_id=77674, comment_id=5,
         text="Blocked on #77672.", strict_mentions=True)
    assert fake.writes == [("edit-comment", {"text": f"Blocked on {_anchor(77672)}."})]
    assert fake.link_patches[0][0] == 77674


def test_edit_comment_keeps_existing_anchor_and_does_not_relink(tmp_path):
    fake = FakeAdo()
    text = f"Blocked on {_anchor(77672)}."
    _run(fake, edit_comment, data_dir=tmp_path, work_item_id=77674, comment_id=5, text=text)
    assert fake.writes == [("edit-comment", {"text": text})]
    assert fake.ops == ["edit-comment"]


# -- work item fields --


def _patch_fields(body):
    return {op["path"].split("/fields/")[1]: op["value"] for op in body if op["path"].startswith("/fields/")}


def test_update_description_mentions_link(tmp_path):
    fake = FakeAdo()
    _run(fake, update_work_item, data_dir=tmp_path, work_item_id=77674,
         field_values={"System.Description": "<div>Needs #77672</div>", "System.Title": "Fix #77672"},
         strict_mentions=True)
    fields = _patch_fields(fake.writes[0][1])
    assert fields["System.Description"] == f"<div>Needs {_anchor(77672)}</div>"
    assert fields["System.Title"] == "Fix #77672"
    assert "field-def" not in fake.ops
    assert fake.link_patches[0][0] == 77674


def test_update_custom_html_field_is_checked_with_ado(tmp_path):
    fake = FakeAdo(field_types={"Custom.Notes": "html", "Custom.Code": "string"})
    _run(fake, update_work_item, data_dir=tmp_path, work_item_id=77674,
         field_values={"Custom.Notes": "see #77672", "Custom.Code": "#77672"})
    fields = _patch_fields(fake.writes[0][1])
    assert fields["Custom.Notes"] == f"see {_anchor(77672)}"
    assert fields["Custom.Code"] == "#77672"
    assert fake.ops.count("field-def") == 2


def test_update_strict_aborts_before_writing(tmp_path):
    fake = FakeAdo(items={})
    with pytest.raises(click.ClickException, match="Work item not updated"):
        _run(fake, update_work_item, data_dir=tmp_path, work_item_id=77674,
             field_values={"System.Description": "see #404"}, strict_mentions=True)
    assert fake.writes == []


def test_update_no_mentions_flag(tmp_path):
    fake = FakeAdo()
    _run(fake, update_work_item, data_dir=tmp_path, work_item_id=77674,
         field_values={"System.Description": "see #77672"}, resolve_mentions_flag=False)
    assert fake.ops == ["update"]


def test_create_links_new_item_to_mentions(tmp_path):
    fake = FakeAdo()
    _run(fake, create_work_item, data_dir=tmp_path, work_item_type="Task", title="New",
         field_values={"Microsoft.VSTS.Common.AcceptanceCriteria": "after #77672"})
    fields = _patch_fields(fake.writes[0][1])
    assert fields["Microsoft.VSTS.Common.AcceptanceCriteria"] == f"after {_anchor(77672)}"
    host, patch_ops = fake.link_patches[0]
    assert host == 500
    assert patch_ops[0]["value"]["attributes"]["comment"] == (
        "Sam Hurley (CTR) mentioned work item #77672 in #500"
    )


def test_create_dry_run_makes_no_calls(tmp_path):
    fake = FakeAdo()
    _run(fake, create_work_item, data_dir=tmp_path, work_item_type="Task", title="New",
         field_values={"System.Description": "after #77672"}, dry_run=True)
    assert fake.ops == []
