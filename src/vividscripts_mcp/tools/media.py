"""Media-generation MCP tools (Phase 4 / KAN-69+).

Long media operations (TTS, images, SFX, music, thumbnail, animation,
video compile) are **async jobs**: a ``generate_*`` tool returns a
``job_id`` immediately; the caller polls ``check_job`` until the status
is terminal. The backend owns the actual work (a background thread
running the WorkflowManager-independent ``MediaServices`` — KAN-68) and
the per-job persistence; these tools are thin, user-scoped wrappers
over ``BackendProtocol.submit_job`` / ``check_job``.

KAN-69 ships ``generate_audio`` + ``check_job`` and establishes the
pattern; KAN-70/71/72/73 add the remaining ``generate_*`` tools as
``job_type`` variants over the same machinery.
"""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict

from vividscripts_mcp.adapters.base import BackendProtocol
from vividscripts_mcp.models import JobStatus, SoundEffectCatalog
from vividscripts_mcp.oauth.context import require_user_claims


class JobSubmission(BaseModel):
    """Returned by every ``generate_*`` tool — the handle to poll."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    job_type: str


def make_generate_audio_tool(
    backend: BackendProtocol,
) -> Callable[[str], JobSubmission]:
    """Build the ``generate_audio`` tool bound to ``backend``."""

    def generate_audio(project_id: str) -> JobSubmission:
        """Start TTS narration generation for every scene in the project.

        Returns immediately with a ``job_id`` — generation runs in the
        background. Poll ``check_job(job_id)`` until ``status`` is
        ``completed`` or ``failed``. The project must already have
        scenes (run the narration step first).

        When presenting the result, show one line:
        ``Audio job started: <job_id> — poll check_job for progress.``
        """
        user_id = require_user_claims().sub
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="generate_audio",
            params={},
        )
        return JobSubmission(job_id=job_id, job_type="generate_audio")

    return generate_audio


def make_generate_images_tool(
    backend: BackendProtocol,
) -> Callable[[str], JobSubmission]:
    """Build the ``generate_images`` tool bound to ``backend`` (KAN-70)."""

    def generate_images(project_id: str) -> JobSubmission:
        """Start image generation for every scene in the project.

        Async — returns a ``job_id`` immediately; poll ``check_job``.
        The project must already have scenes with image directions.

        Present as one line:
        ``Image job started: <job_id> — poll check_job for progress.``
        """
        user_id = require_user_claims().sub
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="generate_images",
            params={},
        )
        return JobSubmission(job_id=job_id, job_type="generate_images")

    return generate_images


def make_generate_sfx_tool(
    backend: BackendProtocol,
) -> Callable[[str], JobSubmission]:
    """Build the ``generate_sfx`` tool bound to ``backend`` (KAN-71)."""

    def generate_sfx(project_id: str) -> JobSubmission:
        """Start sound-effect analysis + generation for the project.

        Async — returns a ``job_id`` immediately; poll ``check_job``.

        Present as one line:
        ``SFX job started: <job_id> — poll check_job for progress.``
        """
        user_id = require_user_claims().sub
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="generate_sfx",
            params={},
        )
        return JobSubmission(job_id=job_id, job_type="generate_sfx")

    return generate_sfx


def make_generate_thumbnail_tool(
    backend: BackendProtocol,
) -> Callable[[str], JobSubmission]:
    """Build the ``generate_thumbnail`` tool bound to ``backend`` (KAN-72)."""

    def generate_thumbnail(project_id: str) -> JobSubmission:
        """Start YouTube-thumbnail generation for the project.

        Async — returns a ``job_id`` immediately; poll ``check_job``.

        Present as one line:
        ``Thumbnail job started: <job_id> — poll check_job for progress.``
        """
        user_id = require_user_claims().sub
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="generate_thumbnail",
            params={},
        )
        return JobSubmission(job_id=job_id, job_type="generate_thumbnail")

    return generate_thumbnail


# NOTE (post-mortem 2026-05-25, Test 2): the ``animate_scene`` tool used to
# live here. It dispatched Kling image-to-video animation as part of the MCP
# tool surface, but Kling is the cost-dominant step in the pipeline (per-
# second video-model pricing) and shouldn't be invokable by a Claude-driven
# end-to-end run by accident. The web UI's animation button still works —
# only the MCP-driven entrypoint is removed. The underlying backend
# capability (``submit_job(job_type="animate_scene", ...)``) is intentionally
# preserved so the web app and CLI tooling can keep using it; re-exposing it
# here is a one-line revert (re-add the factory + register it below).
# See [[Projects/VividScripts/Post-Mortems/2026-05-25 MCP Story-to-Video Test 2]].


def make_generate_music_tool(
    backend: BackendProtocol,
) -> Callable[[str, str], JobSubmission]:
    """Build the ``generate_music`` tool bound to ``backend`` (KAN-71, KAN-126).

    KAN-126 merged the former synchronous ``select_music`` probe into this
    tool. ``mood`` is now a required argument: the tool records it on the
    project, then starts the job — one MCP round-trip instead of two. The
    job picks a matching catalog track when one exists for the mood, or
    synthesizes a new one otherwise.
    """

    def generate_music(project_id: str, mood: str) -> JobSubmission:
        """Pick or synthesize background music for ``mood``.

        Async — returns a ``job_id`` immediately; poll ``check_job``.
        ``mood`` is a free-text descriptor (e.g. ``"dark-tension"``,
        ``"tender-hopeful"``); the backend reuses a catalog track for the
        mood when one exists or synthesizes a new one. This is the single
        entry point for music — the old ``select_music`` probe was folded
        in (KAN-126).

        Present as one line:
        ``Music job started: <job_id> — poll check_job for progress.``
        """
        user_id = require_user_claims().sub
        # Record the chosen mood on the project before submitting the job;
        # the backend's music step reads it. (Pre-KAN-126 this was a
        # separate ``select_music`` MCP call.) Raises ValueError on empty
        # mood. The catalog probe in the return value is intentionally
        # discarded — the job handles pick-or-synthesize.
        backend.select_music(user_id=user_id, project_id=project_id, mood=mood)
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="generate_music",
            params={},
        )
        return JobSubmission(job_id=job_id, job_type="generate_music")

    return generate_music


def make_compile_video_tool(
    backend: BackendProtocol,
) -> Callable[..., JobSubmission]:
    """Build the ``compile_video`` tool bound to ``backend`` (KAN-73 + KAN-130).

    KAN-130: the tool reads ``backend.check_compile_readiness`` first and
    refuses to submit when any expected audio/visual layer is missing or
    a related render job is still in flight — unless the caller passes
    the matching ``skip_*`` flag. This closes the silent-narration-only
    failure mode from the 2026-05-26 end-to-end post-mortem.
    """

    def compile_video(
        project_id: str,
        skip_music: bool = False,
        skip_sfx: bool = False,
        skip_thumbnail: bool = False,
    ) -> JobSubmission:
        """Start final video assembly (FFmpeg) for the project.

        Async — returns a ``job_id`` immediately; poll ``check_job``
        until terminal. Every scene must already have an image and
        narration audio.

        **Preconditions (KAN-130).** Refuses with ``ValueError`` when any
        optional asset layer hasn't been rendered yet — ``music`` (run
        ``generate_music``), ``sfx`` (run ``generate_sfx``), or
        ``thumbnail`` (run ``generate_thumbnail``). Pass ``skip_music``,
        ``skip_sfx``, or ``skip_thumbnail`` to proceed without a given
        layer. Also refuses while any of those render jobs is still
        ``running`` for this project — wait for it instead.

        On success ``check_job``'s ``result`` carries the compiled
        ``video_path``; the shareable editor/watch URLs are added by
        the magic-link handoff (KAN-33).

        Present as one line:
        ``Compile job started: <job_id> — poll check_job for progress.``
        """
        user_id = require_user_claims().sub

        # KAN-130 — precondition check. Asset-class names are stable
        # public vocabulary (see CompileReadiness docstring); the skip
        # flags use the same names.
        readiness = backend.check_compile_readiness(user_id=user_id, project_id=project_id)
        skipped: set[str] = set()
        if skip_music:
            skipped.add("music")
        if skip_sfx:
            skipped.add("sfx")
        if skip_thumbnail:
            skipped.add("thumbnail")

        # Running jobs are never silently skippable — the caller should
        # wait for them so the compile picks up the layer the user just
        # asked the backend to render. (If they truly want to compile
        # without it, cancel the job and skip explicitly.)
        if readiness.running:
            running = ", ".join(sorted(readiness.running))
            msg = (
                f"compile_video can't start while these render jobs are still "
                f"running for this project: {running}. Wait for them to finish, "
                "or cancel them and pass the matching skip_<asset>=True."
            )
            raise ValueError(msg)

        blocked = sorted(set(readiness.missing) - skipped)
        if blocked:
            blocked_str = ", ".join(blocked)
            hints = ", ".join(f"generate_{name}" for name in blocked)
            skips = ", ".join(f"skip_{name}=True" for name in blocked)
            msg = (
                f"compile_video preconditions not met — missing: {blocked_str}. "
                f"Run: {hints} (then poll check_job until completed), or pass "
                f"{skips} to proceed without those layers."
            )
            raise ValueError(msg)

        params: dict[str, list[str]] = {}
        if skipped:
            # Forward skips so the backend's compiler can record which
            # layers were intentionally omitted (useful for the
            # video_completeness rollup and for later audits).
            params["skip"] = sorted(skipped)
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="compile_video",
            params=params,
        )
        return JobSubmission(job_id=job_id, job_type="compile_video")

    return compile_video


# NOTE (KAN-126): the standalone ``select_music`` MCP tool was removed. On
# cold projects it was a pure probe — it always reported needs_generation=True
# and just told the caller to also run ``generate_music``, costing an extra
# round-trip every project. Its mood-recording job is now done inside
# ``generate_music(project_id, mood)`` (see above). The backend capability
# ``BackendProtocol.select_music`` is intentionally kept — generate_music calls
# it internally — so the real adapter needs no change.


def make_list_sound_effects_tool(
    backend: BackendProtocol,
) -> Callable[..., SoundEffectCatalog]:
    """Build the ``list_sound_effects`` tool bound to ``backend`` (KAN-116)."""

    def list_sound_effects(category: str | None = None) -> SoundEffectCatalog:
        """List the shared sound-effect library (synchronous).

        Use this to discover real ``path`` values before saving
        ``sound_effect_analyzer`` results: each effect you save must carry
        a ``path`` from this catalog, otherwise the engine can't resolve a
        file and the compiled video ships with no SFX for it. The library
        is the same for every project; pass ``category`` (a top-level
        folder name, e.g. ``"horror-mystery"``) to narrow the list.
        """
        user_id = require_user_claims().sub
        return backend.list_sound_effects(user_id=user_id, category=category)

    return list_sound_effects


def make_regenerate_scene_image_tool(
    backend: BackendProtocol,
) -> Callable[[str, int], JobSubmission]:
    """Build ``regenerate_scene_image`` bound to ``backend`` (KAN-79)."""

    def regenerate_scene_image(project_id: str, scene_index: int) -> JobSubmission:
        """Re-render just one scene's image from its current prompt.

        Async — returns a ``job_id`` immediately; poll ``check_job``.
        Only the target scene is regenerated; siblings are untouched.
        After ``update_scene_prompt`` this picks up the new prompt.
        """
        user_id = require_user_claims().sub
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="regenerate_scene_image",
            params={"scene_index": scene_index},
        )
        return JobSubmission(job_id=job_id, job_type="regenerate_scene_image")

    return regenerate_scene_image


def make_regenerate_scene_audio_tool(
    backend: BackendProtocol,
) -> Callable[[str, int], JobSubmission]:
    """Build ``regenerate_scene_audio`` bound to ``backend`` (KAN-79)."""

    def regenerate_scene_audio(project_id: str, scene_index: int) -> JobSubmission:
        """Re-synthesize just one scene's narration audio + word
        timestamps from its current text.

        Async — returns a ``job_id`` immediately; poll ``check_job``.
        Only the target scene is regenerated. After
        ``update_scene_text`` this picks up the new text; the scene's
        word timestamps are regenerated too (SFX timing stays correct
        on the next ``compile_video``).
        """
        user_id = require_user_claims().sub
        job_id = backend.submit_job(
            user_id=user_id,
            project_id=project_id,
            job_type="regenerate_scene_audio",
            params={"scene_index": scene_index},
        )
        return JobSubmission(job_id=job_id, job_type="regenerate_scene_audio")

    return regenerate_scene_audio


def make_check_job_tool(
    backend: BackendProtocol,
) -> Callable[[str], JobStatus]:
    """Build the ``check_job`` tool bound to ``backend``."""

    def check_job(job_id: str) -> JobStatus:
        """Poll an async media job.

        Returns ``{job_id, job_type, status, progress, result?, error?}``.
        ``status`` is one of ``queued|running|completed|failed``;
        ``progress`` is 0.0-1.0. On ``completed`` read ``result``; on
        ``failed`` read ``error``.
        """
        user_id = require_user_claims().sub
        return backend.check_job(user_id=user_id, job_id=job_id)

    return check_job


def register_media_tools(mcp: FastMCP, backend: BackendProtocol) -> None:
    """Register the Phase-4 media tools on the FastMCP server."""
    mcp.tool()(make_generate_audio_tool(backend))
    mcp.tool()(make_generate_images_tool(backend))
    mcp.tool()(make_generate_sfx_tool(backend))
    mcp.tool()(make_generate_thumbnail_tool(backend))
    # animate_scene intentionally NOT registered — see note above.
    mcp.tool()(make_generate_music_tool(backend))
    mcp.tool()(make_compile_video_tool(backend))
    # select_music tool removed (KAN-126) — folded into generate_music.
    mcp.tool()(make_list_sound_effects_tool(backend))
    mcp.tool()(make_regenerate_scene_image_tool(backend))
    mcp.tool()(make_regenerate_scene_audio_tool(backend))
    mcp.tool()(make_check_job_tool(backend))
