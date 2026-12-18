"""Questions to the owner: an `ask` step pauses the run as `needs_input`, and the owner's next goal is the answer.

The planner asks only for what nobody but the owner can give (a personal fact in neither the profile nor the goal,
or a sign-in). The run then ends as `needs_input` instead of `completed`, and the orchestrator keeps the task: the
next goal the owner sends is read as the answer and continues it with the earlier turns, so one spoken goal can
finish a long task.
"""

from __future__ import annotations

from dataclasses import dataclass

from airtap.models import MacroStep


@dataclass(frozen=True)
class PendingQuestion:
    """The task a run paused on: its goal, what it asked the owner, and the turns it had done."""

    goal: str
    question: str
    turn_history: tuple[str, ...]


def continued_goal(goal: str, question: str, answer: str) -> str:
    """The goal of the run that continues a paused task with the owner's answer; pure."""
    return f'{goal}\nOWNER_ANSWER (to your question "{question}"): {answer}'


def steps_through_ask(steps: list[MacroStep]) -> list[MacroStep]:
    """The steps up to and including the first `ask`: nothing runs after a question; pure."""
    for idx, step in enumerate(steps):
        if step.op == "ask":
            return steps[: idx + 1]
    return list(steps)
