"""Panel file responses and exact URL allowlist; authorization precedes dispatch."""
from arena_auth import WebPrincipal

# AG-06 (#710): the graph page renders data read from GitHub, so it gets a strict policy.
# Same-origin assets only, no inline script, no framing; the page has no inline style.
# #749: font-src 'self' for the self-hosted OFL fonts of the theme tokens.
GRAPH_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
             "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HTML_CSP = {'graph.html': GRAPH_CSP}


# Browser tab icons: fixed files, no session needed (the login page shows them too).
# Exact URL allowlist, no user input reaches the filesystem path.
PUBLIC_ICONS = {
    '/favicon.svg': ('web/icons/favicon.svg', 'image/svg+xml'),
    '/favicon.ico': ('web/icons/favicon.ico', 'image/x-icon'),
    '/apple-touch-icon.png': ('web/icons/apple-touch-icon.png', 'image/png'),
}


def send_public_icon(self, ROOT, url_path):
    """Serve a tab icon before the session gate; False when the path is not an icon."""
    entry = PUBLIC_ICONS.get(url_path)
    if entry is None:
        return False
    filename, content_type = entry
    body = (ROOT / filename).read_bytes()
    self.send_response(200)
    self.send_header('Content-Type', content_type)
    self.send_header('Content-Length', str(len(body)))
    self.send_header('Cache-Control', 'public, max-age=86400')
    self.send_header('X-Content-Type-Options', 'nosniff')
    if content_type == 'image/svg+xml':
        self.send_header('Content-Security-Policy', "default-src 'none'")
    self.end_headers()
    self.wfile.write(body)
    return True


def _with_identity(body, principal):
    """Tell the page who is signed in. Display only: the server checks every request."""
    if type(principal) is not WebPrincipal:
        return body
    # The login alphabet is [a-z0-9._-], so neither value needs HTML escaping.
    mark = f' data-arena-role="{principal.role.value}" data-arena-user="{principal.username}"'
    return body.replace(b'<html lang="pl"', b'<html lang="pl"' + mark.encode('ascii'), 1)


def send_html_file(self, ROOT, filename, code=200):
    body = _with_identity((ROOT / filename).read_bytes(), getattr(self, 'arena_principal', None))
    self.send_response(code)
    self.send_header('Content-Type', 'text/html; charset=utf-8')
    self.send_header('Content-Length', str(len(body)))
    self.send_header('Cache-Control', 'no-store')
    self.send_header('X-Content-Type-Options', 'nosniff')
    if filename in HTML_CSP:
        self.send_header('Content-Security-Policy', HTML_CSP[filename])
    self.end_headers()
    self.wfile.write(body)

def send_panel_asset(self, ROOT, url_path):
    # Exact URL allowlist: never interpolate user input into a filesystem path.
    assets = {
        '/assets/theme-tokens.css': ('web/css/theme-tokens.css', 'text/css; charset=utf-8'),
        '/assets/theme.js': ('web/js/theme.js', 'text/javascript; charset=utf-8'),
        '/assets/arena.css': ('web/css/arena.css', 'text/css; charset=utf-8'),
        '/assets/arena.js': ('web/js/arena.js', 'text/javascript; charset=utf-8'),
        '/assets/panel-icons.js': ('web/js/panel-icons.js', 'text/javascript; charset=utf-8'),
        '/assets/csrf-client.js': ('web/js/csrf-client.js', 'text/javascript; charset=utf-8'),
        '/assets/navigation.js': ('web/js/navigation.js', 'text/javascript; charset=utf-8'),
        '/assets/navigation.css': ('web/css/navigation.css', 'text/css; charset=utf-8'),
        '/assets/board-redesign.css': ('web/css/board-redesign.css', 'text/css; charset=utf-8'),
        '/assets/kiosk-mode.css': ('web/css/kiosk-mode.css', 'text/css; charset=utf-8'),
        '/assets/kiosk-mode.js': ('web/js/kiosk-mode.js', 'text/javascript; charset=utf-8'),
        '/assets/multi-board.css': ('web/css/multi-board.css', 'text/css; charset=utf-8'),
        '/assets/multi-board.js': ('web/js/multi-board.js', 'text/javascript; charset=utf-8'),
        '/assets/panel-alerts.css': ('web/css/panel-alerts.css', 'text/css; charset=utf-8'),
        '/assets/panel-alerts.js': ('web/js/panel-alerts.js', 'text/javascript; charset=utf-8'),
        '/assets/panel-notify.js': ('web/js/panel-notify.js', 'text/javascript; charset=utf-8'),
        '/assets/panel-notify-sw.js': ('web/js/panel-notify-sw.js', 'text/javascript; charset=utf-8'),
        '/assets/move-telemetry.css': ('web/css/move-telemetry.css', 'text/css; charset=utf-8'),
        '/assets/move-telemetry.js': ('web/js/move-telemetry.js', 'text/javascript; charset=utf-8'),
        '/assets/leaderboard-tools.css': ('web/css/leaderboard-tools.css', 'text/css; charset=utf-8'),
        '/assets/leaderboard-tools.js': ('web/js/leaderboard-tools.js', 'text/javascript; charset=utf-8'),
        '/assets/remote-workers.css': ('web/css/remote-workers.css', 'text/css; charset=utf-8'),
        '/assets/remote-workers.js': ('web/js/remote-workers.js', 'text/javascript; charset=utf-8'),
        '/assets/worker-credential-admin.js': ('web/js/worker-credential-admin.js', 'text/javascript; charset=utf-8'),
        '/assets/web-accounts.js': ('web/js/web-accounts.js', 'text/javascript; charset=utf-8'),
        '/assets/worker-commands.js': ('web/js/worker-commands.js', 'text/javascript; charset=utf-8'),
        '/assets/eval-bar.css': ('web/css/eval-bar.css', 'text/css; charset=utf-8'),
        '/assets/eval-bar.js': ('web/js/eval-bar.js', 'text/javascript; charset=utf-8'),
        '/assets/elo-history.css': ('web/css/elo-history.css', 'text/css; charset=utf-8'),
        '/assets/elo-history.js': ('web/js/elo-history.js', 'text/javascript; charset=utf-8'),
        '/assets/arena-graph.css': ('web/css/arena-graph.css', 'text/css; charset=utf-8'),
        '/assets/arena-graph.js': ('web/js/arena-graph.js', 'text/javascript; charset=utf-8'),
        '/assets/tournament-bundle.js': ('web/js/tournament-bundle.js', 'text/javascript; charset=utf-8'),
        '/assets/eco-openings.css': ('web/css/eco-openings.css', 'text/css; charset=utf-8'),
        '/assets/replay-player.css': ('web/css/replay-player.css', 'text/css; charset=utf-8'),
        '/assets/board-shortcuts.css': ('web/css/board-shortcuts.css', 'text/css; charset=utf-8'),
        '/assets/eco-openings.js': ('web/js/eco-openings.js', 'text/javascript; charset=utf-8'),
        '/assets/replay-player.js': ('web/js/replay-player.js', 'text/javascript; charset=utf-8'),
        '/assets/board-shortcuts.js': ('web/js/board-shortcuts.js', 'text/javascript; charset=utf-8'),
        '/assets/model-analytics.css': ('web/css/model-analytics.css', 'text/css; charset=utf-8'),
        '/assets/model-analytics.js': ('web/js/model-analytics.js', 'text/javascript; charset=utf-8'),
        '/assets/fen-sandbox.css': ('web/css/fen-sandbox.css', 'text/css; charset=utf-8'),
        '/assets/fen-sandbox.js': ('web/js/fen-sandbox.js', 'text/javascript; charset=utf-8'),
        '/assets/sound-fx.css': ('web/css/sound-fx.css', 'text/css; charset=utf-8'),
        '/assets/sound-fx.js': ('web/js/sound-fx.js', 'text/javascript; charset=utf-8'),
    }
    for style in ('cburnett', 'merida', 'shapes', 'chessnut'):
        for color in 'wb':
            for piece in 'KQRBNP':
                name = color + piece + '.svg'
                assets[f'/assets/pieces/{style}/{name}'] = (f'web/pieces/{style}/{name}', 'image/svg+xml')
    for family in ('inter', 'space-grotesk', 'jetbrains-mono'):
        for subset in ('latin', 'latin-ext'):
            name = f'{family}-{subset}-wght-normal.woff2'
            assets[f'/assets/fonts/{name}'] = (f'web/vendor/fonts/{name}', 'font/woff2')
    entry = assets.get(url_path)
    if entry is None:
        self.send_error(404)
        return
    filename, content_type = entry
    body = (ROOT / filename).read_bytes()
    self.send_response(200)
    self.send_header('Content-Type', content_type)
    self.send_header('Content-Length', str(len(body)))
    self.send_header('Cache-Control', 'no-store')
    self.send_header('X-Content-Type-Options', 'nosniff')
    self.end_headers()
    self.wfile.write(body)
