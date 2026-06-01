"""In-memory MockBackend.

Implements `BackendProtocol` against in-process dicts. Used for tests, demos,
and the public quickstart so reviewers can run the MCP server without a
VividScripts account.

Behavior is deliberately deterministic where possible: project IDs are
generated from a counter (not random) so test assertions stay simple.
"""

from __future__ import annotations

import secrets
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Literal

from vividscripts_mcp.models import (
    CompileReadiness,
    EndToEndManifest,
    JobStatus,
    MusicSelection,
    ProjectAssets,
    ProjectDetail,
    ProjectInfo,
    ProjectSettings,
    ProjectSummary,
    PromptPayload,
    Scene,
    SoundEffectCatalog,
    SoundEffectEntry,
    StepDefinition,
    StepResultOutcome,
    VideoCompleteness,
    WorkflowState,
    sanitize_project_name,
)
from vividscripts_mcp.stepstore import store_step_result

# Mirrors the VividScripts pipeline (15 steps after 2026-05-25 dropping
# video_animation from the default routine). MockBackend uses this to
# advance workflow state; the real backend returns its own definitive list.
WORKFLOW_STEPS: list[StepDefinition] = [
    StepDefinition(
        name="project_setup",
        description="Create folder structure",
        ai_required=False,
        depends_on=[],
    ),
    StepDefinition(
        name="story_blueprint",
        description="Analyze story for creative intelligence",
        ai_required=True,
        depends_on=["project_setup"],
        loops_over="story",
    ),
    StepDefinition(
        name="music_selection",
        description="Pick/generate background music by mood",
        ai_required=False,
        depends_on=["story_blueprint"],
    ),
    StepDefinition(
        name="narration_grouping",
        description="Split story into visual scenes",
        ai_required=True,
        depends_on=["story_blueprint"],
        loops_over="paragraph",
    ),
    StepDefinition(
        name="story_summarizer",
        description="Create spoiler-free hook brief",
        ai_required=True,
        depends_on=["narration_grouping"],
        loops_over="story",
    ),
    StepDefinition(
        name="title_generator",
        description="YouTube-optimized title",
        ai_required=True,
        depends_on=["story_summarizer"],
        loops_over="story",
    ),
    StepDefinition(
        name="short_title_generator",
        description="2-3 word project name; renames folder",
        ai_required=True,
        depends_on=["title_generator"],
        loops_over="story",
    ),
    StepDefinition(
        name="audio_generation",
        description="TTS narration + Whisper timestamps",
        ai_required=False,
        depends_on=["short_title_generator"],
        loops_over="scene",
    ),
    StepDefinition(
        name="stage_direction",
        description="Character and location consistency data + per-scene context",
        ai_required=True,
        depends_on=["audio_generation"],
        loops_over="scene",
    ),
    StepDefinition(
        name="image_split_analyzer",
        description="Decide 1-3 images per scene",
        ai_required=True,
        depends_on=["stage_direction"],
        loops_over="scene",
    ),
    StepDefinition(
        name="image_direction",
        description="Image prompts with character consistency and composition",
        ai_required=True,
        depends_on=["image_split_analyzer"],
        loops_over="segment",
    ),
    StepDefinition(
        name="sound_effect_analysis",
        description="SFX selection + timing",
        ai_required=True,
        depends_on=["image_direction"],
        loops_over="scene",
    ),
    StepDefinition(
        name="image_generation",
        description="Run image generation against the picked provider",
        ai_required=False,
        depends_on=["image_direction"],
        loops_over="segment",
    ),
    # video_animation step removed 2026-05-25 (Test 2 post-mortem). The
    # Kling animation pass is no longer part of the default routine because
    # of its cost. Backend can still execute the underlying job; the MCP
    # surface no longer exposes it. See tools/media.py for the matching
    # change to the tool catalog.
    StepDefinition(
        name="thumbnail",
        description="Thumbnail image + overlay text",
        ai_required=True,
        depends_on=["image_generation"],
        loops_over="story",
    ),
    StepDefinition(
        name="video_compilation",
        description="FFmpeg final assembly",
        ai_required=False,
        depends_on=["thumbnail", "sound_effect_analysis"],
        loops_over="story",
    ),
]


class _ProjectState:
    """Mock's per-project bag of state."""

    def __init__(self, project_id: str, project_name: str, settings: ProjectSettings, story: str):
        self.project_id = project_id
        self.project_name = project_name
        self.settings = settings
        self.story = story
        self.created_at = datetime.now(UTC)
        self.completed_steps: list[str] = []
        self.current_data: dict[str, Any] = {"story": story, "settings": settings.model_dump()}
        self.scenes: list[Scene] = []
        self.video_status: str = "none"
        # KAN-136 — per-asset render tracking. ``completed_job_types`` is
        # the source of truth for ``ProjectAssets`` flags; ``scenes_with_sfx``
        # carries per-scene SFX presence so ``scene_summaries`` can surface
        # ``has_sfx``. Real backends would populate these from job-completion
        # callbacks; the mock fills them when ``submit_job`` marks a job
        # ``completed``.
        self.completed_job_types: set[str] = set()
        self.scenes_with_sfx: set[int] = set()
        # KAN-130 — in-flight render jobs for this project. The mock's
        # ``submit_job`` completes synchronously so this stays empty in
        # normal use; tests that need to simulate the running-jobs branch
        # of ``check_compile_readiness`` poke this directly.
        self.running_job_types: set[str] = set()


class MockBackend:
    """In-memory backend. Thread-safe via a coarse lock."""

    def __init__(self, base_url: str = "http://localhost:5050") -> None:
        self._base_url = base_url.rstrip("/")
        self._lock = threading.RLock()
        self._projects: dict[tuple[str, str], _ProjectState] = {}
        self._project_counter = 0
        self._jobs: dict[str, JobStatus] = {}
        self._custom_prompts: dict[tuple[str, str], str] = {}

    # ----- helpers ----------------------------------------------------------

    def _editor_url(self, project_name: str) -> str:
        return f"{self._base_url}/studio?project={project_name}"

    def _require(self, user_id: str, project_id: str) -> _ProjectState:
        state = self._projects.get((user_id, project_id))
        if state is None:
            # KAN-98 #18 — do not echo the caller's own ``user_id``
            # (OAuth ``sub``) into the wire / model-visible error string.
            # Existence vs. ownership are correctly indistinguishable
            # since both code paths land here; the ``sub`` echo was a
            # gratuitous PII leak.
            msg = f"project {project_id!r} not found"
            raise KeyError(msg)
        return state

    # ----- project management ----------------------------------------------

    def create_project(self, user_id: str, story: str, settings: ProjectSettings) -> ProjectInfo:
        with self._lock:
            self._project_counter += 1
            project_id = f"mock-{self._project_counter:04d}"
            project_name = f"Untitled_Project_{self._project_counter}"
            state = _ProjectState(project_id, project_name, settings, story)
            self._projects[(user_id, project_id)] = state
            return ProjectInfo(
                project_id=project_id,
                project_name=project_name,
                editor_url=self._editor_url(project_name),
                created_at=state.created_at,
            )

    def list_projects(self, user_id: str) -> list[ProjectSummary]:
        with self._lock:
            results: list[ProjectSummary] = []
            for (uid, _pid), state in self._projects.items():
                if uid != user_id:
                    continue
                results.append(
                    ProjectSummary(
                        project_id=state.project_id,
                        project_name=state.project_name,
                        status=self._compute_status(state),
                        scene_count=len(state.scenes),
                        created_at=state.created_at,
                        editor_url=self._editor_url(state.project_name),
                        video_url=None,
                    )
                )
            return results

    def get_project(self, user_id: str, project_id: str) -> ProjectDetail:
        with self._lock:
            state = self._require(user_id, project_id)
            assets = self._project_assets(state)
            return ProjectDetail(
                project_id=state.project_id,
                project_name=state.project_name,
                metadata={"settings": state.settings.model_dump()},
                scene_summaries=[
                    {
                        "index": s.index,
                        "text": s.text[:80],
                        # KAN-136 — per-scene SFX presence. Image/audio
                        # presence is already implied by Scene.image_url /
                        # Scene.audio_url being non-null in get_scenes.
                        "has_sfx": s.index in state.scenes_with_sfx,
                    }
                    for s in state.scenes
                ],
                video_status="ready" if state.video_status == "ready" else "none",
                assets=assets,
                video_completeness=self._completeness(assets),
                blueprint_summary=state.current_data.get("blueprint"),
                editor_url=self._editor_url(state.project_name),
            )

    def delete_project(self, user_id: str, project_id: str) -> None:
        with self._lock:
            key = (user_id, project_id)
            if key in self._projects:
                del self._projects[key]

    def duplicate_project(
        self, user_id: str, project_id: str, new_name: str | None = None
    ) -> ProjectInfo:
        with self._lock:
            src = self._require(user_id, project_id)
            self._project_counter += 1
            new_id = f"mock-{self._project_counter:04d}"
            name = new_name or f"{src.project_name}_copy"
            dup = _ProjectState(new_id, name, src.settings, src.story)
            dup.completed_steps = list(src.completed_steps)
            dup.current_data = dict(src.current_data)
            dup.scenes = list(src.scenes)
            # KAN-136 — duplicates inherit render state. Rerunning a render
            # job on the copy is a separate submit_job call and re-stamps the
            # set, so no stale-reference risk from sharing references here.
            dup.completed_job_types = set(src.completed_job_types)
            dup.scenes_with_sfx = set(src.scenes_with_sfx)
            self._projects[(user_id, new_id)] = dup
            return ProjectInfo(
                project_id=new_id,
                project_name=name,
                editor_url=self._editor_url(name),
                created_at=dup.created_at,
            )

    def rename_project_to_short_title(self, user_id: str, project_id: str) -> ProjectInfo:
        with self._lock:
            state = self._require(user_id, project_id)
            saved = state.current_data.get("short_title_generator")
            title = saved.get("short_title") if isinstance(saved, dict) else None
            if not title:
                msg = (
                    f"project {project_id!r} has no saved short_title; "
                    "save the short_title_generator step before renaming"
                )
                raise ValueError(msg)
            # The mock's project_id is a synthetic stable counter, so only
            # the display name changes here. The real adapter (where the id
            # *is* the folder name) returns a genuinely new project_id —
            # both honor the contract that the caller reads the id back off
            # the returned ProjectInfo.
            state.project_name = sanitize_project_name(str(title))
            return ProjectInfo(
                project_id=state.project_id,
                project_name=state.project_name,
                editor_url=self._editor_url(state.project_name),
                created_at=state.created_at,
            )

    # ----- workflow state ---------------------------------------------------

    def get_workflow_state(self, user_id: str, project_id: str) -> WorkflowState:
        with self._lock:
            state = self._require(user_id, project_id)
            return WorkflowState(
                project_id=project_id,
                status=self._compute_workflow_status(state),
                completed_steps=list(state.completed_steps),
                current_step=self._next_step(state),
                current_data=dict(state.current_data),
            )

    def save_step_result(
        self,
        user_id: str,
        project_id: str,
        step_name: str,
        result: dict[str, Any],
        scene_index: int | None = None,
    ) -> StepResultOutcome:
        with self._lock:
            state = self._require(user_id, project_id)
            # KAN-59: the save_step_result *tool* validates step_name +
            # result against the canonical JSON schema before reaching
            # the backend, so the mock only guards against an empty name.
            if not step_name.strip():
                return StepResultOutcome(
                    success=False,
                    validation_errors=["step_name must be non-empty"],
                )
            err = store_step_result(state.current_data, step_name, result, scene_index)
            if err is not None:
                return StepResultOutcome(success=False, validation_errors=[err])
            if step_name not in state.completed_steps:
                state.completed_steps.append(step_name)
            return StepResultOutcome(success=True, next_step=self._next_step(state))

    def list_workflow_steps(self) -> list[StepDefinition]:
        return list(WORKFLOW_STEPS)

    # ----- prompts ----------------------------------------------------------

    def format_prompt(self, user_id: str, step_name: str, context: dict[str, Any]) -> PromptPayload:
        """Mock returns a stub prompt — the real backend renders from templates."""
        template = self._custom_prompts.get((user_id, step_name))
        prompt = template or f"[MOCK PROMPT for {step_name}] context_keys={list(context)}"
        return PromptPayload(
            step_name=step_name,
            prompt=prompt,
            output_schema={"type": "object"},
            instructions="MockBackend prompt — replace with real templates in production.",
        )

    def get_custom_prompt_override(self, user_id: str, step_name: str) -> str | None:
        return self._custom_prompts.get((user_id, step_name))

    def set_custom_prompt_override(self, user_id: str, step_name: str, template: str) -> None:
        with self._lock:
            self._custom_prompts[(user_id, step_name)] = template

    # ----- media jobs -------------------------------------------------------

    def submit_job(
        self,
        user_id: str,
        project_id: str,
        job_type: str,
        params: dict[str, Any],
    ) -> str:
        with self._lock:
            state = self._require(user_id, project_id)
            job_id = str(uuid.uuid4())

            # KAN-133 — the composite orchestrator runs the whole pipeline.
            # The mock collapses it into one deterministic step and returns
            # an EndToEndManifest as the job result; it does NOT record the
            # composite name as an asset (the underlying asset job_types are
            # stamped inside the helper instead).
            if job_type == "generate_video_end_to_end":
                result = self._run_end_to_end(state, params)
            else:
                result = {"mock": True, "job_type": job_type, "params": params}
                # KAN-136 — record asset readiness. The mock collapses
                # submit + completion into one call (real backend does this
                # on job completion); this gives get_project + the KAN-130
                # precondition check a deterministic source of truth.
                state.completed_job_types.add(job_type)
                if job_type == "generate_sfx":
                    # Real backend renders SFX per scene that had a
                    # sound_effect_analyzer result. The mock conservatively
                    # marks every existing scene; tests that need fine-grained
                    # behavior can poke ``state.scenes_with_sfx`` directly.
                    state.scenes_with_sfx.update(s.index for s in state.scenes)
                if job_type == "compile_video":
                    state.video_status = "ready"

            self._jobs[job_id] = JobStatus(
                job_id=job_id,
                job_type=job_type,
                status="completed",
                progress=1.0,
                result=result,
            )
            return job_id

    def check_job(self, user_id: str, job_id: str) -> JobStatus:
        job = self._jobs.get(job_id)
        if job is None:
            msg = f"job {job_id!r} not found"
            raise KeyError(msg)
        return job

    # KAN-130 — asset-class → job-type mapping. Anchored here (not in the
    # tool layer) so the public ``check_compile_readiness`` model speaks
    # asset-class names without leaking the ``generate_*`` vocabulary.
    # ``title_card`` is intentionally absent — no renderer exists yet
    # (KAN-131); when it lands, add the entry and bump the rollup in
    # ``_completeness`` to match.
    _COMPILE_REQUIRED_ASSETS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("music", "generate_music"),
        ("sfx", "generate_sfx"),
        ("thumbnail", "generate_thumbnail"),
    )

    def check_compile_readiness(self, user_id: str, project_id: str) -> CompileReadiness:
        with self._lock:
            state = self._require(user_id, project_id)
            missing: list[str] = []
            running: list[str] = []
            for asset, job_type in self._COMPILE_REQUIRED_ASSETS:
                # The mock's ``submit_job`` completes synchronously, so
                # ``running_job_types`` is normally empty — but the field
                # is plumbed so a real backend (or a test that pokes the
                # state directly) can report in-flight jobs. Running
                # takes precedence over missing: an asset that's actively
                # rendering shouldn't also be reported as missing.
                if job_type in state.running_job_types:
                    running.append(asset)
                elif job_type not in state.completed_job_types:
                    missing.append(asset)
            return CompileReadiness(
                ready=not missing and not running,
                missing=missing,
                running=running,
            )

    #: Stand-in for the shared music catalog (the real adapter reads
    #: assets/music/music-catalog.json). Only "dark-tension" ships with
    #: tracks; any other mood reports needs_generation=True.
    _MUSIC_CATALOG: ClassVar[dict[str, list[str]]] = {
        "dark-tension": ["horror-394969.mp3", "scary-ambience-347437.mp3"],
    }

    def select_music(self, user_id: str, project_id: str, mood: str) -> MusicSelection:
        with self._lock:
            state = self._require(user_id, project_id)
            if not mood:
                msg = "mood must be a non-empty string"
                raise ValueError(msg)
            state.settings = state.settings.model_copy(update={"music_mood": mood})
            tracks = self._MUSIC_CATALOG.get(mood, [])
            return MusicSelection(
                mood=mood,
                available_tracks=list(tracks),
                needs_generation=not tracks,
            )

    #: Stand-in for the shared SFX library (the real adapter scans
    #: assets/sound_effects/). A handful of paths across two categories is
    #: enough for a reviewer to exercise list_sound_effects + the
    #: path-aware sound_effect_analyzer round-trip.
    _SFX_LIBRARY: ClassVar[tuple[tuple[str, str], ...]] = (
        ("horror-mystery", "horror-mystery/door-creak.mp3"),
        ("horror-mystery", "horror-mystery/whisper.mp3"),
        ("atmosphere", "atmosphere/wind-howl.mp3"),
        ("atmosphere", "atmosphere/rain-loop.mp3"),
        ("impacts-reveals", "impacts-reveals/boom.mp3"),
    )

    def list_sound_effects(self, user_id: str, category: str | None = None) -> SoundEffectCatalog:
        entries = [
            SoundEffectEntry(
                path=path,
                name=path.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                category=cat,
            )
            for cat, path in self._SFX_LIBRARY
            if category is None or cat == category
        ]
        entries.sort(key=lambda e: e.path)
        return SoundEffectCatalog(effects=entries, total=len(entries))

    # ----- scenes -----------------------------------------------------------

    def get_scenes(self, user_id: str, project_id: str) -> list[Scene]:
        with self._lock:
            return list(self._require(user_id, project_id).scenes)

    def get_scene(self, user_id: str, project_id: str, scene_index: int) -> Scene:
        with self._lock:
            state = self._require(user_id, project_id)
            for scene in state.scenes:
                if scene.index == scene_index:
                    return scene
            msg = f"scene {scene_index} not found in project {project_id!r}"
            raise KeyError(msg)

    def update_scene(
        self,
        user_id: str,
        project_id: str,
        scene_index: int,
        fields: dict[str, Any],
    ) -> None:
        with self._lock:
            state = self._require(user_id, project_id)
            for i, scene in enumerate(state.scenes):
                if scene.index == scene_index:
                    updated = scene.model_copy(update=fields)
                    state.scenes[i] = updated
                    return
            msg = f"scene {scene_index} not found in project {project_id!r}"
            raise KeyError(msg)

    def add_scene(self, user_id: str, project_id: str, after_index: int, text: str) -> int:
        with self._lock:
            state = self._require(user_id, project_id)
            # KAN-107 — ``-1`` is the "insert at start" / bootstrap sentinel
            # and is the one index valid on an empty project; any other
            # value must reference an existing scene to insert after.
            if after_index != -1 and not any(s.index == after_index for s in state.scenes):
                raise KeyError(f"invalid scene index {after_index} in project {project_id!r}")
            new_index = max((s.index for s in state.scenes), default=-1) + 1
            state.scenes.append(Scene(index=new_index, text=text))
            state.scenes.sort(key=lambda s: s.index)
            return new_index

    def remove_scene(self, user_id: str, project_id: str, scene_index: int) -> None:
        with self._lock:
            state = self._require(user_id, project_id)
            state.scenes = [s for s in state.scenes if s.index != scene_index]

    # ----- URLs -------------------------------------------------------------

    def mint_magic_link(
        self,
        user_id: str,
        project_id: str,
        view: str = "editor",
        ttl_seconds: int = 300,
    ) -> tuple[str, datetime]:
        with self._lock:
            self._require(user_id, project_id)
            # KAN-97 #9 — opaque server-generated token, no user_id PII in
            # the URL and no user-controlled ``project_name`` raw-
            # interpolated. The token is the only thing the redemption
            # endpoint resolves back to (user, project, expiry). ``view``
            # is kept in the query string but bounded by the tool layer
            # to ``{editor, video}``.
            token = secrets.token_urlsafe(24)
            expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
            url = f"{self._base_url}/m/{token}?view={view}"
            return url, expires_at

    def get_video_download_url(self, user_id: str, project_id: str) -> tuple[str, datetime]:
        with self._lock:
            self._require(user_id, project_id)
            # KAN-97 #9 — opaque token, no user_id (OAuth ``sub``) in the
            # URL path. Two consecutive calls produce different tokens so
            # the URL genuinely expires at ``expires_at`` rather than
            # silently aliasing to a stable structure-based path.
            token = secrets.token_urlsafe(24)
            expires_at = datetime.now(UTC) + timedelta(hours=1)
            url = f"{self._base_url}/v/{token}/output.mp4"
            return url, expires_at

    def get_thumbnail_download_url(self, user_id: str, project_id: str) -> tuple[str, datetime]:
        # KAN-132. Refuse when no thumbnail has been rendered for the
        # project yet — returning "okay, here's a URL" that 404s on fetch
        # is exactly the silent-gap shape the 2026-05-26 post-mortem
        # flagged. ``completed_job_types`` is populated by ``submit_job``
        # (KAN-136), so the check is deterministic in the mock; the real
        # backend would consult its job-completion records the same way.
        with self._lock:
            state = self._require(user_id, project_id)
            if "generate_thumbnail" not in state.completed_job_types:
                msg = (
                    f"thumbnail not rendered for project {project_id!r}; "
                    "run generate_thumbnail first"
                )
                raise LookupError(msg)
            # KAN-97 #9 — same opaque-token discipline as
            # ``get_video_download_url``; no user_id in the path, fresh
            # token per call so the URL genuinely expires at ``expires_at``.
            token = secrets.token_urlsafe(24)
            expires_at = datetime.now(UTC) + timedelta(hours=1)
            url = f"{self._base_url}/t/{token}/thumbnail.png"
            return url, expires_at

    # ----- private helpers --------------------------------------------------

    def _next_step(self, state: _ProjectState) -> str | None:
        for step in WORKFLOW_STEPS:
            if step.name not in state.completed_steps:
                return step.name
        return None

    def _compute_status(
        self, state: _ProjectState
    ) -> Literal["draft", "running", "compiled", "failed"]:
        if not state.completed_steps:
            return "draft"
        if "video_compilation" in state.completed_steps:
            return "compiled"
        return "running"

    def _compute_workflow_status(
        self, state: _ProjectState
    ) -> Literal["not_started", "in_progress", "completed", "failed"]:
        if not state.completed_steps:
            return "not_started"
        if len(state.completed_steps) == len(WORKFLOW_STEPS):
            return "completed"
        return "in_progress"

    # KAN-136 — completeness rollup. ``title_card`` is intentionally
    # excluded from the rollup until KAN-131 ships the renderer for it;
    # ``ProjectAssets.title_card`` is plumbed in the schema so callers can
    # write forward-compatible verification code, but a project today
    # CAN be "complete" without it. Once KAN-131 adds the render path,
    # include ``assets.title_card`` here.
    _ROLLUP_KEYS: ClassVar[tuple[str, ...]] = ("music", "sfx", "thumbnail")

    def _project_assets(self, state: _ProjectState) -> ProjectAssets:
        return ProjectAssets(
            music="generate_music" in state.completed_job_types,
            sfx="generate_sfx" in state.completed_job_types,
            thumbnail="generate_thumbnail" in state.completed_job_types,
            title_card=False,  # see _ROLLUP_KEYS note
        )

    def _completeness(self, assets: ProjectAssets) -> VideoCompleteness:
        flags = [getattr(assets, key) for key in self._ROLLUP_KEYS]
        if all(flags):
            return "complete"
        if any(flags):
            return "partial"
        return "minimal"

    # KAN-133 — composite end-to-end orchestration. The real backend drives
    # its WorkflowManager (every AI text step via its own AI service, then
    # the media jobs in dependency order, then compile); the mock simulates
    # the *observable outcome* deterministically so tests, the quickstart,
    # and reviewers see the same shape without a VividScripts account.
    _END_TO_END_ASSET_JOBS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("music", "generate_music"),
        ("sfx", "generate_sfx"),
        ("thumbnail", "generate_thumbnail"),
    )

    def _synthesize_scenes(self, state: _ProjectState) -> None:
        """Materialize deterministic rendered scenes from the story.

        Real narration_grouping is an AI step; the mock just needs scenes
        that *look* rendered (image + audio URLs set) so downstream
        completeness checks and ``scene_summaries`` are consistent.
        """
        if state.scenes:
            return
        chunks = [p.strip() for p in state.story.split("\n\n") if p.strip()]
        if not chunks:
            chunks = [s.strip() for s in state.story.split(".") if s.strip()]
        if not chunks:
            chunks = ["Untitled scene"]
        for i, text in enumerate(chunks[:8]):  # cap — mock, not a real splitter
            state.scenes.append(
                Scene(
                    index=i,
                    text=text,
                    image_url=f"{self._base_url}/mock/{state.project_id}/scene-{i}.png",
                    audio_url=f"{self._base_url}/mock/{state.project_id}/scene-{i}.mp3",
                    duration_seconds=4.0,
                )
            )

    def _run_end_to_end(self, state: _ProjectState, params: dict[str, Any]) -> dict[str, Any]:
        """Simulate the full pipeline; return the EndToEndManifest as a dict.

        Marks every workflow step complete, stamps the base media layers
        (audio + images) plus each optional layer the caller didn't skip,
        flips the video to ``ready``, and rolls it all up into the manifest
        the caller reads out of ``check_job``'s ``result``.
        """
        skip = {s for s in (params.get("skip") or [])}
        self._synthesize_scenes(state)

        # Every AI text step + base media step is done after an end-to-end run.
        state.completed_steps = [step.name for step in WORKFLOW_STEPS]
        state.completed_job_types.update({"generate_audio", "generate_images"})
        for asset, job_type in self._END_TO_END_ASSET_JOBS:
            if asset not in skip:
                state.completed_job_types.add(job_type)
        if "sfx" not in skip:
            state.scenes_with_sfx.update(s.index for s in state.scenes)
        state.video_status = "ready"

        assets = self._project_assets(state)
        video_token = secrets.token_urlsafe(24)
        video_url = f"{self._base_url}/v/{video_token}/output.mp4"
        thumbnail_url: str | None = None
        if "thumbnail" not in skip:
            thumb_token = secrets.token_urlsafe(24)
            thumbnail_url = f"{self._base_url}/t/{thumb_token}/thumbnail.png"

        # Mock happy path never partially fails; a real backend populates
        # ``failures`` with layers it attempted and couldn't bind, which
        # flips ``status`` to ``partial`` (video produced) or ``failed``.
        failures: list[str] = []
        manifest = EndToEndManifest(
            project_id=state.project_id,
            status="completed" if not failures else "partial",
            scene_count=len(state.scenes),
            video_url=video_url,
            thumbnail_url=thumbnail_url,
            editor_url=self._editor_url(state.project_name),
            assets=assets,
            video_completeness=self._completeness(assets),
            skipped=sorted(skip),
            failures=failures,
        )
        return manifest.model_dump(mode="json")
