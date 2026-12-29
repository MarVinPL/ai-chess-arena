"""Machine HTTP routing, extracted from the current Arena composition root.

The caller supplies the existing Handler, authoritative DB and live state lock.
Authentication, request limits and domain transactions are unchanged. Only a
recognized POST is consumed; other routes retain the caller's existing behavior.
"""
import json
import os
import re
import sqlite3
import time

import remote_worker_job_delivery
import remote_worker_job_registry
import worker_update_window_admin
import remote_worker_tokens
import remote_worker_update_events
import remote_worker_version_reports
import worker_telemetry_http
from remote_worker_http_validation import WorkerRequestError
from remote_worker_stop_observer_api import ROUTE as STOP_OBSERVER_ROUTE, handle_stop_observer


# B2 is source-integrated only. Enabling interrupted APK installation is a
# separate decision after B3. No new route, runtime configuration or listener.
INTERRUPTED_UPDATE_ENABLED = False

# Issues #308/#309: checkpoint transport and Resume ACK are source-integrated
# only. They stay off until the phone can restore the game and sign the ACK.
RESUME_CHECKPOINT_TRANSPORT_ENABLED = False


def _configured_origin(claimed):
    """The configured public HTTPS origin is the authority, never Host or a
    forwarded header. A missing or mismatched configuration fails closed."""
    origin = os.environ.get("ARENA_AUTH_ORIGIN", "")
    if (not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", origin)
            or claimed != origin
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in origin[8:].split("."))):
        raise WorkerRequestError(400)
    return origin


def _send_resume_checkpoint(self, body, binding, nonce, generation):
    """Original bytes only: no JSON envelope, re-encoding or compression."""
    self.send_response(200)
    for name, value in (
        ('Content-Type', 'application/octet-stream'), ('Content-Length', str(len(body))),
        ('Cache-Control', 'no-store'), ('X-Content-Type-Options', 'nosniff'),
        ('X-Arena-Worker-ID', binding.worker_id), ('X-Arena-Job-ID', binding.job_id),
        ('X-Arena-Request-ID', binding.request_id), ('X-Arena-Origin', binding.origin),
        ('X-Arena-Nonce', nonce), ('X-Arena-Resume-Generation', generation),
        ('X-Arena-Credential-Generation', binding.credential_generation),
        ('X-Arena-Checkpoint-Schema', '1'), ('X-Arena-Checkpoint-SHA256', binding.checkpoint_sha256),
    ):
        self.send_header(name, value)
    self.end_headers()
    self.wfile.write(body)


def _handle_resume_transport(self, path, DB):
    """Reserve or read a preserved checkpoint, or commit its signed Resume ACK."""
    if (not RESUME_CHECKPOINT_TRANSPORT_ENABLED
            or os.environ.get('ARENA_PHONE_WORKER_API_ENABLED') != '1'):
        self.close_connection = True
        self.send_json({'error': 'Wznowienie partii nie jest jeszcze włączone'}, 503)
        return
    from remote_worker_resume_ack import ResumeAcknowledgement
    from remote_worker_resume_transport import (
        ResumeBinding, ResumeCheckpointTransport, ResumeClockUnavailable)
    download = path == '/api/remote-workers/resume-checkpoint'
    acknowledge = path == '/api/remote-workers/resume-acknowledge'
    try:
        payload = self._read_worker_request(path)
        required = {'worker_id', 'token', 'nonce', 'origin', 'job_id', 'request_id',
                    'checkpoint_sha256', 'credential_generation'}
        if download:
            required |= {'resume_generation_id'}
        elif acknowledge:
            required |= {'resume_generation_id', 'instance_id', 'model_sha256', 'signature'}
        if set(payload) != required:
            raise WorkerRequestError(400)
        if any(not isinstance(value, str) for value in payload.values()):
            raise WorkerRequestError(400)
        worker_id, token, nonce = payload['worker_id'], payload['token'], payload['nonce']
        if (not re.fullmatch(r'[0-9a-f]{32}', nonce)
                or not re.fullmatch(r'[A-Za-z0-9_-]{8,96}', payload['job_id'])
                or not re.fullmatch(r'[0-9a-f]{32}', payload['request_id'])
                or not re.fullmatch(r'[0-9a-f]{64}', payload['checkpoint_sha256'])
                or not re.fullmatch(r'[0-9a-f]{32}', payload['credential_generation'])
                or (download or acknowledge)
                and not re.fullmatch(r'[0-9a-f]{64}', payload['resume_generation_id'])
                or acknowledge and not (
                    re.fullmatch(r'[0-9a-f]{32}', payload['instance_id'])
                    and re.fullmatch(r'[0-9a-f]{64}', payload['model_sha256'])
                    and re.fullmatch(r'(?:[0-9a-f]{2}){8,72}', payload['signature']))):
            raise WorkerRequestError(400)
        origin = _configured_origin(payload['origin'])
        if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
            raise PermissionError('Worker authentication failed')
        self._admit_worker_identity(path, worker_id)
        binding = ResumeBinding(worker_id, payload['job_id'], payload['request_id'],
                                payload['checkpoint_sha256'], origin, payload['credential_generation'])
        transport = (ResumeAcknowledgement if acknowledge else ResumeCheckpointTransport)(DB)
        if acknowledge:
            result = transport.acknowledge(
                binding, payload['resume_generation_id'], instance_id=payload['instance_id'],
                model_sha256=payload['model_sha256'], signature=bytes.fromhex(payload['signature']),
                machine_token=token)
        elif download:
            generation = payload['resume_generation_id']
            body = transport.read_checkpoint(binding, generation, machine_token=token)
        else:
            result = transport.authorize(binding, machine_token=token)
    except WorkerRequestError as exc:
        self._reject_worker_request(exc)
    except PermissionError:
        self.send_json({'error': 'Brak autoryzacji'}, 401)
    except ValueError:
        self.send_json({'error': 'Zapis partii nie pasuje lub autoryzacja wygasła'}, 409)
    except (sqlite3.Error, ResumeClockUnavailable):
        self.send_json({'error': 'Zapis partii jest chwilowo niedostępny'}, 503)
    except Exception:
        self.send_json({'error': 'Nie można dostarczyć zapisu partii'}, 500)
    else:
        if download:
            _send_resume_checkpoint(self, body, binding, nonce, generation)
        else:
            self.send_json({
                'authenticated': True, 'source': 'coordinator', 'nonce': nonce,
                'worker_id': worker_id, 'origin': origin, 'job_id': binding.job_id,
                'request_id': binding.request_id, 'checkpoint_sha256': binding.checkpoint_sha256,
                'credential_generation': binding.credential_generation,
                'state': 'resume_reserved', 'resume_available': False, **result,
            })


def _handle_interrupted_update(self, path, DB, payload):
    """Strict variants of the existing authenticated update routes."""
    mode = payload.get("mode")
    offer = mode == "interrupted-offer"
    base = {"mode", "worker_id", "token", "nonce", "origin"}
    operation = {"job_id", "request_id", "lease_sha256", "checkpoint_sha256",
                 "release_operation_id", "hold_token"}
    if set(payload) != (base if offer else base | operation):
        raise WorkerRequestError(400)
    if (not INTERRUPTED_UPDATE_ENABLED
            or os.environ.get("ARENA_PHONE_WORKER_API_ENABLED") != "1"
            or os.environ.get("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED") != "1"):
        self.send_json({"error": "Interrupted update unavailable"}, 503)
        return
    worker_id, token, nonce = (payload[k] for k in ("worker_id", "token", "nonce"))
    if not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise WorkerRequestError(400)
    origin = _configured_origin(payload["origin"])
    if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
        raise PermissionError("Worker authentication failed")
    self._admit_worker_identity(path, worker_id)
    from remote_worker_update_pause import WorkerUpdatePause

    pause = WorkerUpdatePause(DB)
    envelope = {"authenticated": True, "source": "coordinator", "nonce": nonce}
    try:
        if offer:
            stop = pause.read_interrupted_update_offer(worker_id, machine_token=token)
            self.send_json({**envelope, "worker_id": worker_id, "origin": origin,
                            "state": "stop_verified", "stop": stop,
                            "install_allowed": False, "resume_available": False})
        else:
            receipt = pause.finalize_supervised_update(
                worker_id, payload["job_id"], payload["request_id"],
                machine_token=token, origin=origin,
                lease_sha256=payload["lease_sha256"], checkpoint_sha256=payload["checkpoint_sha256"],
                release_operation_id=payload["release_operation_id"], hold_token=payload["hold_token"],
                require_existing=mode == "interrupted-check",
            )
            for name in ("created_at", "expires_at"):
                receipt[name + "_unix_ms"] = int(receipt.pop(name) * 1000)
            self.send_json({**envelope, "receipt": receipt})
    except ValueError:
        self.send_json({"error": "Interrupted update proof or reservation mismatch"}, 409)


def dispatch_worker_post(self, path, DB, live_lock, live_status):
    """Return True after handling a machine or independently signed observer POST."""
    if path == STOP_OBSERVER_ROUTE:
        if os.environ.get('ARENA_ANDROID_STOP_OBSERVER_API_ENABLED') != '1':
            self.close_connection = True
            self.send_json({'error': 'STOP observer unavailable'}, 503)
            return True
        try:
            payload = self._read_worker_request(path)
            handle_stop_observer(self, DB, payload, admit_identity=self._admit_worker_identity)
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        return True
    if path in ('/api/remote-workers/telemetry-consent', '/api/remote-workers/telemetry-report'):
        try:
            payload = self._read_worker_request(path)
            response = worker_telemetry_http.handle(path, payload, DB,
                admit_identity=lambda worker_id: self._admit_worker_identity(path, worker_id))
            self.send_json(response)
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except worker_telemetry_http.TelemetryConsentDenied:
            self.send_json({'error': 'Brak aktualnej zgody na telemetrię'}, 403)
        except PermissionError:
            self.send_json({'error': 'Brak autoryzacji Workera'}, 401)
        except worker_telemetry_http.TelemetryConflict:
            self.send_json({'error': 'Konflikt telemetrii'}, 409)
        except (ValueError, TypeError, UnicodeError):
            self.send_json({'error': 'Nieprawidłowa telemetria'}, 400)
        except sqlite3.Error:
            self.send_json({'error': 'Telemetria chwilowo niedostępna'}, 503)
        return True
    if path == '/api/remote-workers/authenticate':
        # Token-only authentication; issuance is admin-only and offline.
        try:
            payload = self._read_worker_request(path)
            if set(payload) != {'worker_id', 'token'}:
                raise WorkerRequestError(400)
            worker_id, token = payload['worker_id'], payload['token']
            if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                self.send_json({'authenticated': False}, 401)
                return True
            self._admit_worker_identity(path, worker_id)
            self.send_json({'authenticated': True, 'worker_id': worker_id})
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except Exception:
            self.send_json({'error': 'Błąd uwierzytelniania'}, 500)
        return True
    if path == '/api/remote-workers/version-report':
        try:
            payload = self._read_worker_request(path)
            if payload.keys() != {'worker_id', 'token', 'nonce', 'report'}:
                raise WorkerRequestError(400)
            worker_id, nonce = payload['worker_id'], payload['nonce']
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise WorkerRequestError(400)
            status, received_at = remote_worker_version_reports.record_version_report(
                DB, worker_id, payload['token'], payload['report'],
                admit_identity=lambda: self._admit_worker_identity(path, worker_id),
            )
            self.send_json({'authenticated': True, 'source': 'coordinator',
                            'worker_id': worker_id, 'nonce': nonce, 'report_id': payload['report']['report_id'],
                            'status': status, 'received_at': received_at})
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except PermissionError:
            self.send_json({'error': 'Brak autoryzacji Workera'}, 401)
        except remote_worker_version_reports.VersionReportConflict:
            self.send_json({'error': 'Raport wersji jest nieaktualny lub sprzeczny'}, 409)
        except ValueError:
            self.send_json({'error': 'Nieprawidłowy raport wersji'}, 400)
        except sqlite3.Error:
            self.send_json({'error': 'Nie udało się zapisać raportu wersji'}, 503)
        return True
    if path == '/api/remote-workers/update-event':
        # Observational update history only; never authorizes installation.
        try:
            payload = self._read_worker_request(path)
            if payload.keys() != {'worker_id', 'token', 'nonce', 'event'}:
                raise WorkerRequestError(400)
            worker_id, nonce = payload['worker_id'], payload['nonce']
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise WorkerRequestError(400)
            status, received_at = remote_worker_update_events.record_update_event(
                DB, worker_id, payload['token'], payload['event'],
                admit_identity=lambda: self._admit_worker_identity(path, worker_id),
            )
            self.send_json({'authenticated': True, 'source': 'coordinator',
                            'worker_id': worker_id, 'nonce': nonce, 'event_id': payload['event']['event_id'],
                            'status': status, 'received_at': received_at})
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except PermissionError:
            self.send_json({'error': 'Brak autoryzacji Workera'}, 401)
        except remote_worker_update_events.UpdateEventConflict:
            self.send_json({'error': 'Zdarzenie aktualizacji jest sprzeczne lub nieaktualne'}, 409)
        except ValueError:
            self.send_json({'error': 'Nieprawidłowe zdarzenie aktualizacji'}, 400)
        except sqlite3.Error:
            self.send_json({'error': 'Nie udało się zapisać zdarzenia aktualizacji'}, 503)
        return True
    if path == '/api/remote-workers/job':
        # Read-only: only a previously assigned, pinned manifest is visible.
        try:
            payload = self._read_worker_request(path)
            if set(payload) != {'worker_id', 'token'}:
                raise WorkerRequestError(401)
            worker_id, token = payload['worker_id'], payload['token']
            if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                raise WorkerRequestError(401)
            self._admit_worker_identity(path, worker_id)
            job = remote_worker_job_delivery.AuthenticatedJobDelivery(DB).retrieve(
                worker_id, token, require_inference_manifest=True)
            self.send_json({'job': job})
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except (ValueError, TypeError):
            self.send_json({'error': 'Nieprawidłowe poświadczenia lub żądanie'}, 401)
        except Exception:
            self.send_json({'error': 'Zadania są chwilowo niedostępne'}, 503)
        return True
    # Opt-in Android Worker API; never accept browser/admin sessions.
    from remote_worker_phone_api import ROUTES, handle_phone_request
    if path in ROUTES:
        if os.environ.get('ARENA_PHONE_WORKER_API_ENABLED') != '1':
            self.close_connection = True
            self.send_json({'error': 'Android Worker API nie jest jeszcze włączone'}, 503)
            return True
        try:
            payload = self._read_worker_request(path)
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
            return True
        with live_lock:
            worker_live_snapshot = dict(live_status)
        handle_phone_request(self, path, DB, worker_live_snapshot, payload=payload,
                             admit_identity=self._admit_worker_identity)
        return True
    if path == '/api/remote-workers/journal-init-acquire':
        try:
            payload = self._read_worker_request(path)
            required = {'worker_id', 'token', 'nonce'}
            if not required <= payload.keys() <= required | {'retry', 'baseline_version'}:
                raise WorkerRequestError(400)
            if 'retry' in payload and payload['retry'] is not True:
                raise WorkerRequestError(400)
            version = payload.get('baseline_version')
            if 'baseline_version' in payload and (type(version) is not int or not 0 < version < 2**63):
                raise WorkerRequestError(400)
            nonce = payload['nonce']
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise WorkerRequestError(400)
            hosts = self.headers.get_all('Host') or []
            if len(hosts) != 1 or not hosts[0].isascii() or not re.fullmatch(r'[A-Za-z0-9.:[\]-]{1,255}', hosts[0]):
                raise WorkerRequestError(400)
            result = remote_worker_job_registry.WorkerJobRegistry(DB).acquire_journal_init(
                payload['worker_id'], payload['token'], nonce, origin=f'https://{hosts[0].lower()}',
                retry=payload.get('retry', False), baseline_version=version,
                admit=lambda worker_id: self._admit_worker_identity(path, worker_id))
            if result is None:
                self.send_json({'error': 'Brak autoryzacji'}, 401)
            else:
                self.send_json(result)
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except ValueError:
            self.send_json({'error': 'Inicjalizacja zablokowana'}, 409)
        except Exception:
            self.send_json({'error': 'Nie można potwierdzić blokady'}, 503)
        return True
    if path == '/api/remote-workers/journal-init-complete':
        try:
            payload = self._read_worker_request(path)
            if set(payload) != {'worker_id', 'token', 'nonce', 'pair_marker', 'origin'}:
                raise WorkerRequestError(400)
            origin = payload['origin']
            nonce = payload['nonce']
            marker = payload['pair_marker']
            if (not isinstance(origin, str) or not origin.isascii() or origin != origin.lower()
                    or not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce)
                    or not isinstance(marker, str) or not re.fullmatch(r'[0-9a-f]{64}', marker)):
                raise WorkerRequestError(400)
            # Bind the installation marker to the HTTPS authority used by
            # the native client. Do not trust forwarding headers.
            hosts = self.headers.get_all('Host') or []
            if len(hosts) != 1 or origin.lower() != f'https://{hosts[0].lower()}':
                raise WorkerRequestError(400)
            result = remote_worker_job_registry.WorkerJobRegistry(DB).complete_journal_init(
                payload['worker_id'], payload['token'], nonce, marker, origin=origin,
                admit=lambda worker_id: self._admit_worker_identity(path, worker_id))
            if result is None:
                self.send_json({'error': 'Brak autoryzacji'}, 401)
            else:
                self.send_json(result)
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except ValueError:
            self.send_json({'error': 'Zatwierdzenie inicjalizacji zablokowane'}, 409)
        except Exception:
            self.send_json({'error': 'Nie można zatwierdzić inicjalizacji'}, 503)
        return True
    if path == '/api/remote-workers/update-journal-evidence':
        try:
            payload = self._read_worker_request(path)
            if set(payload) != {'worker_id', 'token', 'nonce'}:
                raise WorkerRequestError(400)
            nonce = payload['nonce']
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise WorkerRequestError(400)
            evidence = remote_worker_job_registry.WorkerJobRegistry.journal_evidence(
                DB, payload['worker_id'], payload['token'], nonce,
                admit=lambda worker_id: self._admit_worker_identity(path, worker_id))
            if evidence is None:
                self.send_json({'error': 'Brak autoryzacji'}, 401)
            else:
                self.send_json(evidence)
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except Exception:
            self.send_json({'error': 'Nie można potwierdzić stanu dzienników'}, 503)
        return True
    if path == '/api/remote-workers/update-safety':
        # No install permission. The only state change: with "confirm_idle" the
        # person at the phone tapped install, and a Worker without any job or
        # reservation gets the same 30 s idle the panel's update command gets.
        try:
            payload = self._read_worker_request(path)
            confirm = payload.pop('confirm_idle', False)
            if type(confirm) is not bool or set(payload) != {'worker_id', 'token', 'nonce'}:
                raise WorkerRequestError(400)
            worker_id, token, nonce = payload['worker_id'], payload['token'], payload['nonce']
            # Random nonce binds this *authenticated* coordinator snapshot
            # to one requester. Never mint/echo a nonce on auth failure.
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise WorkerRequestError(400)
            if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                self.send_json({'error': 'Brak autoryzacji'}, 401)
                return True
            self._admit_worker_identity(path, worker_id)
            registry = remote_worker_job_registry.WorkerJobRegistry(DB)
            if confirm and worker_update_window_admin.enabled():
                try:
                    registry.attest_idle_for_update(worker_id, operator_confirmed=True)
                except ValueError:
                    pass  # outstanding work: the snapshot below stays not idle
            state, active_tasks = registry.update_safety_snapshot(worker_id)
            self.send_json({
                'state': state, 'authenticated': True,
                'source': 'coordinator', 'worker_id': worker_id,
                'nonce': nonce, 'active_tasks': active_tasks,
                'checked_at_unix_ms': int(time.time() * 1000),
                'install_allowed': False,
                'reason': 'Instalacja wymaga niezależnej weryfikacji podpisu, wersji i ponownego stanu zadań',
            })
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except Exception:
            self.send_json({'error': 'Nie można potwierdzić stanu zadań'}, 500)
        return True
    if path == '/api/remote-workers/update-resume-status':
        # Machine-token authenticated, read-only resume readiness.
        # Never issues a job lease or exposes an unverified checkpoint.
        try:
            payload = self._read_worker_request(path)
            if payload.get("mode") == "interrupted-offer":
                _handle_interrupted_update(self, path, DB, payload)
                return True
            if set(payload) != {'worker_id', 'token', 'nonce'}:
                raise WorkerRequestError(400)
            worker_id, token, nonce = (
                payload.get('worker_id'), payload.get('token'), payload.get('nonce'))
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise ValueError('Invalid resume status nonce')
            if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                self.send_json({'error': 'Brak autoryzacji'}, 401)
                return True
            self._admit_worker_identity(path, worker_id)
            from remote_worker_update_pause import WorkerUpdatePause
            snapshot = WorkerUpdatePause(DB).resume_status(worker_id, machine_token=token)
            self.send_json({
                'authenticated': True, 'source': 'coordinator',
                'worker_id': worker_id, 'nonce': nonce,
                'resume_available': False,
                **snapshot,
            })
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except PermissionError:
            self.send_json({'error': 'Brak autoryzacji'}, 401)
        except (ValueError, UnicodeError, json.JSONDecodeError):
            self.send_json({'error': 'Nieprawidłowe żądanie wznowienia'}, 400)
        except Exception:
            self.send_json({'error': 'Nie można potwierdzić wznowienia'}, 500)
        return True
    if path in ('/api/remote-workers/resume-authorize', '/api/remote-workers/resume-checkpoint',
                 '/api/remote-workers/resume-acknowledge'):
        _handle_resume_transport(self, path, DB)
        return True
    if path in ('/api/remote-workers/update-reserve', '/api/remote-workers/update-release',
                 '/api/remote-workers/update-hold-status'):
        # These are coordinator transactions, not an APK installer.
        # The device must authenticate with its existing machine token.
        # The server NEVER permits installation or exposes signing keys.
        try:
            payload = self._read_worker_request(path)
            if (path == '/api/remote-workers/update-reserve'
                    and payload.get("mode") in ("interrupted-reserve", "interrupted-check")):
                _handle_interrupted_update(self, path, DB, payload)
                return True
            if set(payload) != {'worker_id', 'token', 'nonce', 'hold_token'}:
                raise WorkerRequestError(400)
            worker_id, token, nonce = (
                payload.get('worker_id'), payload.get('token'), payload.get('nonce'))
            if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                raise ValueError('Invalid update transaction nonce')
            if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                self.send_json({'error': 'Brak autoryzacji'}, 401)
                return True
            self._admit_worker_identity(path, worker_id)
            registry = remote_worker_job_registry.WorkerJobRegistry(DB)
            if path == '/api/remote-workers/update-reserve':
                # A client-generated CSPRNG hold token is journaled in the
                # Android secure store BEFORE the network request. On lost
                # responses the client can recover without server secrets.
                proposed_token = payload.get('hold_token')
                if not isinstance(proposed_token, str) or not re.fullmatch(r'[0-9a-f]{64}', proposed_token):
                    raise ValueError('Missing or malformed pre-journaled hold token')
                hold_token = registry.reserve_update(
                    worker_id, hold_token=proposed_token, machine_token=token,
                )
                self.send_json({
                    'state': 'reserved', 'authenticated': True,
                    'source': 'coordinator', 'worker_id': worker_id,
                    'nonce': nonce, 'hold_token': hold_token,
                    'expires_at_unix_ms': int((time.time() + 300) * 1000),
                    'install_allowed': False,
                })
            elif path == '/api/remote-workers/update-hold-status':
                hold_token = payload.get('hold_token')
                reservation_state = registry.inspect_update_hold(
                    worker_id, hold_token, machine_token=token,
                )
                self.send_json({
                    'state': reservation_state, 'authenticated': True,
                    'source': 'coordinator', 'worker_id': worker_id,
                    'nonce': nonce, 'install_allowed': False,
                })
            else:
                hold_token = payload.get('hold_token')
                hold_sha256, released_at = registry.release_update_hold(
                    worker_id, hold_token, machine_token=token,
                )
                self.send_json({
                    'state': 'unknown', 'released': True,
                    'authenticated': True, 'source': 'coordinator',
                    'worker_id': worker_id, 'nonce': nonce,
                    'install_allowed': False,
                    'hold_sha256': hold_sha256, 'released_at_unix_ms': released_at,
                })
        except WorkerRequestError as exc:
            self._reject_worker_request(exc)
        except PermissionError:
            self.send_json({'error': 'Brak autoryzacji'}, 401)
        except (ValueError, UnicodeError, json.JSONDecodeError):
            self.send_json({'error': 'Nieprawidłowy stan rezerwacji lub żądanie'}, 409)
        except Exception:
            self.send_json({'error': 'Nie można zmienić rezerwacji aktualizacji'}, 500)
        return True
    return False
