"""Session/Origin boundary for browser-facing Arena HTTP routes.

Machine POST and public release-feed GET are handled by the composition root
before entry. The existing session and Origin semantics are intentionally kept.
"""
import json

import arena_auth
import arena_route_policy
import web_account_admin
import worker_credential_admin
import worker_update_window_admin
import worker_label_admin
import worker_preparation_admin
import worker_idle_recovery_admin
import worker_command_admin
from web_panel_read_api import dispatch_panel_read
from web_panel_write_api import dispatch_panel_write
from web_role_projection import RoleView


_LOGIN_REDIRECT_PAGES = frozenset(('/graph', '/remote-workers', '/users'))


def _redirect_to_login(self):
    """Browser page without a session: send the user to the login form, not raw JSON."""
    self.send_response(303)
    self.send_header('Location', '/login?expired=1')
    self.send_header('Cache-Control', 'no-store')
    self.send_header('Content-Length', '0')
    self.end_headers()


def dispatch_panel_get(self, path, raw_path, *, DB, lock, state, get_live,
                       search_hf_models, _read_tournament_events, _event_journal,
                       tournament_preflight, authority=None):
    if authority is not None:
        return _dispatch_get_v2(
            self, path, raw_path, authority, DB=DB, lock=lock, state=state,
            get_live=get_live, search_hf_models=search_hf_models,
            _read_tournament_events=_read_tournament_events,
            _event_journal=_event_journal, tournament_preflight=tournament_preflight)
    user = self.authenticated_user()
    if path == '/api/auth/status':
        self.send_json({'authenticated': bool(user), 'username': user})
        return
    if path == '/login':
        if user:
            self.send_response(303); self.send_header('Location', '/'); self.end_headers()
        else:
            self.send_html_file('login.html')
        return
    if path == '/' and not user:
        self.send_html_file('login.html')
        return
    if not user:
        if path in _LOGIN_REDIRECT_PAGES:
            _redirect_to_login(self)
            return
        self.send_json({'error': 'Wymagane logowanie', 'login_url': '/login'}, 401)
        return
    dispatch_panel_read(
        self, path, raw_path, user, DB=DB, lock=lock, state=state,
        get_live=get_live, search_hf_models=search_hf_models,
        _read_tournament_events=_read_tournament_events,
        _event_journal=_event_journal, tournament_preflight=tournament_preflight,
    )


def dispatch_panel_post(self, path, *, DB=None, lock, state, do_step, run_local_game,
                        stop_local_game, reset_local_game, get_tournament_thread,
                        get_tournament_stop_event, start_tournament,
                        _read_tournament_events, LIVE_EVENT_RETENTION_SECONDS,
                        fetch_hf_license_evidence, authority=None):
    if authority is not None:
        return _dispatch_post_v2(
            self, path, authority, DB=DB, lock=lock, state=state, do_step=do_step,
            run_local_game=run_local_game, stop_local_game=stop_local_game,
            reset_local_game=reset_local_game, get_tournament_thread=get_tournament_thread,
            get_tournament_stop_event=get_tournament_stop_event,
            start_tournament=start_tournament,
            _read_tournament_events=_read_tournament_events,
            LIVE_EVENT_RETENTION_SECONDS=LIVE_EVENT_RETENTION_SECONDS,
            fetch_hf_license_evidence=fetch_hf_license_evidence)
    if path == '/api/auth/login':
        if not arena_auth.is_configured():
            self.send_json({'error': 'Logowanie nie zostało skonfigurowane na serwerze.'}, 503)
            return
        if not arena_auth.origin_allowed(self.headers.get('Origin')):
            self.send_json({'error': 'Odrzucono żądanie spoza dozwolonej domeny.'}, 403)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length < 1 or length > 4096:
                raise ValueError('Nieprawidłowy rozmiar żądania logowania')
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError('Nieprawidłowe dane logowania')
            username = payload.get('username', '')
            password = payload.get('password', '')
            if not isinstance(username, str) or not isinstance(password, str):
                raise ValueError('Nieprawidłowe dane logowania')
            if len(username) > 128 or len(password) > 1024:
                raise ValueError('Dane logowania przekraczają dozwoloną długość')
            remote_key = arena_auth.client_key(
                self.headers.get('X-Forwarded-For'), self.client_address[0])
            ok, reason = arena_auth.check_login(username, password, remote_key)
            if not ok:
                if reason == 'rate_limited':
                    self.send_json({'error': 'Zbyt wiele prób logowania. Spróbuj ponownie za 10 minut.'}, 429)
                else:
                    self.send_json({'error': 'Nieprawidłowy login lub hasło.'}, 401)
                return
            token = arena_auth.create_session_token(username)
            self.send_json({'ok': True}, 200, [('Set-Cookie', arena_auth.session_cookie(token))])
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({'error': str(exc)}, 400)
        return
    if path == '/api/auth/logout':
        if not arena_auth.origin_allowed(self.headers.get('Origin')):
            self.send_json({'error': 'Odrzucono żądanie spoza dozwolonej domeny.'}, 403)
            return
        self.send_json({'ok': True}, 200, [('Set-Cookie', arena_auth.expired_cookie())])
        return
    user = self.authenticated_user()
    if not user:
        self.send_json({'error': 'Wymagane logowanie', 'login_url': '/login'}, 401)
        return
    if not arena_auth.origin_allowed(self.headers.get('Origin')):
        self.send_json({'error': 'Odrzucono żądanie spoza dozwolonej domeny.'}, 403)
        return
    dispatch_panel_write(
        self, path, user, DB=DB, lock=lock, state=state, do_step=do_step,
        run_local_game=run_local_game, stop_local_game=stop_local_game,
        reset_local_game=reset_local_game, get_tournament_thread=get_tournament_thread,
        get_tournament_stop_event=get_tournament_stop_event,
        start_tournament=start_tournament,
        _read_tournament_events=_read_tournament_events,
        LIVE_EVENT_RETENTION_SECONDS=LIVE_EVENT_RETENTION_SECONDS,
        fetch_hf_license_evidence=fetch_hf_license_evidence,
    )


# --- RBAC V2 (reached only when the composition root injects an authority) ---

_DENY_401 = {'error': 'Wymagane logowanie', 'login_url': '/login'}
_DENY_403 = {'error': 'Brak uprawnień'}
_DENY_400 = {'error': 'Nieprawidłowe żądanie'}


def _single_header(handler, name):
    """(ok, value): value is None when absent, ok is False for repeated headers."""
    values = handler.headers.get_all(name) or []
    if len(values) > 1:
        return False, None
    return True, (values[0] if values else None)


def _v2_framing(handler):
    ok_cookie, cookie = _single_header(handler, 'Cookie')
    ok_origin, origin = _single_header(handler, 'Origin')
    ok_csrf, csrf = _single_header(handler, 'X-CSRF-Token')
    if not (ok_cookie and ok_origin and ok_csrf):
        return None
    return cookie, origin, csrf


def _send_v2(handler, payload, status, extra=()):
    handler.send_json(payload, status, list(extra))


def _dispatch_get_v2(self, path, raw_path, authority, *, DB, lock, state, get_live,
                     search_hf_models, _read_tournament_events, _event_journal,
                     tournament_preflight):
    self.arena_principal = None
    framing = _v2_framing(self)
    if framing is None:
        _send_v2(self, _DENY_400, 400)
        return
    cookie = framing[0]
    principal = authority.principal(cookie)
    if path == '/api/auth/status':
        _send_v2(self, {'authenticated': bool(principal),
                        'username': principal.username if principal else None,
                        'role': principal.role.value if principal else None}, 200)
        return
    if path == '/login':
        if principal:
            self.send_response(303); self.send_header('Location', '/'); self.end_headers()
        else:
            self.send_html_file('login.html')
        return
    if path == '/' and not principal:
        self.send_html_file('login.html')
        return
    if not principal:
        if path in _LOGIN_REDIRECT_PAGES:
            _redirect_to_login(self)
            return
        _send_v2(self, _DENY_401, 401)
        return
    if not arena_route_policy.decide('GET', path, principal.role):
        _send_v2(self, _DENY_403, 403)
        return
    if path == worker_credential_admin.OPERATION_PATH:
        worker_credential_admin.handle_operation(self, DB, raw_path)
        return
    # Pages carry the role, so the panel shows only what this account may use.
    self.arena_principal = principal
    if path == '/users':
        self.send_html_file('users.html')
        return
    if path == web_account_admin.LIST_PATH:
        web_account_admin.handle_list(self, authority)
        return
    dispatch_panel_read(
        RoleView(self, principal.role, path), path, raw_path, principal.username, role=principal.role, DB=DB, lock=lock, state=state,
        get_live=get_live, search_hf_models=search_hf_models,
        _read_tournament_events=_read_tournament_events,
        _event_journal=_event_journal, tournament_preflight=tournament_preflight,
    )


def _read_login_body(self):
    if self.headers.get('Transfer-Encoding') is not None:
        raise ValueError('Nieprawidłowe żądanie logowania')
    ctype = self.headers.get('Content-Type', '')
    if ctype.split(';', 1)[0].strip().lower() != 'application/json':
        raise ValueError('Nieprawidłowe żądanie logowania')
    lengths = self.headers.get_all('Content-Length') or []
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
        raise ValueError('Nieprawidłowy rozmiar żądania logowania')
    length = int(lengths[0])
    if length < 1 or length > 4096:
        raise ValueError('Nieprawidłowy rozmiar żądania logowania')
    payload = json.loads(self.rfile.read(length))
    if not isinstance(payload, dict):
        raise ValueError('Nieprawidłowe dane logowania')
    username, password = payload.get('username', ''), payload.get('password', '')
    if not isinstance(username, str) or not isinstance(password, str) \
            or len(username) > 128 or len(password) > 1024:
        raise ValueError('Nieprawidłowe dane logowania')
    return username, password


def _dispatch_post_v2(self, path, authority, *, DB, lock, state, do_step, run_local_game,
                      stop_local_game, reset_local_game, get_tournament_thread,
                      get_tournament_stop_event, start_tournament,
                      _read_tournament_events, LIVE_EVENT_RETENTION_SECONDS,
                      fetch_hf_license_evidence):
    framing = _v2_framing(self)
    if framing is None:
        _send_v2(self, _DENY_400, 400)
        return
    cookie, origin, csrf = framing
    if path == '/api/auth/login':
        try:
            username, password = _read_login_body(self)
        except (ValueError, json.JSONDecodeError):
            _send_v2(self, _DENY_400, 400)
            return
        peer = arena_auth.client_key(self.headers.get('X-Forwarded-For'), self.client_address[0])
        credentials = authority.login(username, password, peer, origin)
        if credentials is None:
            # One uniform denial: no hint about account, rate limit or origin.
            _send_v2(self, {'error': 'Nieprawidłowy login lub hasło.'}, 401)
            return
        _send_v2(self, {'ok': True, 'csrf': credentials.csrf}, 200,
                 [('Set-Cookie', arena_auth.v2_session_cookie(credentials.token))])
        return
    if path == '/api/auth/logout':
        # Same Origin: always drop the browser's cookie, even for a dead session.
        if not authority.logout(cookie, origin) and not authority.same_origin(origin):
            _send_v2(self, _DENY_403, 403)
            return
        _send_v2(self, {'ok': True}, 200, [('Set-Cookie', arena_auth.v2_expired_cookie())])
        return
    principal = authority.principal(cookie)
    if not principal:
        _send_v2(self, _DENY_401, 401)
        return
    minimum = arena_route_policy.required_role('POST', path)
    if minimum is None or not arena_route_policy.decide('POST', path, principal.role):
        _send_v2(self, _DENY_403, 403)
        return
    if authority.authorize_mutation(cookie, csrf, origin, minimum) is None:
        _send_v2(self, _DENY_403, 403)
        return
    if ('POST', path) in arena_route_policy.OWNER_ONLY and principal.username != arena_auth.OWNER_USERNAME:
        _send_v2(self, _DENY_403, 403)
        return
    if path in web_account_admin.CHANGES:
        peer = arena_auth.client_key(self.headers.get('X-Forwarded-For'), self.client_address[0])
        web_account_admin.handle_change(
            self, path, authority, minimum, cookie=cookie, csrf=csrf, origin=origin, peer=peer[:120])
        return
    if path == worker_credential_admin.CREATE_PATH:
        peer = arena_auth.client_key(self.headers.get('X-Forwarded-For'), self.client_address[0])
        worker_credential_admin.handle_create(
            self, path, authority, minimum, DB, cookie=cookie, csrf=csrf, origin=origin, peer=peer[:120])
        return
    if path == worker_credential_admin.ROTATE_PATH:
        peer = arena_auth.client_key(self.headers.get('X-Forwarded-For'), self.client_address[0])
        worker_credential_admin.handle_rotate(
            self, authority, minimum, DB, cookie=cookie, csrf=csrf, origin=origin, peer=peer[:120])
        return
    if path == worker_update_window_admin.OPEN_PATH:
        peer = arena_auth.client_key(self.headers.get('X-Forwarded-For'), self.client_address[0])
        worker_update_window_admin.handle_open(
            self, authority, minimum, DB, cookie=cookie, csrf=csrf, origin=origin, peer=peer[:120])
        return
    if path == worker_label_admin.SET_PATH:
        worker_label_admin.handle_set(self, DB, principal.username)
        return
    if path == worker_label_admin.HIDE_PATH:
        worker_label_admin.handle_hide(self, DB, principal.username)
        return
    if path == worker_preparation_admin.RELEASE_PATH:
        worker_preparation_admin.handle_release(self, DB, principal.username)
        return
    if path == worker_idle_recovery_admin.CONFIRM_IDLE_PATH:
        worker_idle_recovery_admin.handle_confirm_idle(self, DB, principal.username)
        return
    if path == worker_command_admin.AGENT_PATH:
        worker_command_admin.handle_agent(self, DB, principal.username)
        return
    if path == worker_command_admin.SEND_PATH:
        worker_command_admin.handle_send(self, DB, principal.username)
        return
    dispatch_panel_write(
        self, path, principal.username, DB=DB, lock=lock, state=state, do_step=do_step,
        run_local_game=run_local_game, stop_local_game=stop_local_game,
        reset_local_game=reset_local_game, get_tournament_thread=get_tournament_thread,
        get_tournament_stop_event=get_tournament_stop_event,
        start_tournament=start_tournament,
        _read_tournament_events=_read_tournament_events,
        LIVE_EVENT_RETENTION_SECONDS=LIVE_EVENT_RETENTION_SECONDS,
        fetch_hf_license_evidence=fetch_hf_license_evidence,
    )
