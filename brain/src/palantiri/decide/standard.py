"""The six standard questions. Their instructions are normative wording."""

from __future__ import annotations

from palantiri.decide.base import Question

ADDRESSED_TO_AGENT = Question(
    "addressed_to_agent",
    "predicate",
    "Is this transcript chunk a request or instruction addressed to the computer assistant (as opposed "
    "to background talk, a phone call, or the user talking to someone else)?",
)
TARGET = Question(
    "target",
    "choice",
    "The user referred to something on screen (for example 'this' or 'that'). Which candidate element "
    "do they most likely mean?",
)
STEP_DONE = Question(
    "step_done",
    "predicate",
    "Looking at the latest screenshot, has the expected effect described in the text happened?",
)
RISK = Question(
    "risk",
    "score",
    "Is executing this computer action right now irreversible and high-risk? High only for: sending a "
    "message, email or post (pressing Send, or Return in a message box), deleting files or data, "
    "purchases and payments, entering a password or other credentials. Everything else is low, even "
    "when it changes something: opening, navigating, scrolling, typing into ordinary fields, editing a "
    "draft, saving, closing or quitting an app, dragging, copying, pasting.",
    levels=5,
)
NEEDS_REPLAN = Question(
    "needs_replan",
    "predicate",
    "Given the latest screenshot and the plan in the text, is the plan stale (the screen changed in a "
    "way that makes the remaining steps wrong, e.g. a dialog, error, login wall or a different app "
    "appeared)?",
)
INTENT_COMPLETE = Question(
    "intent_complete",
    "predicate",
    "This is a partial live transcript; the speaker may still be talking. Does it already contain a "
    "complete, actionable request (what to do and on what), so an assistant could start acting now "
    "without waiting for the rest?",
)

STANDARD: dict[str, Question] = {
    q.name: q for q in (ADDRESSED_TO_AGENT, TARGET, STEP_DONE, RISK, NEEDS_REPLAN, INTENT_COMPLETE)
}


def question(name: str, **changes) -> Question:
    """A standard question, optionally with options/levels filled in."""
    return STANDARD[name].with_(**changes) if changes else STANDARD[name]
