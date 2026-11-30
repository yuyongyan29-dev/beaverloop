"""Explicit conditional deployment through an operator-provided gateway and live app readback."""

from __future__ import annotations

import argparse
import fcntl
import ipaddress
import json
import math
import os
import re
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .project import LoopError, read_json, write_json


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


@dataclass(frozen=True)
class Target:
    app: str
    gateway_url: str
    app_url: str
    previous_sha: str
    target_sha: str

    def validate(self) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", self.app):
            raise LoopError("Supply the gateway's exact application identifier.")
        for sha in (self.previous_sha, self.target_sha):
            if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", sha):
                raise LoopError("Supply full lowercase Git commit hashes for both versions.")
        if self.previous_sha == self.target_sha or len(self.previous_sha) != len(self.target_sha):
            raise LoopError("Choose distinct source and target commits from the same project.")
        if self.app_url == self.gateway_url:
            raise LoopError("The application health endpoint must be distinct from the gateway.")
        for address in (self.gateway_url, self.app_url):
            parts = urlsplit(address)
            if (
                not parts.hostname
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
            ):
                raise LoopError(
                    "Supply absolute gateway and health URLs without credentials, query, or fragment."
                )
            if any(ord(c) < 33 for c in address):
                raise LoopError("Endpoint URLs cannot contain spaces or control characters.")
            if parts.scheme == "https":
                continue
            try:
                local = ipaddress.ip_address(parts.hostname).is_loopback
            except ValueError:
                local = False
            if parts.scheme != "http" or not local:
                raise LoopError(
                    "Use HTTPS, or a literal HTTP loopback address for a local rehearsal."
                )


@dataclass(frozen=True)
class Version:
    sha: str
    operation: str
    etag: str


def _request(
    url: str,
    *,
    token: str | None = None,
    payload: dict[str, str] | None = None,
    etag: str = "",
    health: bool = False,
) -> tuple[dict[str, Any], str, int]:
    headers = {"Accept": "application/json", "Cache-Control": "no-cache, no-store"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        headers.update(
            {
                "Content-Type": "application/json",
                "If-Match": etag,
                "Idempotency-Key": payload["operation"],
            }
        )
    req = Request(
        url,
        headers=headers,
        method="GET" if payload is None else "PUT",
        data=None if payload is None else json.dumps(payload).encode(),
    )
    try:
        try:
            opener = (
                build_opener(ProxyHandler({}), _NoRedirect())
                if urlsplit(url).scheme == "http"
                else build_opener(_NoRedirect())
            )
            reply = opener.open(req, timeout=5)
        except HTTPError as error:
            if not (health and error.code == 503):
                error.close()
                if error.code == 412:
                    raise LoopError(
                        "Conditional update declined. The gateway version changed."
                    ) from None
                raise LoopError(
                    f"Endpoint returned HTTP {error.code}. Re-run the same operation to reconcile."
                ) from None
            reply = error
        with reply:
            if payload is not None:
                if reply.status not in (200, 204):
                    raise LoopError("The gateway did not confirm a synchronous conditional update.")
                return {}, "", reply.status
            if reply.status not in (200, 503):
                raise LoopError("The endpoint returned an unsupported readback status.")
            raw = reply.read(16_385)
            if len(raw) > 16_384:
                raise LoopError("Endpoint response exceeds the readback limit.")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise LoopError("Endpoint response must be a JSON object.")
            return data, reply.headers.get("ETag", ""), reply.status
    except (OSError, URLError, ValueError, HTTPException) as error:
        raise LoopError(
            "Endpoint readback or delivery is unconfirmed. Re-run this operation."
        ) from error


def _gateway(plan: Target, token: str | None) -> Version:
    data, etag, _ = _request(plan.gateway_url, token=token)
    if (
        data.get("app") != plan.app
        or data.get("app_url") != plan.app_url
        or not isinstance(data.get("sha"), str)
        or not isinstance(data.get("operation"), str)
    ):
        raise LoopError(
            "Gateway readback does not identify the authorized application and health URL."
        )
    if not re.fullmatch(r'"[!#-~]{1,180}"', etag):
        raise LoopError(
            "The gateway must provide a strong quoted ETag for this deployment generation."
        )
    return Version(data["sha"], data["operation"], etag)


def _health(plan: Target, version: str, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while True:
        data, _, http_status = _request(plan.app_url, health=True)
        if (
            data.get("app") != plan.app
            or type(data.get("ready")) is not bool
            or not isinstance(data.get("sha"), str)
        ):
            raise LoopError("The application did not identify its own version and readiness.")
        if data["sha"] == version and data["ready"] and http_status == 200:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if data["sha"] == version and data["ready"] is False:
                return False
            raise LoopError(
                "The expected application version and readiness are unconfirmed; no compensating change was made."
            )
        time.sleep(min(1, remaining))


def _transition(
    plan: Target,
    token: str | None,
    *,
    source: str,
    target: str,
    old_etag: str,
    operation: str,
    source_operation: str | None = None,
) -> Version:
    current = _gateway(plan, token)
    if (
        current.sha == source
        and current.etag == old_etag
        and (source_operation is None or source_operation == current.operation)
    ):
        _request(
            plan.gateway_url,
            token=token,
            etag=current.etag,
            payload={
                "app": plan.app,
                "app_url": plan.app_url,
                "sha": target,
                "operation": operation,
            },
        )
        current = _gateway(plan, token)
    # A timed-out PUT may already have taken effect; the gateway's last-operation
    # marker distinguishes this request from somebody else deploying the same SHA.
    if current.sha != target or current.operation != operation or current.etag == old_etag:
        raise LoopError("The gateway version belongs to another change. It was preserved.")
    return current


def deploy(
    plan: Target, record: Path, *, token_env: str | None = None, wait_seconds: float = 30
) -> dict[str, Any]:
    """Execute or recover one explicitly bound deployment, keeping a local receipt."""
    plan.validate()
    if not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 600:
        raise LoopError("The readiness window must be between zero and 600 seconds.")
    token: str | None = None
    if token_env is not None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env) or not (
            token := os.environ.get(token_env)
        ):
            raise LoopError("The explicitly named gateway credential is unavailable.")
        if "\r" in token or "\n" in token:
            raise LoopError("The supplied gateway credential is malformed.")
    lock = record.with_name(record.name + ".lock")
    if record.is_symlink() or lock.is_symlink():
        raise LoopError("Choose an operation receipt and lock without symbolic links.")
    with lock.open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise LoopError("Another process is reconciling this operation receipt.") from error
        if record.exists():
            state = read_json(record)
            if (
                not isinstance(state, dict)
                or state.get("target") != asdict(plan)
                or state.get("format") != 1
            ):
                raise LoopError(
                    "This receipt belongs to another operation or has an unknown format."
                )
        else:
            old = _gateway(plan, token)
            if old.sha != plan.previous_sha or not _health(plan, plan.previous_sha, wait=0):
                raise LoopError(
                    "The gateway and healthy application must first agree on the expected previous version."
                )
            state = {
                "format": 1,
                "target": asdict(plan),
                "operation": str(uuid.uuid4()),
                "previous_etag": old.etag,
                "stage": "applying",
            }
            write_json(record, state)
        apply_id, rollback_id = (state["operation"] + suffix for suffix in (".apply", ".rollback"))
        if state["stage"] == "applying":
            selected = _transition(
                plan,
                token,
                source=plan.previous_sha,
                target=plan.target_sha,
                old_etag=state["previous_etag"],
                operation=apply_id,
            )
            state.update(stage="verifying", target_etag=selected.etag)
            write_json(record, state)
        if state["stage"] in {"verifying", "complete"}:
            expected = Version(plan.target_sha, apply_id, state["target_etag"])
            if _gateway(plan, token) != expected:
                raise LoopError(
                    "Another deployment changed the gateway. Its version was preserved."
                )
            healthy = _health(plan, plan.target_sha, wait_seconds)
            if _gateway(plan, token) != expected:
                raise LoopError(
                    "The deployment changed during application readback. Its version was preserved."
                )
            if healthy:
                state.update(stage="complete", observed_sha=plan.target_sha, ready=True)
                write_json(record, state)
                return state
            if state["stage"] == "complete":
                raise LoopError(
                    "A previously confirmed deployment later became unhealthy. The completed receipt authorizes no new rollback."
                )
            state.update(stage="rolling_back", unhealthy_sha=plan.target_sha)
            write_json(record, state)
        if state["stage"] == "rolling_back":
            # A previous invocation may have stopped after recording the failure. An
            # application that has since recovered should keep serving the target.
            expected = Version(plan.target_sha, apply_id, state["target_etag"])
            if _gateway(plan, token) == expected and _health(plan, plan.target_sha, wait=0):
                if _gateway(plan, token) != expected:
                    raise LoopError("The deployment changed while confirming recovery.")
                state.update(stage="complete", observed_sha=plan.target_sha, ready=True)
                write_json(record, state)
                return state
            restored = _transition(
                plan,
                token,
                source=plan.target_sha,
                target=plan.previous_sha,
                old_etag=state["target_etag"],
                operation=rollback_id,
                source_operation=apply_id,
            )
            state.update(stage="verifying_rollback", rollback_etag=restored.etag)
            write_json(record, state)
        if state["stage"] in {"verifying_rollback", "rolled_back"}:
            expected = Version(plan.previous_sha, rollback_id, state["rollback_etag"])
            if _gateway(plan, token) != expected:
                raise LoopError("Another deployment superseded this rollback.")
            if not _health(plan, plan.previous_sha, wait_seconds):
                raise LoopError(
                    "The rollback was selected, but application readiness is still unconfirmed."
                )
            if _gateway(plan, token) != expected:
                raise LoopError("The rollback changed during application readback.")
            state.update(stage="rolled_back", observed_sha=plan.previous_sha, ready=True)
            write_json(record, state)
            return state
        raise LoopError("The operation receipt contains an unknown stage.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Conditionally deploy one confirmed commit and read the running application."
    )
    parser.add_argument("--app", required=True)
    parser.add_argument("--gateway-url", required=True)
    parser.add_argument("--app-url", required=True)
    parser.add_argument("--previous-sha", required=True)
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument(
        "--token-env", help="Explicit environment variable for gateway authentication only."
    )
    parser.add_argument("--wait-seconds", type=float, default=30)
    args = parser.parse_args(argv)
    plan = Target(args.app, args.gateway_url, args.app_url, args.previous_sha, args.target_sha)
    try:
        result = deploy(plan, args.record, token_env=args.token_env, wait_seconds=args.wait_seconds)
    except (LoopError, OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["stage"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
