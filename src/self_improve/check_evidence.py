"""Bounded observations from running frozen checks in a local trial."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from .sandbox import ProbeResult, SandboxError

if TYPE_CHECKING:
    from .engine import Check, Event, Round, State

Outcome = Literal["passed", "failed_once", "reproduced", "unstable", "inconclusive", "unrecorded"]


class CheckEvidence(TypedDict):
    outcome: Outcome
    source: NotRequired[Literal["baseline", "round", "before_round", "legacy"]]
    order: NotRequired[int]
    round: NotRequired[int]
    event: NotRequired[str]
    after_rounds: NotRequired[list[int]]
    current_code: NotRequired[bool]
    stale_verifier: NotRequired[bool]
    first: NotRequired[str]
    repeat: NotRequired[str]


def excerpt(text: str, limit: int = 1400) -> str:
    if len(text) <= limit:
        return text
    digest = hashlib.sha256(text.encode()).hexdigest()
    half = limit // 2
    return f"{text[:half]}\n[output shortened; sha256 {digest}]\n{text[-half:]}"


def probe_text(result: ProbeResult, *, limit: int = 1400) -> str:
    return (
        f"exit {result.returncode}\nstdout: {excerpt(result.stdout, limit)}"
        f"\nstderr: {excerpt(result.stderr, limit)}"
    )


def probe_fingerprint(result: ProbeResult) -> str:
    streams = (result.stdout, result.stderr)
    if any(len(text) > 3500 or "\nstderr: " in text for text in streams):
        payload = json.dumps([result.returncode, *streams])
    else:
        # Preserve stored cooldown keys when the old report included each stream in full.
        payload = probe_text(result, limit=3500)
    return hashlib.sha256(payload.encode()).hexdigest()


def result_kind(result: ProbeResult, expected: str, optional: bool) -> Outcome:
    if result.returncode == 0 and result.stdout == expected:
        return "passed"
    if optional and not (result.returncode == 1 and result.stdout.startswith("FAIL ")):
        return "inconclusive"
    return "failed_once"


def repeat_kind(first: ProbeResult, second: ProbeResult, outcome: Outcome) -> Outcome:
    if outcome == "inconclusive":
        return outcome
    return "reproduced" if first == second else "unstable"


def already_repeated(prior: CheckEvidence | None, item: CheckEvidence) -> bool:
    if item["outcome"] != "failed_once" or prior is None or "repeat" not in prior:
        return False
    return (
        prior.get("event") == item.get("event")
        and prior.get("after_rounds") == item.get("after_rounds")
        and prior.get("first") == item.get("first")
    )


def newer(item: CheckEvidence, prior: CheckEvidence) -> bool:
    return (item.get("current_code") is True, item.get("order", 0)) >= (
        prior.get("current_code") is True,
        prior.get("order", 0),
    )


def active_rounds(state: State) -> list[Round]:
    return [row for row in state["rounds"] if row["status"] in {"pending", "reviewed"}]


def committed_pass(item: CheckEvidence | None) -> bool:
    return (
        item is not None and item.get("source") == "baseline"
        and item.get("after_rounds") == [] and item["outcome"] == "passed"
    )


def covered_handoff_check(state: State, event: Event, check: Check) -> bool:
    """Reuse a current committed pass for the automatic handoff signals only."""
    if not state.get("predecessor") or state["rounds"]:
        return False
    base = state["base"]
    generated = {"startup": "startup", f"revision-{base}": "revision"}
    if event.get("automatic") is False or generated.get(event["id"].removeprefix("_")) != event["kind"]:
        return False
    saved = state.get("observations", {}).get(check["id"])
    return bool(
        saved and committed_pass(saved)
        and saved.get("event", "").removeprefix("_") in {*generated, f"recheck-{base}"}
    )


def observation_order(state: State) -> int:
    state["observation_count"] = state.get("observation_count", 0) + 1
    return state["observation_count"]


def round_evidence(row: Round) -> dict[str, CheckEvidence]:
    return {
        name: {
            "outcome": "passed",
            "source": "round",
            "event": row.get("verification_event", row["event"]),
            "order": row.get("verification_order", 0),
            "round": row["number"],
            "first": proof,
            "current_code": False,
        }
        for name, proof in row.get("verification", {}).items()
    }


def prior_check_evidence(state: State) -> dict[str, CheckEvidence]:
    latest: dict[str, CheckEvidence] = {}
    for row in state["rounds"]:
        if row.get("before"):
            latest.setdefault(
                row["check"],
                {
                    "outcome": "failed_once",
                    "source": "before_round",
                    "event": row["event"],
                    "round": row["number"],
                    "first": row["before"],
                    "current_code": False,
                },
            )
        for name, proof in round_evidence(row).items():
            if newer(proof, latest.get(name, {"outcome": "unrecorded"})):
                latest[name] = proof
    return latest


def snapshot_evidence(state: State) -> dict[str, CheckEvidence]:
    active = active_rounds(state)
    numbers = [row["number"] for row in active]
    latest = prior_check_evidence(state)
    verified = round_evidence(active[-1]) if active else {}
    for name, item in verified.items():
        latest[name] = {**item, "after_rounds": numbers, "current_code": True}
    for name, saved in state.get("observations", {}).items():
        observation: CheckEvidence = {**saved, "current_code": saved.get("after_rounds") == numbers}
        if newer(observation, latest.get(name, {"outcome": "unrecorded"})):
            latest[name] = observation
    return latest


def check_evidence(state: State) -> dict[str, CheckEvidence]:
    latest = snapshot_evidence(state)
    for name, reason in state.get("inconclusive", {}).items():
        prior = latest.get(name)
        if prior is None or not prior.get("order"):
            # Old versions kept the last inconclusive probe separately. Its order
            # relative to a saved round and the tested snapshot cannot be recovered.
            latest[name] = {"outcome": "inconclusive", "source": "legacy", "first": reason}
    if state.get("pending_write"):
        for item in latest.values():
            item.pop("current_code", None)
    return {
        c["id"]: latest.get(c["id"], {"outcome": "unrecorded"}) for c in state["settings"]["checks"]
    }


def unconfirmed_checks(evidence: dict[str, CheckEvidence]) -> dict[str, str]:
    return {
        name: item.get("repeat", item.get("first", ""))
        for name, item in evidence.items()
        if item["outcome"] in {"inconclusive", "unstable"}
        and (item.get("current_code") is True or item.get("source") == "legacy")
    }


def revision_reproduction_status(
    notice: dict[str, str], evidence: dict[str, CheckEvidence],
) -> dict[str, str]:
    if not (initial := notice.get("checks_to_reproduce")):
        return notice
    status = {**notice, "initially_failed_checks": initial}
    confirmed = {
        name for name, item in evidence.items()
        if item.get("current_code") is True and item["outcome"] in {"passed", "reproduced"}
    }
    pending = ", ".join(name for name in initial.split(", ") if name not in confirmed)
    if pending:
        status["checks_to_reproduce"] = pending
    else:
        status.pop("checks_to_reproduce")
    return status


def record_probe(
    state: State,
    event_id: str,
    check: Check,
    rounds: list[int],
    result: ProbeResult | SandboxError,
    first: ProbeResult | None,
) -> None:
    if isinstance(result, SandboxError):
        outcome: Outcome = "inconclusive"
        detail = excerpt(str(result))
    else:
        outcome = result_kind(result, check["stdout"], "inconclusive_exit" in check)
        detail = probe_text(result)
        if first is not None:
            outcome = repeat_kind(first, result, outcome)
    item: CheckEvidence = {
        "source": "baseline",
        "event": event_id,
        "outcome": outcome,
        "after_rounds": list(rounds),
        "first": detail,
    }
    if first is not None:
        item["first"], item["repeat"] = probe_text(first), detail
    observations = state.setdefault("observations", {})
    name = check["id"]
    previous = observations.get(name)
    if already_repeated(previous, item):
        return
    # Old states can have a verified baseline pass only in the observation being replaced.
    if committed_pass(previous) or committed_pass(item):
        state["inherited_guards"] = sorted({*state.get("inherited_guards", []), name})
    item["order"] = observation_order(state)
    observations[name] = item
    state.get("inconclusive", {}).pop(name, None)


def readable(text: str, limit: int = 180) -> str:
    # Terminal output can include escapes and embedded newlines from the project under test.
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def evidence_line(name: str, item: CheckEvidence) -> str:
    outcome = item["outcome"]
    if outcome == "unrecorded":
        return f"  {name}: no execution recorded"
    labels = {
        "passed": "passed",
        "failed_once": "failure observed once",
        "reproduced": "failure reproduced",
        "unstable": "results differed on repeat",
        "inconclusive": "could not confirm",
    }
    origin = item.get("event", "older record, revision and execution order unknown")
    if "round" in item:
        origin += f", round {item['round']}"
    if item.get("stale_verifier"):
        origin += ", prior pytest verifier"
    elif item.get("current_code") is False:
        origin += ", earlier trial code"
    label = f"  {name}: {labels[outcome]} ({origin})"
    if outcome in {"failed_once", "inconclusive", "reproduced", "unstable"}:
        label += f" — {readable(item.get('first', ''))}"
    if "repeat" in item and outcome in {"unstable", "inconclusive"}:
        label += f" → {readable(item['repeat'])}"
    return label
