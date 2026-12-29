"""Opt-in machine-authenticated Android Worker API gateway.

No worker HTTP operation may assign an inference job, transition a lease to
complete, or create an Arena checkpoint. Only the trusted tournament
coordinator can do so. Live phone inference remains DISABLED independently.
"""
import json
import os
import re

from remote_worker_tokens import WorkerTokenStore
from remote_worker_http_validation import WorkerRequestError

NONCE = re.compile(r"[0-9a-f]{32}\Z")
ROUTES = frozenset({
    "/api/remote-workers/job-poll",
    "/api/remote-workers/ready",
    "/api/remote-workers/job-result",
    "/api/remote-workers/update-pause-poll",
    "/api/remote-workers/native-stop-handoff",
    "/api/remote-workers/native-stop-handoff-status",
    "/api/remote-workers/native-stop-proof-poll",
    "/api/remote-workers/native-stop-report",
    "/api/remote-workers/native-stop-recovery",
    "/api/remote-workers/board-view",
    "/api/remote-workers/model-source",
    "/api/remote-workers/resource-poll",
    "/api/remote-workers/resource-validate",
    "/api/remote-workers/resource-models",
    "/api/remote-workers/resource-request",
    "/api/remote-workers/resource-complete",
    "/api/remote-workers/resource-challenge",
    "/api/remote-workers/resource-prove",
    "/api/remote-workers/command-poll",
    "/api/remote-workers/command-result",
    "/api/remote-workers/push-register",
    "/api/remote-workers/sleep-diary",
    "/api/remote-workers/limit-poll",
    "/api/remote-workers/limit-result",
})


def handle_phone_request(handler, path, db, live, *, payload, admit_identity):
    """Handle a recognized phone route; caller must check separate enable flag."""
    if path not in ROUTES:
        return False

    try:
        fields = set(payload)
        if path.endswith("/ready") and "protocol_version" in fields:
            fields.remove("protocol_version")
            # #869: engine_id only together with protocol_version (v5).
            fields.discard("engine_id")
        elif path.endswith("/command-poll"):
            fields.discard("cached")
            fields.discard("comparison")
            fields.discard("speed")
            fields.discard("llama_enabled")
        elif path.endswith("/command-result"):
            fields.discard("detail")
            fields.discard("install")
        if fields != (
            {"worker_id", "token", "nonce", "model_sha256"}
            if path.endswith("/ready") else
            {"worker_id", "token", "nonce", "reservation_id", "purpose"}
            if path.endswith("/resource-validate") else
            {"worker_id", "token", "nonce", "model_id", "version_id"}
            if path.endswith("/resource-request") else
            {"worker_id", "token", "nonce", "origin", "model_id", "version_id"}
            if path.endswith("/resource-challenge") else
            {"worker_id", "token", "nonce", "origin", "model_id", "version_id", "challenge_id", "observation"}
            if path.endswith("/resource-prove") else
            {"worker_id", "token", "nonce", "reservation_id", "outcome", "sha256", "size_bytes"}
            if path.endswith("/resource-complete") else
            {"worker_id", "token", "nonce", "allowed"}
            if path.endswith("/command-poll") else
            {"worker_id", "token", "nonce", "command_id", "outcome", "reason"}
            if path.endswith("/command-result") else
            {"worker_id", "token", "nonce", "package_name", "push_token"}
            if path.endswith("/push-register") else
            {"worker_id", "token", "nonce", "entries"}
            if path.endswith("/sleep-diary") else
            {"worker_id", "token", "nonce", "proposal_id", "outcome"}
            if path.endswith("/limit-result") else
            {"worker_id", "token", "nonce", "result"}
            if path.endswith("/job-result") else
            {"worker_id", "token", "nonce", "job_id", "lease_token"}
            if path.endswith("/native-stop-handoff") else
            {"worker_id", "token", "nonce", "job_id", "lease_sha256"}
            if path.endswith("/native-stop-handoff-status") else
            {"worker_id", "token", "nonce", "job_id", "request_id", "lease_token"}
            if path.endswith(("/native-stop-report", "/native-stop-recovery")) else
            {"worker_id", "token", "nonce"}
        ):
            raise ValueError("Unexpected protocol fields")
        worker_id, token, nonce = (
            payload.get("worker_id"), payload.get("token"), payload.get("nonce"),
        )
        if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
            raise ValueError("Invalid nonce")
    except (UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        handler.send_json({"error": "Nieprawidłowe żądanie Workera"}, 400)
        return True

    if path.endswith(("/native-stop-handoff", "/native-stop-handoff-status", "/native-stop-proof-poll", "/native-stop-recovery", "/native-stop-report")):
        from remote_worker_update_pause import WorkerUpdatePause
        try:
            admit = lambda: admit_identity(path, worker_id)
            if path.endswith("/native-stop-handoff"):
                if os.environ.get("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED") != "1":
                    handler.send_json({"error": "STOP observer unavailable"}, 503)
                    return True
                result = WorkerUpdatePause(db).offer_native_stop_handoff(
                    worker_id, payload["job_id"], payload["lease_token"], token, admit=admit,
                )
                handler.send_json(dict(result, authenticated=True, source="coordinator",
                                       worker_id=worker_id, nonce=nonce))
                return True
            if path.endswith("/native-stop-handoff-status"):
                if os.environ.get("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED") != "1":
                    handler.send_json({"error": "STOP observer unavailable"}, 503)
                    return True
                result = WorkerUpdatePause(db).read_supervised_handoff_status(
                    worker_id, payload["job_id"], payload["lease_sha256"], token, admit=admit,
                )
                handler.send_json(dict(result, authenticated=True, source="coordinator",
                                       worker_id=worker_id, nonce=nonce))
                return True
            if path.endswith("/native-stop-proof-poll"):
                if os.environ.get("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED") != "1":
                    handler.send_json({"error": "STOP observer unavailable"}, 503)
                    return True
                result = WorkerUpdatePause(db).read_supervised_stop_for_worker(worker_id, token, admit=admit)
                handler.send_json(dict(result, authenticated=True, source="coordinator",
                                       worker_id=worker_id, nonce=nonce))
                return True
            args = (worker_id, payload["job_id"], payload["request_id"], payload["lease_token"], token)
            if path.endswith("/native-stop-recovery"):
                result = WorkerUpdatePause.validate_native_stop(db, *args, admit=admit)
            else:
                result = WorkerUpdatePause(db).record_native_stop(*args, admit=admit)
            handler.send_json(dict(result, authenticated=True, source="coordinator",
                                   worker_id=worker_id, nonce=nonce))
        except PermissionError:
            handler.send_json({"error": "Brak autoryzacji Workera"}, 401)
        except WorkerRequestError as exc:
            handler.close_connection = True
            handler.send_json({"error": "Limit żądań"}, exc.status)
        except (ValueError, TypeError):
            handler.send_json({"error": "Niedozwolony lub nieaktualny stan Workera"}, 409)
        except Exception:
            handler.send_json({"error": "Nie można obsłużyć żądania Workera"}, 500)
        return True

    if not WorkerTokenStore(db).authenticate(worker_id, token):
        # Never return or echo worker identity/nonce in an unauthorized response.
        handler.send_json({"error": "Brak autoryzacji Workera"}, 401)
        return True

    try:
        admit_identity(path, worker_id)
    except WorkerRequestError as exc:
        handler.close_connection = True
        handler.send_json({'error': 'Limit żądań'}, exc.status)
        return True

    response = {
        "authenticated": True,
        "source": "coordinator",
        "worker_id": worker_id,
        "nonce": nonce,
    }
    try:
        if path.endswith("/job-poll"):
            from remote_worker_inference_delivery import WorkerInferenceDelivery
            assignment = WorkerInferenceDelivery(db).poll_authenticated_assignment(
                worker_id, machine_token=token,
            )
            if assignment["state"] == "assigned":
                # #359: display evidence only; it does not touch the lease.
                import remote_worker_execution_view
                remote_worker_execution_view.current.note_delivery(
                    worker_id, assignment["job"]["job_id"])
            response.update(assignment)
        elif path.endswith(("/resource-poll", "/resource-validate")):
            import time
            from remote_worker_resource_reservations import WorkerResourceReservations
            args = {}
            if path.endswith("/resource-validate"):
                rid, purpose = payload["reservation_id"], payload["purpose"]
                if not isinstance(rid, str) or not re.fullmatch(r"[a-f0-9]{64}", rid) or purpose not in ("prepare_gguf", "benchmark"):
                    raise ValueError("Invalid resource identity")
                args = dict(reservation_id=rid, purpose=purpose)
                WorkerResourceReservations(db, clock=time.time).keep_alive(
                    worker_id, machine_token=token, **args)
            response.update(WorkerResourceReservations(db, clock=time.time).transport_snapshot(worker_id, machine_token=token, **args))
        elif path.endswith(("/resource-models", "/resource-request", "/resource-complete")):
            # #830 variant A: the phone itself starts and reports preparation.
            import time
            from remote_worker_resource_reservations import WorkerPreparationRequests
            requests = WorkerPreparationRequests(db, clock=time.time)
            if path.endswith("/resource-models"):
                response.update(requests.models(worker_id, machine_token=token))
            elif path.endswith("/resource-request"):
                response.update(requests.request(
                    worker_id, payload["model_id"], payload["version_id"], machine_token=token,
                ))
            else:
                response.update(requests.complete(
                    worker_id, payload["reservation_id"], payload["outcome"],
                    payload["sha256"], payload["size_bytes"], machine_token=token,
                ))
        elif path.endswith(("/resource-challenge", "/resource-prove")):
            # #853: first download when the coordinator does not know the Worker is idle.
            import time
            from remote_worker_preparation_proof import WorkerPreparationProof
            from worker_backend import _configured_origin
            proof = WorkerPreparationProof(db, clock=time.time)
            model = (payload["model_id"], payload["version_id"])
            bound = dict(origin=_configured_origin(payload["origin"]), machine_token=token)
            if path.endswith("/resource-challenge"):
                response.update(proof.challenge(worker_id, *model, **bound))
            else:
                response.update(proof.prove(worker_id, payload["challenge_id"], *model,
                                            payload["observation"], **bound))
        elif path.endswith(("/command-poll", "/command-result")):
            from worker_command_admin import enabled
            if not enabled():
                response["state"] = "disabled"
            else:
                from remote_worker_commands import WorkerCommands
                commands = WorkerCommands(db)
                if path.endswith("/command-poll"):
                    response.update(commands.poll(worker_id, payload["allowed"], machine_token=token,
                                                  cached=payload.get("cached"),
                                                  comparison=payload.get("comparison"),
                                                  speed=payload.get("speed"),
                                                  llama_enabled=payload.get("llama_enabled")))
                else:
                    response.update(commands.report(worker_id, payload["command_id"], payload["outcome"],
                                                    payload["reason"], machine_token=token,
                                                    detail=payload.get("detail"),
                                                    install=payload.get("install", False)))
        elif path.endswith("/push-register"):
            from worker_command_admin import enabled
            from worker_push import client_config
            package = payload["package_name"]
            if not isinstance(package, str) or len(package) > 120:
                raise ValueError("Invalid package")
            config = client_config(package) if enabled() else None
            if config is None:
                response["state"] = "disabled"
            elif payload["push_token"] is None:
                response.update(state="config", **config)
            else:
                from remote_worker_commands import WorkerCommands
                response.update(WorkerCommands(db).register_push(worker_id, payload["push_token"], machine_token=token))
        elif path.endswith("/sleep-diary"):
            from remote_worker_sleep_diary import WorkerSleepDiary
            response.update(WorkerSleepDiary(db).record(worker_id, payload["entries"], machine_token=token))
        elif path.endswith(("/limit-poll", "/limit-result")):
            # #912: a suggestion for the person at the phone, never an order.
            from worker_limit_proposals import WorkerLimitProposals
            proposals = WorkerLimitProposals(db)
            if path.endswith("/limit-poll"):
                response.update(proposals.poll(worker_id, machine_token=token))
            else:
                response.update(proposals.report(worker_id, payload["proposal_id"], payload["outcome"],
                                                 machine_token=token))
        elif path.endswith("/model-source"):
            from remote_worker_model_registry import worker_assignment_source
            approved = worker_assignment_source(db, worker_id, token)
            response.update(state="approved_metadata_only", model=approved)
        elif path.endswith("/ready"):
            from remote_worker_inference_delivery import WorkerInferenceDelivery
            response["state"] = WorkerInferenceDelivery(db).register_local_ready(
                worker_id, payload["model_sha256"], payload.get("protocol_version", 2), machine_token=token,
                engine_id=payload.get("engine_id"),
            )
        elif path.endswith("/job-result"):
            from remote_worker_inference_delivery import WorkerInferenceDelivery
            response.update(WorkerInferenceDelivery(db).submit_authenticated_inference_result(
                worker_id, payload["result"], machine_token=token,
            ))
        elif path.endswith("/update-pause-poll"):
            from remote_worker_update_pause import WorkerUpdatePause
            response["instruction"] = WorkerUpdatePause(db).poll_stop_instruction(worker_id)
            response["install_allowed"] = False
        elif path.endswith("/board-view"):
            from remote_worker_board_view import worker_board_snapshot
            response.update(worker_board_snapshot(db, worker_id, live))
            from remote_worker_activity import worker_activity
            response["activity"] = worker_activity(db, worker_id, live)
        handler.send_json(response)
    except PermissionError:
        handler.send_json({"error": "Brak autoryzacji Workera"}, 401)
    except WorkerRequestError as exc:
        handler.send_json({"error": "Nieprawidłowe żądanie Workera"}, exc.status)
    except (ValueError, TypeError, json.JSONDecodeError):
        # A stale/invalid result is a conflict; no lease or checkpoint changed.
        code = 409 if path.endswith(("/job-result", "/native-stop-report", "/model-source", "/resource-poll", "/resource-validate",
                                        "/resource-models", "/resource-request", "/resource-complete",
                                        "/resource-challenge", "/resource-prove",
                                        "/command-result", "/push-register", "/limit-result")) else 400
        handler.send_json({"error": "Niedozwolony lub nieaktualny stan Workera"}, code)
    except Exception:
        # Never disclose secrets, private paths, database schemas or tracebacks.
        handler.send_json({"error": "Nie można obsłużyć żądania Workera"}, 500)
    return True
