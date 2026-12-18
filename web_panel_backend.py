"""Session/Origin boundary for browser-facing Arena HTTP routes.

Machine POST and public release-feed GET are handled by the composition root
before entry. The existing session and Origin semantics are intentionally kept.
"""
import json

import arena_auth
from web_panel_read_api import dispatch_panel_read
from web_panel_write_api import dispatch_panel_write


def dispatch_panel_get(self, path, raw_path, *, DB, lock, state, get_live,
                       search_hf_models, _read_tournament_events, _event_journal,
                       tournament_preflight):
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
                        fetch_hf_license_evidence):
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
