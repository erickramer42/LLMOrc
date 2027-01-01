"""The head checks pr-watch's pool read and approval hold on, with the project's unrun_cancels and advisory_checks (ADR-0231)."""

from typing import Optional

from tasks.host_types import Checks
from tasks.pr_github import GitHub
from tasks.projects import Project


def read(gh: GitHub, proj: Project, head: str, base_ref: Optional[str]) -> Checks:
    """The head's checks for a pull request into base_ref: a check advisory_checks names is excused unless base_ref's
    rules require it, and none is when they cannot be read. With no advisory_checks the branch rules are not asked."""
    if not proj.advisory_checks:
        return gh.checks(head, proj.unrun_cancels)
    return gh.checks(head, proj.unrun_cancels, proj.advisory_checks, gh.required_checks(base_ref))
