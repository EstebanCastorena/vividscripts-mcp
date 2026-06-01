"""BackendProtocol — the contract every backend implementation must satisfy.

Decouples the MCP tool layer from any specific backend (VividScripts API, mock,
or any future implementation). Tools call protocol methods; the real backend
lives outside this package.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from vividscripts_mcp.models import (
    CompileReadiness,
    JobStatus,
    MusicSelection,
    ProjectDetail,
    ProjectInfo,
    ProjectSettings,
    ProjectSummary,
    PromptPayload,
    Scene,
    SoundEffectCatalog,
    StepDefinition,
    StepResultOutcome,
    WorkflowState,
)


@runtime_checkable
class BackendProtocol(Protocol):
    """Backend contract for the MCP tool layer.

    All methods accept `user_id` so the backend can scope storage and
    permissions. The MCP server extracts user_id from the OAuth Bearer token
    before dispatching.
    """

    # --- Project management -------------------------------------------------

    def create_project(
        self, user_id: str, story: str, settings: ProjectSettings
    ) -> ProjectInfo: ...

    def list_projects(self, user_id: str) -> list[ProjectSummary]: ...

    def get_project(self, user_id: str, project_id: str) -> ProjectDetail: ...

    def delete_project(self, user_id: str, project_id: str) -> None: ...

    def duplicate_project(
        self, user_id: str, project_id: str, new_name: str | None = None
    ) -> ProjectInfo: ...

    def rename_project_to_short_title(self, user_id: str, project_id: str) -> ProjectInfo:
        """Rename a project to its saved short title (KAN-114).

        The web-UI flow renames the project folder from its timestamp
        name to the AI-generated short title as a side effect of the
        ``short_title_generator`` step. The MCP path bypasses
        WorkflowManager, so ``save_step_result("short_title_generator",
        ...)`` never triggers that rename. This is the deliberate,
        explicit trigger — call it after the short title is saved and no
        outstanding magic link references the old id.

        The project's identity (folder name → id) may change, so the
        returned :class:`ProjectInfo` carries the ``project_id`` the
        caller must use from then on; the old id stops resolving once the
        rename lands.

        Raises ``ValueError`` when no ``short_title`` has been saved for
        the project yet, and ``KeyError`` when the project doesn't exist
        for this user.
        """
        ...

    # --- Workflow state -----------------------------------------------------

    def get_workflow_state(self, user_id: str, project_id: str) -> WorkflowState: ...

    def save_step_result(
        self,
        user_id: str,
        project_id: str,
        step_name: str,
        result: dict[str, Any],
        scene_index: int | None = None,
    ) -> StepResultOutcome:
        """Persist an AI step result.

        ``scene_index`` (KAN-90): ``None`` → the step is single-valued
        (``current_data[step] = result``, unchanged). ``>= 0`` → a
        per-scene/looped step; results accumulate under
        ``current_data[step]`` keyed by scene index. A step must be used
        consistently one way (mixed-mode is rejected).
        """
        ...

    def list_workflow_steps(self) -> list[StepDefinition]: ...

    # --- Prompts ------------------------------------------------------------

    def format_prompt(
        self, user_id: str, step_name: str, context: dict[str, Any]
    ) -> PromptPayload: ...

    def get_custom_prompt_override(self, user_id: str, step_name: str) -> str | None: ...

    def set_custom_prompt_override(self, user_id: str, step_name: str, template: str) -> None: ...

    # --- Media (async jobs) -------------------------------------------------

    def submit_job(
        self,
        user_id: str,
        project_id: str,
        job_type: str,
        params: dict[str, Any],
    ) -> str:
        """Submit an async job; return job_id."""
        ...

    def check_job(self, user_id: str, job_id: str) -> JobStatus: ...

    def check_compile_readiness(self, user_id: str, project_id: str) -> CompileReadiness:
        """Report whether the project is ready for ``compile_video``.

        KAN-130. Returns the set of optional asset layers that haven't
        been rendered yet (``missing``) and the set of related render
        jobs still in flight (``running``). The ``compile_video`` MCP
        tool reads this before submitting the job; the backend itself
        does not enforce — ``submit_job(job_type="compile_video")``
        remains the low-level escape hatch.
        """
        ...

    def select_music(self, user_id: str, project_id: str, mood: str) -> MusicSelection:
        """Record a background-music mood for the project (synchronous).

        Not a job: records ``mood`` on the project and reports what the
        shared catalog already has. ``needs_generation`` is true when no
        tracks exist for the mood yet.

        No longer a standalone MCP tool (KAN-126): the ``generate_music``
        tool calls this internally to persist the mood before submitting
        the render job, so callers reach it in one round-trip. Kept on the
        protocol because the music render step reads the recorded mood.
        """
        ...

    def list_sound_effects(self, user_id: str, category: str | None = None) -> SoundEffectCatalog:
        """List the shared sound-effect library (synchronous).

        KAN-116. The library is project-independent (``user_id`` is accepted
        for protocol uniformity but does not scope the result). Pass
        ``category`` — a top-level folder name like ``"horror-mystery"`` — to
        narrow it. Each entry's ``path`` is what should be echoed back in a
        ``sound_effect_analyzer`` effect so the engine resolves a real file.
        """
        ...

    # --- Scenes -------------------------------------------------------------

    def get_scenes(self, user_id: str, project_id: str) -> list[Scene]: ...

    def get_scene(self, user_id: str, project_id: str, scene_index: int) -> Scene: ...

    def update_scene(
        self,
        user_id: str,
        project_id: str,
        scene_index: int,
        fields: dict[str, Any],
    ) -> None: ...

    def add_scene(self, user_id: str, project_id: str, after_index: int, text: str) -> int:
        """Insert a scene after ``after_index`` (0-based); return its new index.

        ``after_index = -1`` is the "insert at start" sentinel and is the
        one index accepted on a project with no scenes yet, so it can
        bootstrap the first scene (KAN-107). Any other value must
        reference an existing scene; otherwise raise (surfaced as an error
        on the wire).
        """
        ...

    def remove_scene(self, user_id: str, project_id: str, scene_index: int) -> None: ...

    # --- URL handoff --------------------------------------------------------

    def mint_magic_link(
        self,
        user_id: str,
        project_id: str,
        view: str = "editor",
        ttl_seconds: int = 300,
    ) -> tuple[str, datetime]:
        """Return (url, expires_at)."""
        ...

    def get_video_download_url(self, user_id: str, project_id: str) -> tuple[str, datetime]:
        """Return (signed_url, expires_at)."""
        ...

    def get_thumbnail_download_url(self, user_id: str, project_id: str) -> tuple[str, datetime]:
        """Return (signed_url, expires_at) for the rendered thumbnail PNG.

        KAN-132. Must raise ``LookupError`` (surfaced by FastMCP as a clear
        error response) when no thumbnail has been generated for the
        project yet. The MCP tool ``get_thumbnail_download_url`` is a thin
        wrapper around this — see ``tools/handoff.py``.
        """
        ...
