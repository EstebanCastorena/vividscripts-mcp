"""Single-call end-to-end pipeline tool — KAN-133.

The fine-grained ``create_project`` -> ``save_step_result`` (x16) ->
``generate_*`` (x5) -> ``compile_video`` surface is correct but
high-friction: every agent re-derives the dependency order and the
2026-05-24/25/26 end-to-end runs each got it slightly wrong (treating a
``save_step_result`` for SFX/thumbnail — the *plan* step — as "rendered",
or compiling while music was still in flight).

``generate_video_end_to_end`` collapses the whole thing into one async
job. This package is the *infrastructure* layer (the backend's
``WorkflowManager`` owns the AI orchestration server-side, with its own
AI service — it does not need Claude Code to drive each step), so the
tool itself is thin: validate, create the project, submit one composite
job, hand back the poll handle. The dependency graph, per-step retries
on transient Replicate/BFL rate limits, and the completeness manifest
all live behind ``submit_job`` / ``check_job``.

The fine-grained tools stay for advanced/repair flows; this is the
default driver.
"""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.fastmcp import FastMCP

from vividscripts_mcp.adapters.base import BackendProtocol
from vividscripts_mcp.models import (
    SKIPPABLE_ASSETS,
    EndToEndSubmission,
    ProjectSettings,
)
from vividscripts_mcp.oauth.context import require_user_claims

# Same ceiling as create_project (KAN-97 #10) — refuse a memory-exhaustion
# payload before any orchestration starts.
_MAX_STORY_CHARS = 200_000


def make_generate_video_end_to_end_tool(
    backend: BackendProtocol,
) -> Callable[..., EndToEndSubmission]:
    """Build the ``generate_video_end_to_end`` tool bound to ``backend`` (KAN-133)."""

    def generate_video_end_to_end(
        story: str,
        settings: ProjectSettings | None = None,
        skip: list[str] | None = None,
    ) -> EndToEndSubmission:
        """Create a project and render a finished video from a story in one call.

        Runs the entire slide-style pipeline server-side as a single
        async job — every AI text step (blueprint → narration → titles →
        stage directions → image directions → SFX analysis → thumbnail),
        then narration audio, scene images, music, SFX, and thumbnail, in
        dependency order, then ``compile_video``. You do **not** call
        ``save_step_result`` or the individual ``generate_*`` tools — the
        backend owns the ordering and retries transient image/audio
        provider rate limits internally.

        Returns immediately with ``project_id``, ``job_id``, and
        ``editor_url``. Poll ``check_job(job_id)`` until ``status`` is
        ``completed`` or ``failed``; the completed job's ``result`` is a
        manifest of what was bound (``video_url``, ``thumbnail_url``,
        per-layer ``assets``, ``video_completeness``, ``skipped``,
        ``failures``) so you can confirm completeness without watching
        the mp4.

        ``settings`` defaults to the standard landscape / male-voice /
        vintage-illustrated preset. ``skip`` opts out of optional layers
        — any of ``"music"``, ``"sfx"``, ``"thumbnail"``; unknown values
        are rejected. (``animate_scene`` is never part of this run.)

        Present the immediate result as plain lines, not a table::

            Project ID: <project_id>
            Job: <job_id> — poll check_job until completed
            Editor: <editor_url>
        """
        if len(story) > _MAX_STORY_CHARS:
            raise ValueError(f"story is {len(story)} chars; max is {_MAX_STORY_CHARS}")

        # Normalize + validate skips before creating anything, so a typo'd
        # opt-out fails loud instead of silently rendering a layer the
        # caller meant to skip (or vice-versa).
        skip_set = {s.strip().lower() for s in (skip or []) if s.strip()}
        unknown = sorted(skip_set - SKIPPABLE_ASSETS)
        if unknown:
            allowed = ", ".join(sorted(SKIPPABLE_ASSETS))
            raise ValueError(
                f"unknown skip value(s): {', '.join(unknown)}. skip accepts only: {allowed}."
            )

        user_id = require_user_claims().sub
        project = backend.create_project(
            user_id=user_id,
            story=story,
            settings=settings or ProjectSettings(),
        )
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project.project_id,
            job_type="generate_video_end_to_end",
            params={"skip": sorted(skip_set)},
        )
        return EndToEndSubmission(
            project_id=project.project_id,
            job_id=job_id,
            editor_url=project.editor_url,
        )

    return generate_video_end_to_end


def register_pipeline_tools(mcp: FastMCP, backend: BackendProtocol) -> None:
    """Register the KAN-133 single-call pipeline tool on the FastMCP server."""
    mcp.tool()(make_generate_video_end_to_end_tool(backend))
