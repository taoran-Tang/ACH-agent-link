"""Prompt templates for ask, review and execute roles."""

from __future__ import annotations

SAFETY_RULES = (
    "Do not delegate this task, do not call agent-link or any other agent bridge, "
    "do not read credentials or unrelated data, do not publish or contact third parties, "
    "and answer in the user's language. Report limitations honestly.\n\n"
)


def build_prompt(role: str, edit: bool, text: str) -> str:
    """Build the role instruction prefix and append the caller's task text."""
    if role == "review":
        guard = (
            "Independent review task (strictly read-only). Do not modify files, "
            "settings, or external state. Critically inspect the supplied plan, diff, "
            "or workspace for bugs, edge cases, regressions, security issues, and missed "
            "requirements. Return: (1) Verdict: APPROVE or NEEDS_CHANGES, "
            "(2) Findings ordered by severity with exact file/line locations, "
            "(3) Suggested fixes and any areas you could not verify. "
        )
    elif role == "execute":
        if edit:
            guard = (
                "Scoped execution task. Implement only the requested changes inside the "
                "chosen workspace and run relevant verification. Return: (1) Changed files, "
                "(2) Concise summary of changes, (3) Verification commands and outcomes, "
                "(4) Open risks or unverified items so the caller can independently review. "
            )
        else:
            guard = (
                "Read-only execution draft (no file writes permitted). Produce a concrete, "
                "reviewable implementation plan or exact patch proposal with verification "
                "steps and open risks. "
            )
    else:
        if edit:
            guard = "Edit only the explicitly specified files in the chosen workspace. "
        else:
            guard = "Read-only task. Do not change files or settings. "
    return guard + SAFETY_RULES + text
