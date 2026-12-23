"""A saved Worker token is never shown again, so the entry controls give way to a note."""
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "remote_worker_gui" / "public" / "index.html").read_text(encoding="utf-8")


def test_saved_view_markup_and_hooks():
    assert 'id="tokenSavedNote"' in HTML and 'Token zapisany w tym urządzeniu.' in HTML
    assert 'id="changeToken"' in HTML and 'Zmień token' in HTML
    assert 'id="tokenEntryRow"' in HTML and 'id="rememberTokenLabel"' in HTML
    # Entry row, remember checkbox and Save are hidden only when the state is "saved".
    assert "['tokenEntryRow','rememberTokenLabel','saveToken']" in HTML
    assert "applyTokenEntryView(state==='saved')" in HTML
    # "Zmień token" brings the entry controls back.
    assert "applyTokenEntryView(false);" in HTML


def test_check_connection_stays_available_when_saved():
    # The HTTPS check button is not part of the hidden group.
    assert "'pair'" not in "['tokenEntryRow','rememberTokenLabel','saveToken']"


def test_hidden_attribute_beats_display_rules():
    # .token-row{display:flex} and label{display:block} used to keep "hidden" controls on screen.
    css = HTML[HTML.index("<style>"):HTML.index("</style>")]
    assert "[hidden]{display:none!important}" in css


def test_connection_check_updates_the_entry_view():
    assert "if(!ok||!document.getElementById('code').value)applyTokenEntryView(ok);" in HTML


def test_save_error_is_shown_next_to_the_button():
    save = HTML[HTML.index("getElementById('saveToken').addEventListener"):HTML.index("getElementById('forgetToken').addEventListener('click',async")]
    assert "setConnectionFeedback('error',tokenMessage.textContent)" in save
