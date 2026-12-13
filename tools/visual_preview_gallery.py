"""Offline gallery consumer (#569, 6B). No network, upload or deletion API.

Receipts are independently authenticated inputs, NOT generated from the ZIP.
GitHub authentication and live inventory acquisition belong to 6C. A retention
plan is advisory only, and is never authorization to delete an artifact.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import io
import json
import os
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools import visual_preview as vp

LIMIT = 5
MAX_RECEIPTS = 64
MAX_ARCHIVE = vp.MAX_TOTAL + vp.MAX_MANIFEST + 128 * 1024
MAX_SUMS = 4096
MAX_INVENTORY = 1024 * 1024
MAX_STAGE_BYTES = 384 * 1024 * 1024
PLATFORMS = ("www", "android")
RECEIPT_FIELDS = {"schema", "artifact_id", "artifact_name", "archive_sha256",
                  "archive_size", "manifest_sha256", "artifact_created_at",
                  "artifact_expires_at", "retention_days", "capture", "source"}
IMAGE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}-(?:light|dark|system)-[1-9][0-9]{0,3}x[1-9][0-9]{0,3}\.png")


def iso(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_check(now):
    vp.require(isinstance(now, datetime) and now.utcoffset() is not None, "timezone required")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_inventory(path):
    _, _, data = vp.read_regular(path, MAX_INVENTORY, collect=True)
    # Strict duplicate-key and nonfinite checks; inventory is larger than a manifest.
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=vp._unique_pairs,
                          parse_constant=vp._reject_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise vp.PreviewError("invalid trusted inventory") from exc


def validate_receipt(row, now):
    now_check(now)
    vp.fields(row, RECEIPT_FIELDS)
    vp.require(type(row["schema"]) is int and row["schema"] == 1
               and vp.positive(row["artifact_id"])
               and vp.positive(row["archive_size"], MAX_ARCHIVE)
               and vp.valid_hex(row["archive_sha256"], vp.DIGEST)
               and vp.valid_hex(row["manifest_sha256"], vp.DIGEST), "invalid receipt")
    capture, source = row["capture"], row["source"]
    vp.validate_source_context(capture, source)
    vp.require(row["artifact_name"] == vp.artifact_name(capture), "receipt name differs")
    created = vp.strict_time(capture["created_at"])
    uploaded = vp.strict_time(row["artifact_created_at"])
    expiry = vp.strict_time(row["artifact_expires_at"])
    days = row["retention_days"]
    vp.require(type(days) is int and 1 <= days <= vp.RETENTION_DAYS
               and created <= uploaded <= now
               and created < expiry <= uploaded + timedelta(days=vp.RETENTION_DAYS),
               "invalid receipt times")
    return min(expiry, created + timedelta(days=days))


def series_key(row):
    c = row["capture"]
    return tuple(c[k] for k in ("platform", "source_sha", "run_id", "run_attempt", "job_id"))


@dataclass(frozen=True)
class VerifiedSeries:
    receipt: dict
    manifest: dict
    directory: Path
    expires: datetime


def extract_bundle(archive, receipt, target, now):
    """Bound ZIP reads; never extractall, follow links, or accept self-pinned hashes."""
    expires = validate_receipt(receipt, now)
    vp.require(now < expires, "receipt expired")
    size, sha, raw = vp.read_regular(archive, MAX_ARCHIVE, collect=True)
    vp.require(size == receipt["archive_size"] and hmac.compare_digest(sha, receipt["archive_sha256"]),
               "archive differs from trusted receipt")
    target = Path(target)
    target.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            entries = z.infolist()
            names = {e.filename for e in entries}
            vp.require(3 <= len(entries) <= vp.MAX_IMAGES + 2 and len(entries) == len(names)
                       and {"manifest.json", "SHA256SUMS"} <= names, "invalid ZIP inventory")
            total = 0
            for entry in entries:
                name = entry.filename
                vp.require(entry.orig_filename == name and not entry.is_dir()
                           and not (entry.flag_bits & 1)
                           and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                           and not (entry.external_attr & 0x10)
                           and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                           "unsafe ZIP member")
                if name == "manifest.json":
                    limit = vp.MAX_MANIFEST
                elif name == "SHA256SUMS":
                    limit = MAX_SUMS
                else:
                    vp.require(IMAGE_NAME.fullmatch(name) is not None, "unexpected ZIP path")
                    limit = vp.MAX_PNG
                    total += entry.file_size
                vp.require(vp.positive(entry.file_size, limit) and total <= vp.MAX_TOTAL,
                           "ZIP expansion exceeds limit")
            for entry in entries:
                with z.open(entry) as stream:
                    data = stream.read(entry.file_size + 1)
                    vp.require(len(data) == entry.file_size and not stream.read(1),
                               "ZIP member size differs")
                # Only prevalidated flat names, fresh private directory and exclusive creation.
                with (target / entry.filename).open("xb") as output:
                    output.write(data)
        _, _, sums = vp.read_regular(target / "SHA256SUMS", MAX_SUMS, collect=True)
        (target / "SHA256SUMS").unlink()  # only this private, newly extracted copy
        manifest, computed = vp.validate_downloaded_preview(
            target, capture=receipt["capture"], source=receipt["source"], now=now,
            expected_manifest_sha256=receipt["manifest_sha256"])
        vp.require(manifest["retention_days"] == receipt["retention_days"]
                   and sums == computed.encode("utf-8"), "retention or SHA256SUMS differs")
        if receipt["capture"]["platform"] == "www":
            from tools.www_visual_preview import expected_images
            expected = {(s, w, h, n) for s, w, h, n in expected_images()}
            actual = {(i["scenario"], i["width"], i["height"], i["path"]) for i in manifest["images"]}
            vp.require(actual == expected, "WWW series is incomplete")
        (target / "SHA256SUMS").write_bytes(sums)
        return VerifiedSeries(receipt, manifest, target, expires)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as exc:
        raise vp.PreviewError("unsafe or unreadable ZIP") from exc


def retention_plan(series, unavailable, *, complete, protected, replacement_id, now):
    """Only verified, unexpired series count. Never plan deletion on partial evidence.

    An expired series is reported, not selected for deletion. Actual remote
    inventory completeness and revalidation under a lock are 6C/6D concerns.
    """
    now_check(now)
    vp.require(type(complete) is bool and type(protected) is set
               and all(vp.positive(i) for i in protected)
               and (replacement_id is None or vp.positive(replacement_id)), "invalid plan input")
    active = [s for s in series if now < s.expires]
    ids = [s.receipt["artifact_id"] for s in series]
    keys = [series_key(s.receipt) for s in series]
    vp.require(len(ids) == len(set(ids)) and len(keys) == len(set(keys)), "duplicate series identity")
    keep, overflow = [], []
    for platform in PLATFORMS:
        members = [s for s in active if s.receipt["capture"]["platform"] == platform]
        members.sort(key=lambda s: (vp.strict_time(s.receipt["capture"]["created_at"]),
                                    s.receipt["artifact_id"]), reverse=True)
        keep.extend(members[:LIMIT])
        overflow.extend(members[LIMIT:])
    keep_ids = [s.receipt["artifact_id"] for s in keep]
    overflow_ids = [s.receipt["artifact_id"] for s in overflow]
    blocked = []
    if not complete or unavailable or len(active) != len(series):
        blocked.append("incomplete or unavailable inventory")
    replacement = next((s for s in keep if s.receipt["artifact_id"] == replacement_id), None)
    if overflow and (replacement is None or any(
            s.receipt["capture"]["platform"] != replacement.receipt["capture"]["platform"]
            or (vp.strict_time(s.receipt["capture"]["created_at"]), s.receipt["artifact_id"])
            >= (vp.strict_time(replacement.receipt["capture"]["created_at"]), replacement_id)
            for s in overflow)):
        blocked.append("no verified newer replacement for every overflow series")
    if set(overflow_ids) & protected:
        blocked.append("protected evidence would be affected")
    return keep, {"schema": 1, "mode": "dry-run", "observed_at": iso(now),
                  "max_series_per_platform": LIMIT, "max_retention_days": vp.RETENTION_DAYS,
                  "inventory_complete": complete, "keep_artifact_ids": keep_ids,
                  "overflow_artifact_ids": overflow_ids,
                  "candidate_artifact_ids": [] if blocked else overflow_ids,
                  "blocked_reasons": blocked, "deletion_authorized": False,
                  "unavailable": unavailable}


SCRIPT = """'use strict';
const byId=id=>document.getElementById(id);
const sections=[...document.querySelectorAll('section[data-series]')];
const fields=['platform','scenario','theme','version'];
function choices(id,items){
  const el=byId(id), old=el.value;
  el.replaceChildren();
  for(const s of items){
    const option=document.createElement('option');
    option.value=s.dataset.series;
    option.textContent=s.dataset.platform.toUpperCase()+' · '+s.dataset.version+' · #'+s.dataset.series;
    el.append(option);
  }
  if(items.some(s=>s.dataset.series===old))el.value=old;
  el.disabled=items.length===0;
  return items.find(s=>s.dataset.series===el.value);
}
function update(){
  const filters=Object.fromEntries(fields.map(k=>[k,byId(k).value]));
  let matches=[];
  for(const s of sections){
    const live=Date.now()<Date.parse(s.dataset.expires);
    const ok=live&&(!filters.platform||filters.platform===s.dataset.platform)&&(!filters.version||filters.version===s.dataset.version);
    let count=0;
    for(const f of s.querySelectorAll('figure')){
      const show=ok&&(!filters.scenario||filters.scenario===f.dataset.scenario)&&(!filters.theme||filters.theme===f.dataset.theme);
      f.hidden=!show; if(show)count++;
    }
    s.hidden=!(ok&&count);
    if(!s.hidden)matches.push(s);
  }
  const compare=byId('compare').checked;
  byId('compare-controls').hidden=!compare;
  let message='Dostępne serie: '+matches.length;
  if(compare&&matches.length){
    const first=choices('compare-a',matches);
    const second=choices('compare-b',matches.filter(s=>s!==first&&s.dataset.platform===first.dataset.platform));
    matches=second?[first,second]:[first];
    if(second){
      const keys=s=>new Set([...s.querySelectorAll('figure:not([hidden])')].map(f=>f.dataset.key));
      const b=keys(second);
      const common=new Set([...keys(first)].filter(k=>b.has(k)));
      for(const s of matches)for(const f of s.querySelectorAll('figure'))if(!common.has(f.dataset.key))f.hidden=true;
      message=common.size?'Porównanie zgodnych ekranów: '+common.size:'Brak wspólnych ekranów o tym samym motywie i rozmiarze.';
    }else message='Brak poprzedniej pasującej serii do porównania.';
  }else if(compare){
    choices('compare-a',[]); choices('compare-b',[]);
  }
  for(const s of sections){
    s.hidden=!matches.includes(s);
    s.style.order=String(matches.indexOf(s));
    for(const f of s.querySelectorAll('figure')){
      const img=f.querySelector('img');
      if(!s.hidden&&!f.hidden){if(img.getAttribute('src')!==img.dataset.src)img.src=img.dataset.src;}
      else img.removeAttribute('src');
    }
  }
  byId('series').classList.toggle('compare',compare);
  byId('message').textContent=matches.length===0?'Brak dostępnych podglądów dla wybranych filtrów.':message;
}
for(const k of [...fields,'compare','compare-a','compare-b'])byId(k).addEventListener('change',update);
update(); setInterval(update,60000);
"""
STYLE = """*{box-sizing:border-box}body{font:16px system-ui,sans-serif;margin:0;background:#111827;color:#e5e7eb}main{max-width:1450px;margin:auto;padding:20px}a{color:#93c5fd}header,section,.controls{background:#1f2937;border:1px solid #374151;padding:16px;border-radius:10px;margin-bottom:16px}h1,h2{margin-top:0}label{display:inline-flex;flex-direction:column;gap:4px;margin:6px}select{font:inherit;padding:8px;color:#e5e7eb;background:#111827;border:1px solid #6b7280;border-radius:4px}small,.muted{color:#b6c2d2}figure{margin:0;border:1px solid #374151;padding:8px;min-width:0}img{max-width:100%;height:auto;display:block;margin:auto}figcaption{overflow-wrap:anywhere;padding:8px 0}.images{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:12px}.compare{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.compare .images{grid-template-columns:1fr}[hidden]{display:none!important}@media(max-width:700px){.compare{grid-template-columns:1fr}}code{overflow-wrap:anywhere}"""


def render_html(series, unavailable, now, *, missing_approved=(), github_receipts=False,
                local_synthetic=False, local_historical=False):
    e = html.escape
    vp.require(not (local_synthetic and local_historical), "conflicting gallery mode")
    if local_historical:
        from tools import visual_preview_local as local
        vp.require(all(local.is_historical(s.receipt) for s in series), "nonhistorical gallery series")
    def capture_of(s):
        return local.capture(s.receipt) if local_historical else s.receipt["capture"]
    def select(name, label, values):
        return (f'<label>{e(label)}<select id="{name}"><option value="">Wszystkie</option>'
                + "".join(f'<option value="{e(v)}">{e(v)}</option>' for v in sorted(set(values)))
                + "</select></label>")
    csp_hash = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    csp = ("default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; "
           f"script-src 'sha256-{csp_hash}'; connect-src 'none'; object-src 'none'; "
           "base-uri 'none'; form-action 'none'")
    chunks = ['<!doctype html><html lang="pl"><head><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width,initial-scale=1">',
              f'<meta http-equiv="Content-Security-Policy" content="{e(csp)}">',
              '<title>AI Chess Arena — Visual Preview</title><style>'+STYLE+'</style></head><body><main>',
              '<header><h1>AI Chess Arena — Visual Preview</h1>',
              ('<p>TEST SYNTETYCZNY — nie są to rzeczywiste podglądy aplikacji.</p>'
               if local_synthetic else
               '<p>Rzeczywisty interfejs · dane syntetyczne offline. Nie jest to dowód fizycznego E2E.</p>'),
              f'<p class="muted">Snapshot: {e(iso(now))} · maks. 5 serii/platformę, maks. 7 dni.</p>',
              '<p>Android: '+(
                  'ODROCZONE — wyłącznie fixture testowy, brak kwalifikacji #568' if local_synthetic else
                  ("dostępne zweryfikowane serie" if any(capture_of(s)["platform"]=="android" for s in series)
                   else 'ODROCZONE — brak bezpłatnego emulatora ARM64 z akceleracją (#568)'))+'</p>',
              '<p class="muted">Windows, Linux, macOS, iOS: TODO — brak obsługi.</p></header>',
              '<div class="controls">',
              select("platform","Platforma",PLATFORMS),
              select("scenario","Ekran",(i["scenario"] for s in series for i in s.manifest["images"])),
              select("theme","Motyw",(i["theme"] for s in series for i in s.manifest["images"])),
              select("version","Wersja",(capture_of(s)["version"] for s in series)),
              '<label><span>Porównanie</span><input type="checkbox" id="compare"></label>',
              '<div id="compare-controls" hidden><label>Seria A<select id="compare-a"></select></label>'
              '<label>Seria B<select id="compare-b"></select></label></div>',
              '<p id="message" role="status">Brak dostępnych danych lub wyłączony JavaScript.</p>',
              '<noscript>Włącz JavaScript, aby sprawdzić aktualność i wyświetlić PNG.</noscript></div>']
    if github_receipts:
        chunks.append('<p><a href="github-receipts.json">Zweryfikowane receipt GitHub</a> · '
                      '<a href="retention-plan.json">Plan retencji (dry-run)</a></p>')
    if missing_approved:
        chunks.append("<section><h2>Brak zatwierdzonych artefaktów w GitHub</h2><ul>")
        for name in missing_approved:
            chunks.append(f"<li>{e(name)}: UNAVAILABLE</li>")
        chunks.append("</ul></section>")
    if unavailable:
        chunks.append("<section><h2>Niedostępne serie</h2><ul>")
        for row in unavailable:
            key = "capture_id" if local_synthetic else "artifact_id"
            label = "Seria" if local_synthetic else "Artefakt"
            chunks.append(f'<li>{label} {e(str(row[key]))}: {e(row["reason"])}</li>')
        chunks.append("</ul></section>")
    chunks.append('<div id="series">')
    for s in series:
        r, m = s.receipt, s.manifest
        c = capture_of(s)
        if local_historical:
            local.validate_receipt(r, now)
            aid = e(local.capture_id(r))
            artifact = r["original"]["artifact_id"]
            base = f'series/{e(c["platform"])}/{aid}'
            url = f'https://github.com/{vp.REPOSITORY}/actions/runs/{c["run_id"]}/artifacts/{artifact}'
            origin = f'Historyczny import WWW · <a href="{e(url)}">GitHub: run {c["run_id"]}, artefakt {artifact}</a>'
        elif local_synthetic:
            from tools.visual_preview_local import validate_receipt
            validate_receipt(r, now)
            aid = e(c["capture_id"])
            base = f'series/{e(c["platform"])}/{aid}'
            origin = f'VPS: seria syntetyczna {aid}'
        else:
            aid = r["artifact_id"]
            base = f'series/{aid}'
            url = f'https://github.com/{vp.REPOSITORY}/actions/runs/{c["run_id"]}/artifacts/{aid}'
            origin = f'<a href="{e(url)}">GitHub: run {c["run_id"]}, artefakt {aid}</a>'
        chunks.append(f'<section hidden data-series="{aid}" data-platform="{e(c["platform"])}" '
                      f'data-version="{e(c["version"])}" data-expires="{iso(s.expires)}">'
                      f'<h2>{e(c["platform"].upper())} · {e(c["version"])}</h2>'
                      f'<p><code>{e(c["source_sha"])}</code><br>Capture: {e(c["created_at"])} · ważne do {iso(s.expires)}</p>'
                      f'<p>{origin} · '
                      f'<a href="{base}/manifest.json">Manifest</a> · '
                      f'<a href="{base}/SHA256SUMS">SHA256SUMS</a></p><div class="images">')
        for i in sorted(m["images"], key=lambda i:(i["scenario"],i["theme"],i["width"],i["height"])):
            label = f'{i["scenario"]} · {i["theme"]} · {i["width"]} × {i["height"]}'
            chunks.append(f'<figure data-scenario="{e(i["scenario"])}" data-theme="{e(i["theme"])}" data-key="{e(i["path"])}">'
                          f'<img data-src="{base}/{e(i["path"])}" width="{i["width"]}" height="{i["height"]}" '
                          f'alt="{e(label)}" loading="lazy"><figcaption>{e(label)}</figcaption></figure>')
        chunks.append("</div></section>")
    chunks.append("</div><script>"+SCRIPT+"</script></main></body></html>")
    return "\n".join(chunks)


def generate(inventory, archives, output, now, *, external_unavailable=(), missing_approved=(), github_receipts=False):
    """Materialize only selected verified series, in a new private output."""
    now_check(now)
    vp.fields(inventory, {"schema", "complete", "receipts", "protected_artifact_ids", "replacement_artifact_id"})
    rows = inventory["receipts"]
    protected = inventory["protected_artifact_ids"]
    vp.require(type(inventory["schema"]) is int and inventory["schema"] == 1
               and type(inventory["complete"]) is bool and type(rows) is list and len(rows) <= MAX_RECEIPTS
               and type(protected) is list and all(vp.positive(x) for x in protected)
               and len(protected) == len(set(protected)), "invalid inventory")
    identities, ids = set(), set()
    for r in rows:
        validate_receipt(r, now)
        key, aid = series_key(r), r["artifact_id"]
        vp.require(key not in identities and aid not in ids, "duplicate inventory identity")
        identities.add(key)
        ids.add(aid)
    archives, output = Path(archives), Path(output)
    vp.require(archives.is_dir() and not archives.is_symlink() and output.parent.is_dir()
               and not output.exists() and not output.is_symlink(), "unsafe input/output directory")
    with tempfile.TemporaryDirectory(prefix="gallery-", dir=output.parent) as tmp:
        tmp = Path(tmp)
        stage = tmp / "validated"
        stage.mkdir(mode=0o700)
        series, unavailable = [], list(external_unavailable)
        for item in unavailable:
            vp.fields(item, {"artifact_id", "reason"})
            vp.require(vp.positive(item["artifact_id"]) and item["reason"] in ("EXPIRED", "UNAPPROVED"), "invalid external unavailable record")
        staged_bytes = 0
        for r in rows:
            aid = r["artifact_id"]
            if now >= validate_receipt(r, now):
                unavailable.append({"artifact_id": aid, "reason": "EXPIRED"})
                continue
            archive = archives / f"{aid}.zip"
            if not archive.exists() and not archive.is_symlink():
                unavailable.append({"artifact_id": aid, "reason": "UNAVAILABLE"})
                continue
            # Any contradictory/malformed available archive aborts publication, not just rotation.
            item = extract_bundle(archive, r, stage / str(aid), now)
            staged_bytes += sum(i["size"] for i in item.manifest["images"]) + vp.MAX_MANIFEST + MAX_SUMS
            vp.require(staged_bytes <= MAX_STAGE_BYTES, "gallery staging budget exceeded")
            series.append(item)
        keep, plan = retention_plan(series, unavailable, complete=inventory["complete"],
                                    protected=set(protected), replacement_id=inventory["replacement_artifact_id"], now=now)
        bundle = tmp / "output"
        bundle.mkdir(mode=0o700)
        (bundle / "series").mkdir()
        for s in keep:
            s.directory.rename(bundle / "series" / str(s.receipt["artifact_id"]))
        (bundle / "index.html").write_text(render_html(keep, unavailable, now, missing_approved=missing_approved, github_receipts=github_receipts), encoding="utf-8")
        (bundle / "retention-plan.json").write_text(json.dumps(plan, indent=2, sort_keys=True)+"\n", encoding="utf-8")
        vp.require(not output.exists() and not output.is_symlink(), "output already exists")
        bundle.rename(output)
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True, help="independently verified local receipt inventory")
    parser.add_argument("--archives", type=Path, required=True, help="directory with ARTIFACT_ID.zip files")
    parser.add_argument("--output", type=Path, required=True, help="new directory, never overwrite")
    args = parser.parse_args()
    plan = generate(read_inventory(args.inventory), args.archives, args.output, datetime.now(timezone.utc))
    print(json.dumps(plan, sort_keys=True))


if __name__ == "__main__":
    main()
