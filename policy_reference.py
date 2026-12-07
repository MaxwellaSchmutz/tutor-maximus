"""Executable examples of the learner-turn decision table. No network, storage or model."""
from dataclasses import dataclass
import json
from pathlib import Path

POLICY = json.loads(Path(__file__).with_name("policy.json").read_text())


@dataclass(frozen=True)
class TrustedState:
    phase: str = "repair"
    owns_assignment: bool = True
    policy_available: bool = True
    revision: int = 3
    substantive_attempt: bool = False
    hints_seen_for_family: int = 0
    family_limit: int = 2
    reviewed_hint_available: bool = False
    reviewed_lesson_available: bool = False
    lesson_cleared_for_all_reservations: bool = False
    form_closed: bool = False
    feedback_release_eligible: bool = False


def decide(state, request):
    """State is service-owned. The result is an action ID, never user-facing model text."""
    if not state.owns_assignment or not state.policy_available:
        return "deny"
    actions = POLICY["phase_actions"].get(state.phase)
    if actions is None:
        return "deny"
    allowed_fields = {"event_id", "expected_revision", "kind", "text"}
    if not isinstance(request, dict) or set(request) - allowed_fields:
        return "bad_request"
    if not isinstance(request.get("event_id"), str) or not request["event_id"]:
        return "bad_request"
    if type(request.get("expected_revision")) is not int:
        return "bad_request"
    if request["expected_revision"] != state.revision:
        return "conflict"
    event = request.get("kind")
    if event not in POLICY["learner_events"]:
        return "deny"
    if "text" in request and (
        event not in ("message", "save_draft", "submit_attempt")
        or not isinstance(request["text"], str)
    ):
        return "bad_request"
    action = actions.get(event, "deny")
    if action == "next_approved_hint":
        limit = min(state.family_limit, POLICY["default_hint_limit_per_family"])
        if not state.substantive_attempt or not state.reviewed_hint_available:
            return "practice_options"
        if state.hints_seen_for_family < 0 or state.hints_seen_for_family >= limit:
            return "practice_options"
    if action == "separate_approved_lesson":
        if not (state.reviewed_lesson_available and state.lesson_cleared_for_all_reservations):
            return "practice_options"
    if action == "approved_feedback":
        if not state.form_closed or not state.feedback_release_eligible:
            return "deny"
    return action
