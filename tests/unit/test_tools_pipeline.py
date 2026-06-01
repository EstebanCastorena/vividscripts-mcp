"""KAN-133 — generate_video_end_to_end (single-call story→video orchestrator)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from vividscripts_mcp.adapters.mock import MockBackend
from vividscripts_mcp.models import EndToEndSubmission, ProjectSettings
from vividscripts_mcp.oauth.bearer import UserClaims
from vividscripts_mcp.oauth.context import AuthRequired, set_user_claims
from vividscripts_mcp.tools.media import make_check_job_tool
from vividscripts_mcp.tools.pipeline import make_generate_video_end_to_end_tool

_STORY = "A lighthouse keeper hears knocking.\n\nThe door was never built.\n\nDawn never came."


def _claims(sub: str = "user-alpha") -> UserClaims:
    return UserClaims(sub=sub, client_id="c", scope=None, jti="j", exp=9999999999, iat=1)


@pytest.fixture
def backend() -> MockBackend:
    return MockBackend(base_url="https://app.vividscripts.test")


@pytest.fixture
def _auth() -> Iterator[None]:
    set_user_claims(_claims())
    yield
    set_user_claims(None)


# --- the immediate submission handle ---------------------------------------


def test_returns_submission_handle(backend: MockBackend, _auth: None) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY)
    assert isinstance(sub, EndToEndSubmission)
    assert sub.project_id
    assert sub.job_id
    assert sub.job_type == "generate_video_end_to_end"
    assert sub.editor_url.startswith("https://app.vividscripts.test/studio?project=")


def test_creates_a_real_pollable_project(backend: MockBackend, _auth: None) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY)
    # The project exists and is owned by the caller.
    detail = backend.get_project("user-alpha", sub.project_id)
    assert detail.project_id == sub.project_id
    # The job is pollable through the same check_job path every other job uses.
    status = make_check_job_tool(backend)(sub.job_id)
    assert status.job_type == "generate_video_end_to_end"
    assert status.status == "completed"


# --- the completeness manifest (the whole point of the ticket) -------------


def test_manifest_reports_full_completeness_on_happy_path(
    backend: MockBackend, _auth: None
) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY)
    result = make_check_job_tool(backend)(sub.job_id).result
    assert result is not None
    assert result["project_id"] == sub.project_id
    assert result["status"] == "completed"
    assert result["scene_count"] == 3  # _STORY has three blank-line paragraphs
    assert result["video_url"]
    assert result["thumbnail_url"]
    assert result["video_completeness"] == "complete"
    assert result["assets"] == {
        "music": True,
        "sfx": True,
        "thumbnail": True,
        "title_card": False,
    }
    assert result["skipped"] == []
    assert result["failures"] == []


def test_manifest_matches_get_project_view(backend: MockBackend, _auth: None) -> None:
    """The manifest's completeness signal mirrors ProjectDetail so the same
    verification code works against either (KAN-136 contract)."""
    sub = make_generate_video_end_to_end_tool(backend)(_STORY)
    manifest = make_check_job_tool(backend)(sub.job_id).result
    detail = backend.get_project("user-alpha", sub.project_id)
    assert manifest is not None
    assert detail.video_status == "ready"
    assert detail.video_completeness == manifest["video_completeness"]
    assert detail.assets.model_dump() == manifest["assets"]
    assert len(detail.scene_summaries) == manifest["scene_count"]


def test_workflow_state_completed_after_run(backend: MockBackend, _auth: None) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY)
    state = backend.get_workflow_state("user-alpha", sub.project_id)
    assert state.status == "completed"
    assert state.current_step is None


# --- skip semantics --------------------------------------------------------


def test_skip_thumbnail_drops_that_layer(backend: MockBackend, _auth: None) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY, skip=["thumbnail"])
    result = make_check_job_tool(backend)(sub.job_id).result
    assert result is not None
    assert result["thumbnail_url"] is None
    assert result["assets"]["thumbnail"] is False
    assert result["assets"]["music"] is True
    assert result["video_completeness"] == "partial"
    assert result["skipped"] == ["thumbnail"]
    # Still a finished video — an intentional skip is not a failure.
    assert result["status"] == "completed"
    assert result["video_url"]


def test_skip_all_optional_layers_yields_minimal(backend: MockBackend, _auth: None) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY, skip=["music", "sfx", "thumbnail"])
    result = make_check_job_tool(backend)(sub.job_id).result
    assert result is not None
    assert result["video_completeness"] == "minimal"
    assert result["skipped"] == ["music", "sfx", "thumbnail"]
    assert result["status"] == "completed"  # narration + images still shipped
    assert result["video_url"]


def test_skip_is_case_insensitive_and_deduped(backend: MockBackend, _auth: None) -> None:
    sub = make_generate_video_end_to_end_tool(backend)(_STORY, skip=["SFX", " sfx ", "Music"])
    result = make_check_job_tool(backend)(sub.job_id).result
    assert result is not None
    assert result["skipped"] == ["music", "sfx"]
    assert result["assets"]["sfx"] is False
    assert result["assets"]["music"] is False
    assert result["assets"]["thumbnail"] is True


def test_unknown_skip_value_rejected_before_creating_project(
    backend: MockBackend, _auth: None
) -> None:
    with pytest.raises(ValueError, match="unknown skip value") as exc:
        make_generate_video_end_to_end_tool(backend)(_STORY, skip=["animate"])
    assert "music, sfx, thumbnail" in str(exc.value)
    # Fail-loud must happen *before* any project is created — no orphan.
    assert backend.list_projects("user-alpha") == []


# --- guards ----------------------------------------------------------------


def test_requires_auth(backend: MockBackend) -> None:
    with pytest.raises(AuthRequired):
        make_generate_video_end_to_end_tool(backend)(_STORY)


def test_oversized_story_rejected(backend: MockBackend, _auth: None) -> None:
    with pytest.raises(ValueError, match="max is"):
        make_generate_video_end_to_end_tool(backend)("x" * 200_001)
    assert backend.list_projects("user-alpha") == []


def test_default_settings_applied(backend: MockBackend, _auth: None) -> None:
    """Called with no settings → the standard preset is used."""
    sub = make_generate_video_end_to_end_tool(backend)(_STORY)
    detail = backend.get_project("user-alpha", sub.project_id)
    assert detail.metadata["settings"] == ProjectSettings().model_dump()


# --- wire contract via FastMCP (schema gen + structured output) ------------


async def test_call_tool_round_trip_over_fastmcp(_auth: None) -> None:
    """Drive the tool through FastMCP's call_tool — exercises the generated
    input schema (ProjectSettings | None, list[str]) and structured output,
    then reads the manifest back via the registered check_job tool."""
    from vividscripts_mcp.server import create_mcp_server

    mcp = create_mcp_server(MockBackend(base_url="https://app.vividscripts.test"))

    _content, structured = await mcp.call_tool(
        "generate_video_end_to_end",
        {"story": _STORY, "skip": ["music"]},
    )
    assert structured["job_type"] == "generate_video_end_to_end"
    assert structured["project_id"]

    _content2, job = await mcp.call_tool("check_job", {"job_id": structured["job_id"]})
    manifest = job["result"]
    assert manifest["status"] == "completed"
    assert manifest["skipped"] == ["music"]
    assert manifest["assets"]["music"] is False
    assert manifest["video_url"]
