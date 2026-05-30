"""Project management MCP tools — KAN-53.

Three tools, all user-scoped via the Bearer claims contextvar:

- ``create_project`` — accepts a story + settings, returns the
  freshly-created project's identifier + editor URL.
- ``list_projects`` — returns the caller's projects only.
- ``get_project`` — returns full detail for one project, owned by the
  caller.

Cross-user isolation is enforced at the backend layer
(:class:`MockBackend` raises :class:`KeyError` when a project isn't
owned by the requesting user). The tool functions don't catch this —
they let the exception surface, and FastMCP renders it as an error
response on the wire.
"""

from __future__ import annotations

from collections.abc import Callable

from vividscripts_mcp.adapters.base import BackendProtocol
from vividscripts_mcp.models import (
    ProjectDetail,
    ProjectInfo,
    ProjectSettings,
    ProjectSummary,
)
from vividscripts_mcp.oauth.context import require_user_claims

# KAN-97 #10 — ``story`` was a bare ``str``: a remote caller could send
# a gigabyte and blow up the process before any tool logic looked at it.
# 200_000 chars is a long novel chapter — generous for real use, tight
# enough to refuse a memory-exhaustion payload.
_MAX_STORY_CHARS = 200_000


def make_create_project_tool(
    backend: BackendProtocol,
) -> Callable[[str, ProjectSettings], ProjectInfo]:
    """Build the ``create_project`` MCP tool bound to ``backend``."""

    def create_project(story: str, settings: ProjectSettings) -> ProjectInfo:
        """Create a new VividScripts project from a story + settings.

        Returns the project id and an editor URL to open it.

        When presenting this result to a user, show it as two plain
        lines — not a table — so the link stays on one line and is
        easy to click::

            Project ID: <project_id>
            Editor: <editor_url>
        """
        if len(story) > _MAX_STORY_CHARS:
            raise ValueError(f"story is {len(story)} chars; max is {_MAX_STORY_CHARS}")
        user_id = require_user_claims().sub
        return backend.create_project(user_id=user_id, story=story, settings=settings)

    return create_project


def make_list_projects_tool(
    backend: BackendProtocol,
) -> Callable[[], list[ProjectSummary]]:
    """Build the ``list_projects`` MCP tool bound to ``backend``."""

    def list_projects() -> list[ProjectSummary]:
        """List projects owned by the authenticated user."""
        user_id = require_user_claims().sub
        return backend.list_projects(user_id=user_id)

    return list_projects


def make_get_project_tool(
    backend: BackendProtocol,
) -> Callable[[str], ProjectDetail]:
    """Build the ``get_project`` MCP tool bound to ``backend``."""

    def get_project(project_id: str) -> ProjectDetail:
        """Fetch the full detail of one project.

        Raises ``KeyError`` (surfaced by FastMCP as an error response)
        when the project doesn't exist or isn't owned by the caller.
        """
        user_id = require_user_claims().sub
        return backend.get_project(user_id=user_id, project_id=project_id)

    return get_project


def make_rename_project_to_short_title_tool(
    backend: BackendProtocol,
) -> Callable[[str], ProjectInfo]:
    """Build the ``rename_project_to_short_title`` MCP tool bound to ``backend``."""

    def rename_project_to_short_title(project_id: str) -> ProjectInfo:
        """Rename a project to its saved short title (KAN-114).

        The web editor names a project by its AI-generated short title;
        an MCP-created project instead keeps its timestamp-based id until
        you call this. Save the ``short_title_generator`` step first
        (this reads the short title from there).

        The project's id may change, so use the returned ``project_id``
        for every later call — the old id stops resolving once the rename
        lands. Any magic link minted before the rename also stops working,
        so call this *before* handing out an editor/watch URL, not after.

        Raises an error when no short title has been saved yet, or when
        the project doesn't exist for the caller.

        When presenting the result, show it as two plain lines so the
        link stays clickable::

            Project ID: <project_id>
            Editor: <editor_url>
        """
        user_id = require_user_claims().sub
        return backend.rename_project_to_short_title(user_id=user_id, project_id=project_id)

    return rename_project_to_short_title
