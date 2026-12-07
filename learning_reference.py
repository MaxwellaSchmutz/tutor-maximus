"""Pure decision examples for v1.1. The server supplies validated facts from durable records."""
from dataclasses import dataclass
from policy_reference import POLICY


def round_status(kind, slots):
    sizes = POLICY["improvement_round_sizes"]
    if kind not in sizes or len(slots) != sizes[kind]:
        return "invalid_round"
    if any(value not in {"open", "pending", "independent_correct", "assisted", "invalid", "skipped"} for value in slots):
        return "invalid_round"
    if "open" in slots:
        return "in_progress"
    if "pending" in slots:
        return "awaiting_verification"
    return "cleared_at_this_level" if all(value == "independent_correct" for value in slots) else "repair_and_retry"


@dataclass(frozen=True)
class Probe:
    family: str
    outcome: str
    error_tag: str = ""
    fresh: bool = True
    unaided: bool = True
    verified: bool = True


def prerequisite_status(expected_error, probes):
    """Evaluate a single open suspicion, using only isolated probes of that skill."""
    if not expected_error:
        return "needs_review"
    passes = set()
    target_failures = set()
    for probe in probes:
        if not (probe.family and probe.fresh and probe.unaided and probe.verified):
            continue
        if probe.outcome == "pass":
            passes.add(probe.family)
        elif probe.outcome == "fail" and probe.error_tag == expected_error:
            target_failures.add(probe.family)
        elif probe.outcome == "fail":
            return "needs_review"
    if passes and target_failures:
        return "needs_review"
    threshold = POLICY["prerequisite_probe_families"]
    if len(target_failures) >= threshold:
        return "repair_prerequisite"
    if len(passes) >= threshold:
        return "return_to_current_application"
    return "collect_probe"


def vision_gate(snapshot_hash, result_hash, confirmed, transcription_consistent, grading_allowed):
    """Called after authorization and snapshot integrity validation; never grades a proof."""
    if not snapshot_hash:
        return "await_snapshot"
    if not result_hash:
        return "await_transcription"
    if snapshot_hash != result_hash:
        return "discard_stale_result"
    if not confirmed:
        return "clarify_transcription"
    if not transcription_consistent:
        return "review_original_ink"
    if not grading_allowed:
        return "hold_for_phase_close"
    return "send_to_authorized_verifier"
