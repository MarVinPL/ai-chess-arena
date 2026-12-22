"""Wake-up notification for a panel command: no data in the push, off by default."""
import io
import json
import urllib.error

import pytest

import remote_worker_commands as rwc
import worker_push
from remote_worker_tokens import WorkerTokenStore

W, OTHER = "phone-worker-01", "phone-worker-02"
PHONE = "phone-token:" + "A" * 40
PACKAGE = "pl.example.worker"


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "w.sqlite3"
    tokens = WorkerTokenStore(db)
    commands = rwc.WorkerCommands(db)
    keys = {W: tokens.issue(W), OTHER: tokens.issue(OTHER)}
    for worker, token in keys.items():
        commands.poll(worker, True, machine_token=token)
    return commands, keys, db


@pytest.fixture
def google(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    account, client = tmp_path / "account.json", tmp_path / "client.json"
    account.write_text(json.dumps({"project_id": "arena-test", "client_email": "push@example.invalid",
                                   "private_key": pem, "token_uri": "https://evil.invalid/"}))
    client.write_text(json.dumps({
        "project_info": {"project_id": "arena-test", "project_number": "42"},
        "client": [{"client_info": {"mobilesdk_app_id": "1:42:android:ab",
                                    "android_client_info": {"package_name": PACKAGE}},
                    "api_key": [{"current_key": "public-id"}]}]}))
    monkeypatch.setenv(worker_push.ACCOUNT_ENV, str(account))
    monkeypatch.setenv(worker_push.CLIENT_ENV, str(client))
    worker_push._access.clear()
    requests = []

    def answer(request):
        requests.append(request)
        if request.full_url == worker_push.TOKEN_URL:
            return {"access_token": "short-lived", "expires_in": 3600}
        return {"name": "ok"}

    monkeypatch.setattr(worker_push, "_open", answer)
    return requests


def refuse(monkeypatch, status, body):
    def answer(request):
        if request.full_url == worker_push.TOKEN_URL:
            return {"access_token": "short-lived", "expires_in": 3600}
        raise urllib.error.HTTPError(request.full_url, status, "no", {}, io.BytesIO(body))
    monkeypatch.setattr(worker_push, "_open", answer)


def shown(db):
    return next(w for w in rwc.read_commands(db)["workers"] if w["worker_id"] == W)


def test_push_says_nothing_about_the_command(env, google):
    commands, keys, db = env
    commands.register_push(W, PHONE, machine_token=keys[W])
    for _ in range(2):
        sent = commands.send(W, "start", actor="arena")
        worker_push.notify(commands, sent["command_id"])
        commands.poll(W, True, machine_token=keys[W])
        commands.report(W, sent["command_id"], "done", None, machine_token=keys[W])
    assert [r.full_url for r in google] == [worker_push.TOKEN_URL] + [
        "https://fcm.googleapis.com/v1/projects/arena-test/messages:send"] * 2  # one login for both
    message = json.loads(google[1].data)["message"]
    assert 0 < int(message["android"].pop("ttl")[:-1]) <= rwc.TTL_SECONDS
    assert message == {"token": PHONE, "data": {"kind": "panel_command"},
                       "android": {"priority": "HIGH", "collapse_key": "panel_command"}}
    view = shown(db)
    assert view["push"] is True and view["commands"][0]["push"] == "sent"
    assert PHONE not in json.dumps(view)


def test_no_push_for_stop_collected_or_unregistered(env, google):
    commands, keys, _ = env
    worker_push.notify(commands, commands.send(W, "start", actor="arena")["command_id"])
    commands.register_push(W, PHONE, machine_token=keys[W])
    worker_push.notify(commands, commands.send(W, "stop", actor="arena")["command_id"])
    commands.poll(W, True, machine_token=keys[W])
    assert google == []


def test_consent_off_forgets_the_phone_token(env):
    commands, keys, db = env
    commands.register_push(W, PHONE, machine_token=keys[W])
    commands.poll(W, False, machine_token=keys[W])
    assert shown(db)["push"] is False
    with pytest.raises(ValueError):
        commands.register_push(W, PHONE, machine_token=keys[W])
    commands.poll(W, True, machine_token=keys[W])
    assert shown(db)["push"] is False


def test_one_installation_belongs_to_one_worker(env):
    commands, keys, db = env
    commands.register_push(W, PHONE, machine_token=keys[W])
    commands.register_push(OTHER, PHONE, machine_token=keys[OTHER])
    assert shown(db)["push"] is False


@pytest.mark.parametrize("token", [None, "", "short", "A" * 1025, "A" * 30 + "\n", 7])
def test_bad_phone_token_is_refused(env, token):
    with pytest.raises(ValueError):
        env[0].register_push(W, token, machine_token=env[1][W])


@pytest.mark.parametrize("status,body,kept", [
    (404, b'{"error":{"details":[{"errorCode":"UNREGISTERED"}]}}', False),
    (404, b'{"error":{"message":"project"}}', True),
    (503, b"<html>", True),
])
def test_google_refusal_is_visible_and_only_a_dead_token_is_dropped(env, google, monkeypatch, status, body, kept):
    commands, keys, db = env
    commands.register_push(W, PHONE, machine_token=keys[W])
    refuse(monkeypatch, status, body)
    worker_push.notify(commands, commands.send(W, "start", actor="arena")["command_id"])
    view = shown(db)
    assert view["commands"][0]["push"] == "failed" and view["commands"][0]["state"] == "queued"
    assert view["push"] is kept


def test_client_config_needs_both_files_and_a_known_package(google, monkeypatch):
    assert worker_push.client_config(PACKAGE) == {
        "project_id": "arena-test", "sender_id": "42", "app_id": "1:42:android:ab", "api_key": "public-id"}
    assert worker_push.client_config("pl.example.other") is None
    monkeypatch.delenv(worker_push.ACCOUNT_ENV)
    assert worker_push.client_config(PACKAGE) is None
    assert worker_push.send(PHONE, 60) == "failed"
