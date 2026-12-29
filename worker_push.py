"""Wake-up notification for a queued panel command, sent through Firebase.

The notification carries no command, worker id or address: it only asks the
person (or, for the command ``open``, the app itself) to open the app, which then collects the command from the Arena itself.
Off unless both files are configured outside the repository:

* ``ARENA_FCM_CLIENT_CONFIG_FILE``   google-services.json (client identifiers)
* ``ARENA_FCM_SERVICE_ACCOUNT_FILE`` service-account key (secret, never logged)
"""
import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CLIENT_ENV = 'ARENA_FCM_CLIENT_CONFIG_FILE'
ACCOUNT_ENV = 'ARENA_FCM_SERVICE_ACCOUNT_FILE'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
TIMEOUT = 10
MAX_FILE = 65536
_PROJECT = re.compile(r'[a-z][a-z0-9-]{4,62}\Z')
_lock = threading.Lock()
_access = {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _open(request):
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT) as response:
        return json.loads(response.read(MAX_FILE))


def _load(env):
    path = os.environ.get(env)
    if not path:
        return None
    with open(path, 'rb') as source:
        data = json.loads(source.read(MAX_FILE))
    return data if isinstance(data, dict) else None


def _account():
    account = _load(ACCOUNT_ENV)
    if account is None:
        return None
    if (not all(isinstance(account.get(key), str) and account[key] for key in ('client_email', 'private_key'))
            or not _PROJECT.fullmatch(str(account.get('project_id')))):
        raise ValueError('Invalid service account')
    return account


def client_config(package):
    """Firebase client identifiers for one app package, or None when push is off."""
    try:
        config, account = _load(CLIENT_ENV), _account()
        if config is None or account is None or config['project_info']['project_id'] != account['project_id']:
            return None
        for client in config['client']:
            info = client['client_info']
            if info['android_client_info']['package_name'] == package:
                return {'project_id': config['project_info']['project_id'],
                        'sender_id': config['project_info']['project_number'],
                        'app_id': info['mobilesdk_app_id'],
                        'api_key': client['api_key'][0]['current_key']}
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    return None


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _access_token(account, now):
    with _lock:
        cached = _access.get(account['client_email'])
        if cached and cached[1] > now + 60:
            return cached[0]
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        claims = {'iss': account['client_email'], 'scope': SCOPE, 'aud': TOKEN_URL,
                  'iat': int(now), 'exp': int(now) + 3600}
        body = '.'.join(_b64(json.dumps(part).encode()) for part in ({'alg': 'RS256', 'typ': 'JWT'}, claims))
        key = serialization.load_pem_private_key(account['private_key'].encode(), password=None)
        signed = body + '.' + _b64(key.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256()))
        reply = _open(urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode({
            'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': signed}).encode()))
        _access[account['client_email']] = (reply['access_token'], now + int(reply['expires_in']))
        return reply['access_token']


def _token_is_dead(error):
    """Only answers that say this phone token will never work again."""
    try:
        details = json.loads(error.read(MAX_FILE))['error'].get('details', [])
        return any(item.get('errorCode') in ('UNREGISTERED', 'SENDER_ID_MISMATCH') for item in details)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return False


def send(push_token, ttl_seconds, open_app=False):
    """Returns 'sent', 'failed' or 'gone' (the phone token is no longer valid)."""
    try:
        account = _account()
        if account is None:
            return 'failed'
        message = {'message': {'token': push_token, 'data': {'kind': 'panel_command', **({'open': '1'} if open_app else {})},
                               'android': {'priority': 'HIGH', 'ttl': f'{max(1, int(ttl_seconds))}s',
                                           'collapse_key': 'panel_command'}}}
        _open(urllib.request.Request(
            f"https://fcm.googleapis.com/v1/projects/{account['project_id']}/messages:send",
            data=json.dumps(message).encode(),
            headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer ' + _access_token(account, time.time())}))
        return 'sent'
    except urllib.error.HTTPError as error:
        return 'gone' if _token_is_dead(error) else 'failed'
    except Exception:  # never let a push problem, or its text, reach the panel
        return 'failed'


def notify(commands, command_id):
    """Push for one still waiting command and record the outcome for the panel."""
    target = commands.push_target(command_id)
    if target is not None:
        push_token, ttl_seconds = target
        commands.push_result(command_id, push_token, send(push_token, ttl_seconds, commands.push_opens(command_id)))


def notify_in_background(commands, command_id):
    if os.environ.get(ACCOUNT_ENV):
        threading.Thread(target=notify, args=(commands, command_id), daemon=True).start()
