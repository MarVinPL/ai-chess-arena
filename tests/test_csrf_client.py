"""Client half of RBAC V2 CSRF: header only on same-origin mutations, only when a token exists."""
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = r"""
const fs=require('fs'),vm=require('vm');
const store={};const calls=[];
const window={location:{href:'https://arena.example/',origin:'https://arena.example'},
  sessionStorage:{getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v},removeItem:k=>{delete store[k]}},
  fetch:(i,o)=>{calls.push({i:String(i),h:o&&o.headers?Object.fromEntries(new Headers(o.headers)):{},m:(o&&o.method)||'GET'});return Promise.resolve({})}};
window.window=window;
vm.runInNewContext(fs.readFileSync('web/js/csrf-client.js','utf8'),{window,Headers,URL,Object,String});
(async()=>{
 await window.fetch('/api/state');
 await window.fetch('/api/x',{method:'POST'});
 window.arenaCsrf.set('tok123');
 await window.fetch('/api/state');
 await window.fetch('/api/x',{method:'POST',headers:{'Content-Type':'application/json'}});
 await window.fetch('https://evil.example/api',{method:'POST'});
 await window.fetch('/api/auth/logout',{method:'POST'});
 await window.fetch('/api/x',{method:'POST'});
 console.log(JSON.stringify(calls.map(c=>[c.m,c.i,c.h['x-csrf-token']||null,c.h['content-type']||null])));
})();
"""


@unittest.skipUnless(shutil.which("node"), "node required")
class CsrfClientTests(unittest.TestCase):
    def test_header_rules(self):
        out = subprocess.run(["node", "-e", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=30, check=True)
        calls = json.loads(out.stdout)
        self.assertEqual(calls, [
            ["GET", "/api/state", None, None],
            ["POST", "/api/x", None, None],
            ["GET", "/api/state", None, None],
            ["POST", "/api/x", "tok123", "application/json"],
            ["POST", "https://evil.example/api", None, None],
            ["POST", "/api/auth/logout", "tok123", None],
            ["POST", "/api/x", None, None],
        ])

    def test_expired_session_redirects_to_login(self):
        script = r"""
const fs=require('fs'),vm=require('vm');
const nav=[];
const window={location:{href:'https://arena.example/',origin:'https://arena.example',pathname:'/',assign:u=>nav.push(u)},
  sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
  fetch:(i)=>Promise.resolve({status:String(i).includes('/api/auth/login')?401:(String(i).includes('ok')?200:401)})};
window.window=window;
vm.runInNewContext(fs.readFileSync('web/js/csrf-client.js','utf8'),{window,Headers,URL,Object,String});
(async()=>{
 await window.fetch('/api/ok');await new Promise(r=>setTimeout(r,5));
 await window.fetch('/api/auth/login',{method:'POST'});await new Promise(r=>setTimeout(r,5));
 await window.fetch('/api/remote-workers/registry');await new Promise(r=>setTimeout(r,5));
 await window.fetch('/api/state');await new Promise(r=>setTimeout(r,5));
 console.log(JSON.stringify(nav));
})();
"""
        out = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(json.loads(out.stdout), ["/login?expired=1"])
        self.assertIn("expired", (ROOT / "login.html").read_text(encoding="utf-8"))

    def test_wired_everywhere_before_scripts(self):
        for page in ("index.html", "remote_workers.html"):
            html = (ROOT / page).read_text(encoding="utf-8")
            self.assertLess(html.index("/assets/csrf-client.js"), html.index("/assets/arena.js" if page == "index.html" else "/assets/remote-workers.js"))
        self.assertIn("arena_csrf_v2", (ROOT / "login.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
