import hashlib,json,os,re,shutil,sqlite3,time,math
from model_exclusions import is_excluded_model_identity
from contextlib import nullcontext, closing
from pathlib import Path
import model_allowlist
import tournament_checkpoint
from runtime_process_config import resolve_managed_models_directory
ROOT=Path(__file__).resolve().parent
DB=ROOT/'arena.sqlite3'
MODEL_DIR=resolve_managed_models_directory(root=ROOT)
INITIAL_ELO=1200.0
def connect():
 c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); return c
def init():
 with closing(connect()) as c, c:
  c.executescript("""
  CREATE TABLE IF NOT EXISTS league_models(id INTEGER PRIMARY KEY,name TEXT NOT NULL UNIQUE,format TEXT NOT NULL DEFAULT 'PURE_AI',active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,notes TEXT NOT NULL DEFAULT '');
  CREATE TABLE IF NOT EXISTS model_admission_decisions(model_id INTEGER PRIMARY KEY,status TEXT NOT NULL CHECK(status IN ('admitted','revoked')),actor TEXT NOT NULL,decided_at TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',repo_id TEXT NOT NULL,revision TEXT NOT NULL,snapshot_json TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS model_admission_history(id INTEGER PRIMARY KEY,model_id INTEGER NOT NULL,event TEXT NOT NULL CHECK(event IN ('admitted','revoked')),actor TEXT NOT NULL,occurred_at TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',repo_id TEXT NOT NULL,revision TEXT NOT NULL,snapshot_json TEXT NOT NULL);
  CREATE INDEX IF NOT EXISTS idx_model_admission_history_model ON model_admission_history(model_id,id);
  CREATE TABLE IF NOT EXISTS model_versions(id INTEGER PRIMARY KEY,model_id INTEGER NOT NULL REFERENCES league_models(id),version_key TEXT NOT NULL,filename TEXT,sha256 TEXT,size_bytes INTEGER,source TEXT NOT NULL DEFAULT '',license TEXT NOT NULL DEFAULT '',metadata_json TEXT NOT NULL DEFAULT '{}',runtime TEXT NOT NULL DEFAULT 'llamafile',status TEXT NOT NULL DEFAULT 'catalogued',managed_copy INTEGER NOT NULL DEFAULT 0,license_verified INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,UNIQUE(model_id,version_key));
  CREATE TABLE IF NOT EXISTS tournaments(id INTEGER PRIMARY KEY,name TEXT NOT NULL,format TEXT NOT NULL DEFAULT 'PURE_AI',status TEXT NOT NULL DEFAULT 'planned',created_at TEXT NOT NULL,rules_version TEXT NOT NULL DEFAULT '1',qualification_percent INTEGER NOT NULL DEFAULT 80,initial_entrant_count INTEGER,late_admission_limit INTEGER,late_admission_used INTEGER NOT NULL DEFAULT 0,parent_tournament_id INTEGER,admission_batch_id INTEGER);
  CREATE TABLE IF NOT EXISTS tournament_entries(tournament_id INTEGER NOT NULL REFERENCES tournaments(id),model_id INTEGER NOT NULL REFERENCES league_models(id),version_id INTEGER REFERENCES model_versions(id),PRIMARY KEY(tournament_id,model_id));
  CREATE TABLE IF NOT EXISTS tournament_pairings(id INTEGER PRIMARY KEY,tournament_id INTEGER NOT NULL REFERENCES tournaments(id),white_model_id INTEGER NOT NULL REFERENCES league_models(id),black_model_id INTEGER NOT NULL REFERENCES league_models(id),leg INTEGER NOT NULL CHECK(leg IN (1,2)),status TEXT NOT NULL DEFAULT 'pending',game_id INTEGER,UNIQUE(tournament_id,white_model_id,black_model_id,leg));
  CREATE INDEX IF NOT EXISTS idx_pairings_tournament ON tournament_pairings(tournament_id,status);
  CREATE TABLE IF NOT EXISTS tournament_seeds(
   tournament_id INTEGER NOT NULL REFERENCES tournaments(id),
   model_id INTEGER NOT NULL REFERENCES league_models(id),
   seed INTEGER NOT NULL,
   PRIMARY KEY(tournament_id,model_id),
   UNIQUE(tournament_id,seed)
  );
  CREATE TABLE IF NOT EXISTS token_budget_profiles(config_key TEXT PRIMARY KEY,current_max_tokens INTEGER NOT NULL,pending_max_tokens INTEGER,low_usage_samples INTEGER NOT NULL DEFAULT 0,last_reason TEXT,last_tournament_id INTEGER,updated_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS tournament_entry_budgets(tournament_id INTEGER NOT NULL REFERENCES tournaments(id),model_id INTEGER NOT NULL REFERENCES league_models(id),version_id INTEGER NOT NULL REFERENCES model_versions(id),config_key TEXT NOT NULL,base_max_tokens INTEGER NOT NULL,effective_max_tokens INTEGER NOT NULL,PRIMARY KEY(tournament_id,model_id));
  CREATE TABLE IF NOT EXISTS token_budget_observations(id INTEGER PRIMARY KEY,tournament_id INTEGER NOT NULL,model_id INTEGER NOT NULL,config_key TEXT NOT NULL,max_tokens INTEGER NOT NULL,completion_tokens INTEGER,finish_reason TEXT,truncated INTEGER NOT NULL,valid_move INTEGER NOT NULL,attempt INTEGER NOT NULL,observed_at TEXT NOT NULL);
  CREATE INDEX IF NOT EXISTS idx_token_budget_observations_config ON token_budget_observations(config_key,tournament_id);

  """)
  cols={r[1] for r in c.execute('PRAGMA table_info(model_versions)')}
  if 'license_verified' not in cols:
   c.execute('ALTER TABLE model_versions ADD COLUMN license_verified INTEGER NOT NULL DEFAULT 0')
  tournament_cols={r[1] for r in c.execute('PRAGMA table_info(tournaments)')}
  for name, declaration in (('initial_entrant_count','INTEGER'),('late_admission_limit','INTEGER'),('late_admission_used','INTEGER NOT NULL DEFAULT 0'),('parent_tournament_id','INTEGER'),('admission_batch_id','INTEGER')):
   if name not in tournament_cols: c.execute(f'ALTER TABLE tournaments ADD COLUMN {name} {declaration}')
  c.executescript("""
   CREATE TABLE IF NOT EXISTS tournament_admission_batches(
    id INTEGER PRIMARY KEY,parent_tournament_id INTEGER NOT NULL REFERENCES tournaments(id),
    qualification_tournament_id INTEGER NOT NULL UNIQUE REFERENCES tournaments(id),
    available_slots INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'running',created_at TEXT NOT NULL,completed_at TEXT);
   CREATE TABLE IF NOT EXISTS tournament_admission_results(
    id INTEGER PRIMARY KEY,batch_id INTEGER NOT NULL REFERENCES tournament_admission_batches(id),
    parent_tournament_id INTEGER NOT NULL REFERENCES tournaments(id),model_id INTEGER NOT NULL REFERENCES league_models(id),
    rank INTEGER NOT NULL,points INTEGER NOT NULL,wins INTEGER NOT NULL,draws INTEGER NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('qualified','not_qualified','capacity_exhausted')),
    decided_at TEXT NOT NULL,UNIQUE(parent_tournament_id,model_id),UNIQUE(batch_id,model_id));
   CREATE INDEX IF NOT EXISTS idx_admission_results_parent ON tournament_admission_results(parent_tournament_id,rank);
  """)
  if 'qualification_percent' not in tournament_cols: c.execute('ALTER TABLE tournaments ADD COLUMN qualification_percent INTEGER NOT NULL DEFAULT 80')
  pair_cols={r[1] for r in c.execute('PRAGMA table_info(tournament_pairings)')}
  if 'stage' not in pair_cols: c.execute("ALTER TABLE tournament_pairings ADD COLUMN stage TEXT NOT NULL DEFAULT 'league'")
  if 'round_no' not in pair_cols: c.execute("ALTER TABLE tournament_pairings ADD COLUMN round_no INTEGER")
  if 'match_no' not in pair_cols: c.execute("ALTER TABLE tournament_pairings ADD COLUMN match_no INTEGER")
  if 'winner_model_id' not in pair_cols: c.execute("ALTER TABLE tournament_pairings ADD COLUMN winner_model_id INTEGER REFERENCES league_models(id)")
  for name, declaration in (('draft_filename','TEXT'),('draft_sha256','TEXT'),('draft_size_bytes','INTEGER'),('draft_status',"TEXT NOT NULL DEFAULT 'catalogued'"),('draft_managed_copy','INTEGER NOT NULL DEFAULT 0'),('draft_download_url','TEXT'),('draft_source_path','TEXT')):
   if name not in cols:
    c.execute(f'ALTER TABLE model_versions ADD COLUMN {name} {declaration}')
def normalize_inference_config(metadata):
 metadata = metadata or {}
 inference = metadata.get('inference', {})
 if inference is None: inference = {}
 if not isinstance(inference, dict): raise ValueError('Parametry inferencji muszą być obiektem')
 unknown = set(inference) - {'thinking', 'temperature', 'max_tokens'}
 if unknown: raise ValueError('Nieobsługiwane parametry inferencji: ' + ', '.join(sorted(unknown)))
 thinking = inference.get('thinking', False)
 if not isinstance(thinking, bool): raise ValueError('Parametr thinking musi mieć wartość true albo false')
 temperature = inference.get('temperature', 0.0)
 if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
  raise ValueError('Parametr temperature musi być liczbą od 0 do 2')
 max_tokens = inference.get('max_tokens', 512 if thinking else 16)
 if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 8192:
  raise ValueError('Parametr max_tokens musi być liczbą całkowitą od 1 do 8192')
 return {'thinking': thinking, 'temperature': float(temperature), 'max_tokens': max_tokens}


def adaptive_budget_config_key(model_sha256, draft_sha256, metadata):
 inference = normalize_inference_config(metadata)
 payload = {'model_sha256': (model_sha256 or '').lower(),
            'draft_sha256': (draft_sha256 or '').lower(),
            'inference': inference}
 return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def prepare_tournament_budgets(tournament_id):
 snapshots={}
 with connect() as c:
  entries=c.execute("SELECT e.model_id,e.version_id,v.sha256,v.draft_sha256,v.metadata_json FROM tournament_entries e JOIN model_versions v ON v.id=e.version_id WHERE e.tournament_id=?",(tournament_id,)).fetchall()
  for row in entries:
   metadata=json.loads(row['metadata_json'] or '{}')
   inference=normalize_inference_config(metadata)
   base=inference['max_tokens']
   key=adaptive_budget_config_key(row['sha256'],row['draft_sha256'],metadata)
   existing=c.execute('SELECT effective_max_tokens FROM tournament_entry_budgets WHERE tournament_id=? AND model_id=?',(tournament_id,row['model_id'])).fetchone()
   if existing:
    snapshots[row['model_id']]=int(existing['effective_max_tokens'])
    continue
   now=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
   c.execute('INSERT OR IGNORE INTO token_budget_profiles(config_key,current_max_tokens,updated_at) VALUES(?,?,?)',(key,base,now))
   profile=c.execute('SELECT current_max_tokens,pending_max_tokens FROM token_budget_profiles WHERE config_key=?',(key,)).fetchone()
   effective=int(profile['pending_max_tokens'] if profile['pending_max_tokens'] is not None else profile['current_max_tokens'])
   if profile['pending_max_tokens'] is not None:
    c.execute('UPDATE token_budget_profiles SET current_max_tokens=?,pending_max_tokens=NULL,updated_at=? WHERE config_key=?',(effective,now,key))
   c.execute('INSERT INTO tournament_entry_budgets(tournament_id,model_id,version_id,config_key,base_max_tokens,effective_max_tokens) VALUES(?,?,?,?,?,?)',(tournament_id,row['model_id'],row['version_id'],key,base,effective))
   snapshots[row['model_id']]=effective
 return snapshots


def token_budget_info(model_sha256, draft_sha256, metadata):
 inference=normalize_inference_config(metadata)
 base=inference['max_tokens']
 key=adaptive_budget_config_key(model_sha256,draft_sha256,metadata)
 with connect() as c:
  row=c.execute('SELECT current_max_tokens,pending_max_tokens,last_reason,low_usage_samples FROM token_budget_profiles WHERE config_key=?',(key,)).fetchone()
 if row is None:
  return {'config_key':key,'current_max_tokens':base,'pending_max_tokens':None,'last_reason':None,'low_usage_samples':0}
 return {'config_key':key,'current_max_tokens':int(row['current_max_tokens']),'pending_max_tokens':int(row['pending_max_tokens']) if row['pending_max_tokens'] is not None else None,'last_reason':row['last_reason'],'low_usage_samples':int(row['low_usage_samples'])}


def record_token_budget_observations(tournament_id, model_id, model_sha256, draft_sha256, metadata, observations):
 if not observations:
  return None
 key=adaptive_budget_config_key(model_sha256,draft_sha256,metadata)
 now=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
 with connect() as c:
  snapshot=c.execute('SELECT effective_max_tokens FROM tournament_entry_budgets WHERE tournament_id=? AND model_id=?',(tournament_id,model_id)).fetchone()
  if snapshot is None:
   return None
  current=int(snapshot['effective_max_tokens'])
  c.execute('INSERT OR IGNORE INTO token_budget_profiles(config_key,current_max_tokens,updated_at) VALUES(?,?,?)',(key,current,now))
  profile=c.execute('SELECT current_max_tokens,pending_max_tokens,low_usage_samples FROM token_budget_profiles WHERE config_key=?',(key,)).fetchone()
  pending=int(profile['pending_max_tokens']) if profile['pending_max_tokens'] is not None else None
  low_samples=int(profile['low_usage_samples'])
  has_truncation=False
  low_count=0
  clear_non_low=False
  for obs in observations:
   max_tokens=int(obs.get('max_tokens') or current)
   completion=obs.get('completion_tokens')
   finish=obs.get('finish_reason')
   truncated=bool(obs.get('truncated'))
   valid=bool(obs.get('valid_move'))
   attempt=int(obs.get('attempt') or 1)
   c.execute('INSERT INTO token_budget_observations(tournament_id,model_id,config_key,max_tokens,completion_tokens,finish_reason,truncated,valid_move,attempt,observed_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
    (tournament_id,model_id,key,max_tokens,int(completion) if isinstance(completion,int) and completion>=0 else None,str(finish)[:40] if finish is not None else None,int(truncated),int(valid),attempt,now))
   if truncated:
    has_truncation=True
   elif valid and isinstance(completion,int) and finish in ('stop','eos','end_turn'):
    if completion <= max(1,int(max_tokens*0.25)):
     low_count+=1
    else:
     clear_non_low=True
  reason=None
  if has_truncation:
   pending=min(8192,max(current*2,pending or current))
   low_samples=0
   reason='Odpowiedź osiągnęła limit tokenów lub finish_reason=length'
  elif low_count:
   low_samples=0 if clear_non_low else low_samples+low_count
   if low_samples>=20:
    next_budget=max(8,int(current*0.75))
    if next_budget<current and not (pending is not None and pending>current):
     pending=next_budget
     reason=f'{low_samples} poprawnych odpowiedzi zużyło nie więcej niż 25% budżetu'
    low_samples=0
   if clear_non_low and pending is not None and pending<current:
    pending=None
    reason='Wykorzystanie budżetu nie potwierdza bezpiecznego zmniejszenia'
  elif clear_non_low:
   low_samples=0
   if pending is not None and pending<current:
    pending=None
    reason='Wykorzystanie budżetu nie potwierdza bezpiecznego zmniejszenia'
  if reason:
   c.execute('UPDATE token_budget_profiles SET pending_max_tokens=?,low_usage_samples=?,last_reason=?,last_tournament_id=?,updated_at=? WHERE config_key=?',(pending,low_samples,reason,tournament_id,now,key))
  else:
   c.execute('UPDATE token_budget_profiles SET low_usage_samples=?,updated_at=? WHERE config_key=?',(low_samples,now,key))
 return {'config_key':key,'current_max_tokens':current,'pending_max_tokens':pending,'reason':reason,'low_usage_samples':low_samples}

def register_model(name,filename=None,source='',license='',metadata=None,format='PURE_AI',license_verified=False):
 if not name or format not in ('PURE_AI','AI_ENGINE'): raise ValueError('Nieprawidłowa nazwa lub format')
 if is_excluded_model_identity(name=name, source=source, metadata=metadata):
  raise ValueError('Model jest trwale wyłączony z AI Chess Arena (Issue #71)')
 if license_verified:
  normalized_license=(license or '').strip().lower()
  if not (source or '').strip().lower().startswith('https://'):
   raise ValueError('Zatwierdzona licencja wymaga źródła HTTPS')
  if not normalized_license or normalized_license in ('nieustalona','unknown','n/a','unverified','unspecified','none'):
   raise ValueError('Nie można zatwierdzić nieustalonej licencji')
 metadata = dict(metadata or {})
 inference_config = normalize_inference_config(metadata)
 metadata['inference'] = inference_config
 inference_key = json.dumps(inference_config, sort_keys=True, separators=(',', ':'))
 draft = metadata.get('draft_model')
 if draft is not None:
  if not isinstance(draft, dict): raise ValueError('Nieprawidłowy manifest modelu draft')
  draft_filename = draft.get('filename')
  draft_sha = draft.get('sha256')
  draft_size = draft.get('size_bytes')
  draft_url = draft.get('download_url')
  if not isinstance(draft_filename,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,180}\.gguf',draft_filename): raise ValueError('Nieprawidłowa nazwa pliku draft GGUF')
  if not isinstance(draft_sha,str) or not re.fullmatch(r'[0-9a-fA-F]{64}',draft_sha): raise ValueError('Nieprawidłowy SHA-256 pliku draft')
  if not isinstance(draft_size,int) or draft_size<=0: raise ValueError('Nieprawidłowy rozmiar pliku draft')
  if not isinstance(draft_url,str) or not draft_url.startswith('https://'): raise ValueError('Plik draft wymaga źródła HTTPS')
  if not isinstance(draft.get('source_path'),str) or not draft['source_path'] or any(part in ('.','..') for part in draft['source_path'].split('/')): raise ValueError('Brak lub nieprawidłowa ścieżka źródłowa pliku draft')
  if draft_filename == metadata.get('filename'): raise ValueError('Target i draft muszą wskazywać różne pliki')
 # A catalog entry carries an immutable remote manifest; the GGUF itself is
 # optional and is fetched into the private cache only when a game needs it.
 if filename is None:
  filename = metadata.get('filename')
 digest = metadata.get('sha256')
 size = metadata.get('size_bytes')
 if filename is not None and (not isinstance(filename,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,180}\.gguf',filename)):
  raise ValueError('Wymagana bezpieczna nazwa pliku GGUF')
 if digest is not None and (not isinstance(digest,str) or not re.fullmatch(r'[0-9a-fA-F]{64}',digest)):
  raise ValueError('Nieprawidłowy SHA-256 manifestu modelu')
 if size is not None and (not isinstance(size,int) or size <= 0):
  raise ValueError('Nieprawidłowy rozmiar manifestu modelu')
 p=(MODEL_DIR/filename).resolve() if filename else None; status='catalogued'
 if p:
  if p.parent!=MODEL_DIR.resolve() or p.suffix.lower()!='.gguf': raise ValueError('Nieprawidłowa ścieżka GGUF')
  if p.is_file():
   actual_size=p.stat().st_size; h=hashlib.sha256()
   with p.open('rb') as f:
    for chunk in iter(lambda:f.read(1048576),b''): h.update(chunk)
   actual_digest=h.hexdigest()
   if size is not None and actual_size != size or digest is not None and actual_digest.lower() != digest.lower(): raise ValueError('Lokalny GGUF nie zgadza się z manifestem SHA-256/rozmiaru')
   size=actual_size; digest=actual_digest; status='downloaded'
 if any(value is not None for value in (filename,digest,size)) and not all(value is not None for value in (filename,digest,size)):
  raise ValueError('Manifest modelu musi zawierać nazwę pliku, rozmiar i SHA-256')
 # Different repositories often publish a generic basename such as model.gguf.
 # Keep the original upstream path in metadata, but make the local cache name
 # content-specific whenever that basename is already assigned to other bytes.
 if filename and digest:
  with connect() as c:
   collision=c.execute('SELECT 1 FROM model_versions WHERE filename=? AND sha256<>? LIMIT 1',(filename,digest)).fetchone()
  if collision:
   metadata.setdefault('source_path', filename)
   stem=Path(filename).stem
   filename=f'{stem}-{digest[:16]}.gguf'
 # Cache paths are unique per catalog entry/configuration. This prevents a
 # cleanup of a standalone target from deleting a shared file used by a pair.
 asset_key = hashlib.sha256(f"{digest or ''}:{draft_sha if draft else ''}".encode()).hexdigest()[:16]
 config_key = hashlib.sha256(f"{digest or ''}:{draft_sha if draft else ''}:{inference_key}".encode()).hexdigest()[:16]
 if filename:
  with connect() as c:
   collision=c.execute('SELECT 1 FROM model_versions WHERE filename IN (?,?) OR draft_filename IN (?,?) LIMIT 1',(filename,filename,filename,filename)).fetchone()
  if collision:
   metadata.setdefault('source_path', metadata.get('filename') or filename)
   filename=f'{Path(filename).stem}-{asset_key}.gguf'
 if draft:
  with connect() as c:
   collision=c.execute('SELECT 1 FROM model_versions WHERE filename=? OR draft_filename=? LIMIT 1',(draft_filename,draft_filename)).fetchone()
  if collision:
   draft_filename=f'{Path(draft_filename).stem}-{asset_key}.gguf'
 now=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
 with connect() as c:
  c.execute('INSERT OR IGNORE INTO league_models(name,format,created_at) VALUES(?,?,?)',(name,format,now)); m=c.execute('SELECT id,format FROM league_models WHERE name=?',(name,)).fetchone()
  if m['format']!=format: raise ValueError('Model istnieje w innym formacie')
  version_key=config_key if digest else (filename or ('catalog:'+name))
  c.execute('''INSERT OR IGNORE INTO model_versions(model_id,version_key,filename,sha256,size_bytes,source,license,metadata_json,status,license_verified,created_at,draft_filename,draft_sha256,draft_size_bytes,draft_download_url,draft_source_path) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(m['id'],version_key,filename,digest,size,source,license,json.dumps(metadata,ensure_ascii=False),status,int(bool(license_verified and source and license)),now,draft_filename if draft else None,draft.get('sha256') if draft else None,draft.get('size_bytes') if draft else None,draft.get('download_url') if draft else None,draft.get('source_path') if draft else None))
  vs=c.execute('SELECT * FROM model_versions WHERE model_id=? ORDER BY id DESC',(m['id'],)).fetchall()
  return {'id':m['id'],'name':name,'format':format,'versions':[dict(v) for v in vs]}
def _roster_candidates(c, models):
 candidates=[]
 for model in models:
  candidate=dict(model)
  try:
   version_id=model_allowlist.roster_model_version(c, model_id=model['id'], scope=model['format'])
  except model_allowlist.AllowlistError as exc:
   version_id=None
   candidate['block_reason']=str(exc)
  version=c.execute('SELECT source,metadata_json FROM model_versions WHERE id=?',(version_id,)).fetchone()
  candidate.update(version_id=version_id, source=version['source'] if version else '',
                   metadata_json=version['metadata_json'] if version else '{}')
  candidates.append(candidate)
 return candidates


def create_round_robin(name,format='PURE_AI',qualification_percent=80):
 if isinstance(qualification_percent,bool) or not isinstance(qualification_percent,int) or not 75<=qualification_percent<=90:
  raise ValueError('Procent awansu do draftu musi wynosić od 75 do 90')
 with connect() as c:
  # Every active registry row is an entrant. A missing version or manifest is
  # represented explicitly and blocks execution later; it never hides a player.
  c.execute('BEGIN IMMEDIATE')
  candidates=_roster_candidates(c,c.execute('''SELECT id,name,format,active
      FROM league_models WHERE active=1 AND format=? ORDER BY id''',(format,)))
  if len(candidates)<2:
   raise ValueError('Potrzeba co najmniej dwóch aktywnych wpisów rejestru')
  ms=[dict(row) for row in candidates]
  ms=[model for model in ms if not is_excluded_model_identity(
      name=model.get('name',''), source=model.get('source',''), metadata=model.get('metadata_json'))]
  if len(ms)<2:
   raise ValueError('Po wykluczeniu niedopuszczonych modeli potrzeba co najmniej dwóch aktywnych wpisów')
  now=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
  tid=c.execute("INSERT INTO tournaments(name,format,created_at,rules_version,qualification_percent) VALUES(?,?,?,'2',?)",(name,format,now,qualification_percent)).lastrowid
  for model in ms:
   c.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,?)',(tid,model['id'],model['version_id']))
  for i,a in enumerate(ms):
   for b in ms[i+1:]:
    c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,1,'league')",(tid,a['id'],b['id']))
    c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,2,'league')",(tid,b['id'],a['id']))
  expected_qualifiers=max(2,math.ceil(len(ms)*qualification_percent/100))
  expected_qualifiers=min(len(ms),expected_qualifiers)
  return {'id':tid,'name':name,'format':format,'players':len(ms),'qualification_percent':qualification_percent,'expected_qualifiers':expected_qualifiers,'games_planned':len(ms)*(len(ms)-1),'draft_games_planned':expected_qualifiers-1,'total_games_planned':len(ms)*(len(ms)-1)+expected_qualifiers-1,'draft_format':'ALL_WINNERS_PLUS_TOP_SCORING_REMAINDER','status':'planned'}


def add_prestart_tournament_entries(tournament_id, model_ids):
 """Add any number of eligible registry models before the tournament starts."""
 if not isinstance(model_ids,list) or not model_ids or any(isinstance(v,bool) or not isinstance(v,int) or v<1 for v in model_ids):
  raise ValueError('Wybierz co najmniej jednego zawodnika')
 if len(set(model_ids))!=len(model_ids): raise ValueError('Lista zawodników zawiera duplikaty')
 with connect() as c:
  c.execute('BEGIN IMMEDIATE')
  tournament=c.execute('SELECT format,status,initial_entrant_count,parent_tournament_id FROM tournaments WHERE id=?',(tournament_id,)).fetchone()
  if tournament is None: raise ValueError('Nie znaleziono turnieju')
  if tournament['parent_tournament_id'] is not None:
   raise ValueError('Skład turnieju eliminacyjnego jest zamknięty po utworzeniu eliminacji')
  if tournament['status']!='planned' or tournament['initial_entrant_count'] is not None:
   raise ValueError('Nowych zawodników bez limitu można dodawać wyłącznie przed pierwszym uruchomieniem turnieju')
  placeholders=','.join('?' for _ in model_ids)
  sql=f"SELECT id,name,format,active FROM league_models WHERE id IN ({placeholders}) ORDER BY id"
  candidates=_roster_candidates(c,c.execute(sql,model_ids))
  if len(candidates)!=len(model_ids): raise ValueError('Nie znaleziono wszystkich wskazanych zawodników')
  current=[int(r[0]) for r in c.execute('SELECT model_id FROM tournament_entries WHERE tournament_id=?',(tournament_id,)).fetchall()]
  for item in candidates:
   if item['format']!=tournament['format'] or item['active']!=1: raise ValueError(f'{item["name"]} jest nieaktywny lub ma inny format')
   if item['id'] in current: raise ValueError(f'{item["name"]} już uczestniczy w turnieju')
   if item.get('block_reason'): raise ValueError(item['block_reason'])
   if not item['version_id']: raise ValueError(f'{item["name"]} nie ma zarejestrowanej wersji modelu')
   if is_excluded_model_identity(name=item['name'],source=item['source'],metadata=item['metadata_json']): raise ValueError(f'{item["name"]} jest wykluczony z AI Chess Arena')
  added=[]
  for item in candidates:
   c.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,?)',(tournament_id,item['id'],item['version_id']))
   for opponent_id in current+added:
    c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,1,'league')",(tournament_id,item['id'],opponent_id))
    c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,2,'league')",(tournament_id,opponent_id,item['id']))
   added.append(int(item['id']))
  return {'tournament_id':tournament_id,'added_model_ids':added,'added_count':len(added),'total_entrants':len(current)+len(added)}


def initialize_late_admission_quota(tournament_id):
 """Freeze the original roster size and late-entry quota exactly once."""
 with connect() as c:
  c.execute('BEGIN IMMEDIATE')
  row=c.execute('SELECT initial_entrant_count,late_admission_limit FROM tournaments WHERE id=?',(tournament_id,)).fetchone()
  if row is None: raise ValueError('Nie znaleziono turnieju')
  if row['initial_entrant_count'] is None:
   count=int(c.execute('SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?',(tournament_id,)).fetchone()[0])
   limit=max(5,math.ceil(count*0.5))
   c.execute('UPDATE tournaments SET initial_entrant_count=?,late_admission_limit=? WHERE id=? AND initial_entrant_count IS NULL',(count,limit,tournament_id))
   return {'initial_entrant_count':count,'late_admission_limit':limit}
  return {'initial_entrant_count':int(row['initial_entrant_count']),'late_admission_limit':int(row['late_admission_limit'])}


def create_late_admission_batch(parent_tournament_id, model_ids):
 """Create a private round-robin elimination tournament for new candidates."""
 if not isinstance(model_ids,list) or len(model_ids)<2 or any(isinstance(v,bool) or not isinstance(v,int) or v<1 for v in model_ids):
  raise ValueError('Wybierz co najmniej dwóch kandydatów do eliminacji')
 if len(set(model_ids))!=len(model_ids): raise ValueError('Lista kandydatów zawiera duplikaty')
 with connect() as c:
  c.execute('BEGIN IMMEDIATE')
  parent=c.execute('SELECT id,name,format,status,initial_entrant_count,late_admission_limit,late_admission_used,parent_tournament_id FROM tournaments WHERE id=?',(parent_tournament_id,)).fetchone()
  if parent is None: raise ValueError('Nie znaleziono turnieju')
  if parent['parent_tournament_id'] is not None: raise ValueError('Nie można tworzyć kolejnych poziomów eliminacji dla turnieju eliminacyjnego')
  if parent['initial_entrant_count'] is None: raise ValueError('Limit nowych zawodników zostanie ustalony przy pierwszym uruchomieniu turnieju')
  if parent['status']!='stopped': raise ValueError('Eliminacje nowych zawodników można przygotować wyłącznie po bezpiecznym zatrzymaniu turnieju')
  if c.execute("SELECT 1 FROM tournament_pairings WHERE tournament_id=? AND stage='draft' LIMIT 1",(parent_tournament_id,)).fetchone():
   raise ValueError('Nie można dołączać nowych zawodników po rozpoczęciu fazy pucharowej')
  active=c.execute("SELECT COUNT(*) FROM tournament_admission_batches WHERE parent_tournament_id=? AND status IN ('running','finalizing')",(parent_tournament_id,)).fetchone()[0]
  if active: raise ValueError('Turniej ma już aktywne eliminacje nowych zawodników')
  slots=int(parent['late_admission_limit'])-int(parent['late_admission_used'])
  if slots<=0: raise ValueError('Wykorzystano cały limit nowych zawodników')
  placeholders=','.join('?' for _ in model_ids)
  sql=f"SELECT id,name,format,active FROM league_models WHERE id IN ({placeholders}) ORDER BY id"
  candidates=_roster_candidates(c,c.execute(sql,model_ids))
  if len(candidates)!=len(model_ids): raise ValueError('Nie znaleziono wszystkich wskazanych kandydatów')
  existing={int(r[0]) for r in c.execute('SELECT model_id FROM tournament_entries WHERE tournament_id=?',(parent_tournament_id,)).fetchall()}
  attempted={int(r[0]) for r in c.execute('SELECT model_id FROM tournament_admission_results WHERE parent_tournament_id=?',(parent_tournament_id,)).fetchall()}
  for item in candidates:
   if item['format']!=parent['format'] or item['active']!=1: raise ValueError(f'Kandydat {item["name"]} jest nieaktywny lub ma inny format')
   if item['id'] in existing: raise ValueError(f'{item["name"]} już uczestniczy w turnieju')
   if item['id'] in attempted: raise ValueError(f'{item["name"]} był już oceniany w eliminacjach tego turnieju')
   if item.get('block_reason'): raise ValueError(item['block_reason'])
   if not item['version_id']: raise ValueError(f'{item["name"]} nie ma zarejestrowanej wersji modelu')
   if is_excluded_model_identity(name=item['name'],source=item['source'],metadata=item['metadata_json']): raise ValueError(f'{item["name"]} jest wykluczony z AI Chess Arena')
  now=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
  child_name=f'Eliminacje nowych zawodników · turniej #{parent_tournament_id} · {now}'
  child_id=c.execute("INSERT INTO tournaments(name,format,status,created_at,rules_version,qualification_percent,parent_tournament_id) VALUES(?,?, 'planned',?,'1',80,?)",(child_name,parent['format'],now,parent_tournament_id)).lastrowid
  for item in candidates:
   c.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,?)',(child_id,item['id'],item['version_id']))
  for i,a in enumerate(candidates):
   for b in candidates[i+1:]:
    c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,1,'league')",(child_id,a['id'],b['id']))
    c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,2,'league')",(child_id,b['id'],a['id']))
  batch_id=c.execute("INSERT INTO tournament_admission_batches(parent_tournament_id,qualification_tournament_id,available_slots,status,created_at) VALUES(?,?,?,'running',?)",(parent_tournament_id,child_id,slots,now)).lastrowid
  c.execute('UPDATE tournaments SET admission_batch_id=? WHERE id=?',(batch_id,child_id))
  return {'batch_id':batch_id,'parent_tournament_id':parent_tournament_id,'qualification_tournament_id':child_id,'candidates':len(candidates),'available_slots':slots,'status':'planned'}


def finalize_late_admission_batch(qualification_tournament_id):
 """Persist deterministic elimination ranking and append only qualified entrants."""
 with connect() as c:
  c.execute('BEGIN IMMEDIATE')
  batch=c.execute("SELECT b.*,p.format,p.status AS parent_status,p.initial_entrant_count,p.late_admission_limit,p.late_admission_used FROM tournament_admission_batches b JOIN tournaments p ON p.id=b.parent_tournament_id WHERE b.qualification_tournament_id=?",(qualification_tournament_id,)).fetchone()
  if batch is None: return None
  if batch['status']=='completed': return {'batch_id':batch['id'],'status':'completed','already_finalized':True}
  if batch['parent_status']!='stopped': raise ValueError('Turniej nadrzędny musi pozostać zatrzymany do czasu zatwierdzenia eliminacji')
  child=c.execute('SELECT status FROM tournaments WHERE id=?',(qualification_tournament_id,)).fetchone()
  if child is None or child['status']!='completed': raise ValueError('Eliminacje nie zostały jeszcze zakończone')
  standings=_league_standings(c,qualification_tournament_id)
  ranked=sorted(standings,key=lambda r:(-int(r['points']),-int(r['wins']),-int(r['draws']),str(r['name']).casefold(),int(r['model_id'])))
  remaining=max(0,int(batch['late_admission_limit'])-int(batch['late_admission_used']))
  eligible=[r for r in ranked if int(r['wins'])>=1]
  selected={int(r['model_id']) for r in eligible[:remaining]}
  now=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
  current_ids=[int(r[0]) for r in c.execute('SELECT model_id FROM tournament_entries WHERE tournament_id=?',(batch['parent_tournament_id'],)).fetchall()]
  admitted_so_far=[]
  ranking=[]
  for rank,row in enumerate(ranked,1):
   model_id=int(row['model_id'])
   outcome='qualified' if model_id in selected else ('capacity_exhausted' if int(row['wins'])>=1 and remaining>0 and len(selected)>=remaining else 'not_qualified')
   c.execute('INSERT INTO tournament_admission_results(batch_id,parent_tournament_id,model_id,rank,points,wins,draws,outcome,decided_at) VALUES(?,?,?,?,?,?,?,?,?)',(batch['id'],batch['parent_tournament_id'],model_id,rank,int(row['points']),int(row['wins']),int(row['draws']),outcome,now))
   ranking.append({'model_id':model_id,'name':row['name'],'rank':rank,'points':int(row['points']),'wins':int(row['wins']),'draws':int(row['draws']),'outcome':outcome})
   if model_id in selected:
    version=c.execute('SELECT version_id FROM tournament_entries WHERE tournament_id=? AND model_id=?',(qualification_tournament_id,model_id)).fetchone()
    model_allowlist.resolve_admitted_artifact(
     c,model_id=model_id,version_id=version['version_id'],scope=batch['format'])
    c.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,?)',(batch['parent_tournament_id'],model_id,version['version_id']))
    for opponent_id in current_ids+admitted_so_far:
     c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,1,'league')",(batch['parent_tournament_id'],model_id,opponent_id))
     c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,stage) VALUES(?,?,?,2,'league')",(batch['parent_tournament_id'],opponent_id,model_id))
    admitted_so_far.append(model_id)
  added=len(selected)
  c.execute('UPDATE tournaments SET late_admission_used=late_admission_used+? WHERE id=?',(added,batch['parent_tournament_id']))
  c.execute("UPDATE tournament_admission_batches SET status='completed',completed_at=? WHERE id=?",(now,batch['id']))
  return {'batch_id':batch['id'],'status':'completed','qualified_model_ids':sorted(selected),'qualified_count':added,'available_slots_before':remaining,'ranking':ranking}


def tournament_entry_status(tournament_id, db=None):
 """Return every entrant; local cache absence is informational, not a blocker."""
 with (connect() if db is None else nullcontext(db)) as c:
  rows=c.execute('''SELECT e.model_id,e.version_id,m.name,m.active,
      v.filename,v.sha256,v.size_bytes,v.source,v.status,v.license,v.license_verified,
      v.managed_copy,v.draft_filename,v.draft_sha256,v.draft_size_bytes,
      v.draft_status,v.draft_managed_copy,v.metadata_json
      FROM tournament_entries e
      JOIN league_models m ON m.id=e.model_id
      LEFT JOIN model_versions v ON v.id=e.version_id
      WHERE e.tournament_id=? ORDER BY m.id''',(tournament_id,)).fetchall()
 entries=[]
 for row in rows:
  item=dict(row); blockers=[]
  try:
   metadata=json.loads(item.get('metadata_json') or '{}')
  except (TypeError,json.JSONDecodeError):
   metadata={}
  excluded=is_excluded_model_identity(name=item.get('name',''), source=item.get('source',''), metadata=metadata)
  revision=metadata.get('revision')
  download_url=metadata.get('download_url') or ''
  is_hf_source=isinstance(item.get('source'),str) and item['source'].startswith('https://huggingface.co/')
  pinned_hf=bool(isinstance(revision,str) and re.fullmatch(r'[0-9a-fA-F]{40}',revision) and
                  isinstance(download_url,str) and f'/resolve/{revision}/' in download_url)
  direct_https=bool(isinstance(item.get('source'),str) and item['source'].startswith('https://') and
                    item['source'].lower().endswith('.gguf'))
  manifest_ready=bool(
   item.get('version_id') and
   isinstance(item.get('filename'),str) and item['filename'].lower().endswith('.gguf') and
   isinstance(item.get('sha256'),str) and re.fullmatch(r'[0-9a-fA-F]{64}',item['sha256']) and
   isinstance(item.get('size_bytes'),int) and item['size_bytes']>0 and
   (pinned_hf if is_hf_source else direct_https or pinned_hf)
  )
  # #869: the nord pack is a multi-file set pinned by its canonical manifest
  # digest, not one GGUF. It runs only on phones, never downloaded by the VPS.
  nord_pack=metadata.get('engine')=='nord'
  if nord_pack:
   import nord_pack_manifest
   manifest_ready=bool(
    item.get('version_id') and item.get('sha256')==nord_pack_manifest.MANIFEST_SHA256 and
    metadata.get('pack_manifest_sha256')==nord_pack_manifest.MANIFEST_SHA256 and
    item.get('filename')==nord_pack_manifest.SOURCE_PATH and
    item.get('size_bytes')==nord_pack_manifest.TOTAL_BYTES and
    revision==nord_pack_manifest.REVISION and
    metadata.get('repo_id')==nord_pack_manifest.REPO_ID)
  license_verified=item.get('license_verified')==1
  local_file_available=False
  if item.get('filename') and item.get('managed_copy')==1 and item.get('status')=='downloaded':
   path=(MODEL_DIR/item['filename']).resolve()
   try:
    local_file_available=(path.parent==MODEL_DIR.resolve() and path.is_file() and
                          isinstance(item.get('size_bytes'),int) and path.stat().st_size==item['size_bytes'])
   except OSError:
    local_file_available=False
  draft_manifest_ready=True
  if item.get('draft_filename'):
   draft_url=item.get('draft_download_url') or ''
   draft_path=item.get('draft_source_path') or ''
   if is_hf_source:
    draft_prefix=item['source'].rstrip('/')+'/resolve/'
    draft_revision=draft_url[len(draft_prefix):].split('/',1)[0] if draft_url.startswith(draft_prefix) else ''
    draft_pinned=bool(re.fullmatch(r'[0-9a-fA-F]{40}',draft_revision) and draft_url.endswith('/'+draft_path))
   else:
    draft_pinned=bool(isinstance(draft_url,str) and draft_url.startswith('https://'))
   draft_manifest_ready=bool(
    item.get('draft_sha256') and re.fullmatch(r'[0-9a-fA-F]{64}',item['draft_sha256']) and
    isinstance(item.get('draft_size_bytes'),int) and item['draft_size_bytes']>0 and
    isinstance(draft_path,str) and draft_path and draft_pinned
   )
  draft_file_available=bool(item.get('draft_filename') and item.get('draft_managed_copy')==1 and
                            item.get('draft_status')=='downloaded' and
                            (MODEL_DIR/item['draft_filename']).is_file())
  if excluded: blockers.append('model jest trwale wyłączony z AI Chess Arena (Issue #71)')
  if item.get('active')!=1: blockers.append('wpis rejestru jest nieaktywny')
  if not item.get('version_id'): blockers.append('brak wersji modelu')
  if not manifest_ready: blockers.append('niekompletny lub nieprzypięty manifest')
  if not draft_manifest_ready: blockers.append('niekompletny manifest modelu draft')
  if not license_verified: blockers.append('licencja niezatwierdzona')
  entries.append({
   'model_id':item['model_id'],'name':item['name'],
   'active_registry_entry':item.get('active')==1,'tournament_entrant':not excluded,
   'version_id':item.get('version_id'),'manifest_ready':manifest_ready,
   'repo_id':metadata.get('repo_id') or metadata.get('repo'),'revision':revision,'license':item.get('license'),
   'license_verified':license_verified,'local_file_available':local_file_available,
   'local_file_required_before_start':False,
   'download_on_demand':not excluded and not nord_pack and manifest_ready and license_verified and not local_file_available,
   'draft_manifest_ready':draft_manifest_ready,
   'draft_file_available':draft_file_available,
   'draft_download_on_demand':not excluded and draft_manifest_ready and license_verified and bool(item.get('draft_filename')) and not draft_file_available,
   'ready':not blockers,'blockers':blockers
  })
 return entries



def tournament_required_version_ids(tournament_id=None):
 """Versions still needed by pending or resumable games, optionally in one tournament."""
 with connect() as c:
  sql="""SELECT DISTINCT e.version_id FROM tournament_entries e
      JOIN tournament_pairings p ON p.tournament_id=e.tournament_id
       AND (p.white_model_id=e.model_id OR p.black_model_id=e.model_id)
      WHERE p.status IN ('pending','running') AND e.version_id IS NOT NULL"""
  params=()
  if tournament_id is not None:
   sql+=' AND e.tournament_id=?'; params=(tournament_id,)
  rows=c.execute(sql,params).fetchall()
 return {int(row['version_id']) for row in rows}


def _seed_order(size):
 order=[1,2]
 while len(order)<size:
  last=len(order)*2+1
  order=[x for seed in order for x in (seed,last-seed)]
 return order

def _league_standings(c,tournament_id,strict_game_linkage=False):
 game_columns={row[1] for row in c.execute('PRAGMA table_info(games)')}
 if strict_game_linkage and not {'tournament_id','pairing_id'} <= game_columns:
  raise RuntimeError('Brak kolumn audytowych tournament_id/pairing_id w tabeli games')
 if strict_game_linkage:
  game_join="""g.id=p.game_id AND g.tournament_id=p.tournament_id
   AND g.pairing_id=p.id AND p.status='completed'
   AND g.result IN ('1-0','0-1','1/2-1/2')"""
 else:
  game_join="""g.id=p.game_id AND p.status='completed'
   AND g.result IN ('1-0','0-1','1/2-1/2')"""
 rows=c.execute(f'''SELECT e.model_id,m.name,
   COUNT(g.id) AS played,
   COALESCE(SUM(CASE
    WHEN (g.result='1-0' AND p.white_model_id=e.model_id) OR (g.result='0-1' AND p.black_model_id=e.model_id) THEN 3
    WHEN g.result='1/2-1/2' THEN 1 ELSE 0 END),0) AS points,
   COALESCE(SUM(CASE WHEN (g.result='1-0' AND p.white_model_id=e.model_id) OR (g.result='0-1' AND p.black_model_id=e.model_id) THEN 1 ELSE 0 END),0) AS wins,
   COALESCE(SUM(CASE WHEN g.result='1/2-1/2' THEN 1 ELSE 0 END),0) AS draws,
   COALESCE(SUM(CASE WHEN g.id IS NOT NULL AND g.result IN ('1-0','0-1') AND NOT
    ((g.result='1-0' AND p.white_model_id=e.model_id) OR (g.result='0-1' AND p.black_model_id=e.model_id)) THEN 1 ELSE 0 END),0) AS losses
   FROM tournament_entries e JOIN league_models m ON m.id=e.model_id
   LEFT JOIN tournament_pairings p ON p.tournament_id=e.tournament_id AND p.stage='league'
    AND (p.white_model_id=e.model_id OR p.black_model_id=e.model_id)
   LEFT JOIN games g ON {game_join}
   WHERE e.tournament_id=? GROUP BY e.model_id,m.name''',(tournament_id,)).fetchall()
 return sorted((dict(r) for r in rows),key=lambda r:(-r['points'],-r['wins'],-r['draws'],r['name'].casefold()))


def tournament_roster_counts(c,tournament_id):
 """Count unique active and eliminated entrants from the persisted tournament bracket."""
 entrant_ids={int(row[0]) for row in c.execute(
  'SELECT model_id FROM tournament_entries WHERE tournament_id=?',(tournament_id,)).fetchall()}
 seed_ids={int(row[0]) for row in c.execute(
  'SELECT model_id FROM tournament_seeds WHERE tournament_id=?',(tournament_id,)).fetchall()}
 # Before qualification is materialized, every roster member remains in the league.
 # Once seeds exist, non-qualifiers are eliminated and only bracket winners survive.
 if not seed_ids:
  remaining_ids=entrant_ids
 else:
  remaining_ids=entrant_ids & seed_ids
  completed=c.execute("""SELECT white_model_id,black_model_id,winner_model_id
   FROM tournament_pairings WHERE tournament_id=? AND stage='draft'
    AND status='completed' AND winner_model_id IS NOT NULL""",(tournament_id,)).fetchall()
  eliminated_ids=set()
  for row in completed:
   white,black,winner=(int(row[0]),int(row[1]),int(row[2]))
   if winner==white and black!=white: eliminated_ids.add(black)
   elif winner==black and white!=black: eliminated_ids.add(white)
  remaining_ids-=eliminated_ids
 eliminated_count=len(entrant_ids-remaining_ids)
 remaining_count=len(remaining_ids)
 return {'eliminated':eliminated_count,'remaining':remaining_count,
  'total':len(entrant_ids)}


def checkpointed_pairing(c, tournament_id, checkpoint):
    """Apply the coordinator's durable pairing guards without changing state."""
    running_rows = c.execute(
        "SELECT id,white_model_id,black_model_id,stage,status FROM tournament_pairings "
        "WHERE tournament_id=? AND status='running' ORDER BY id LIMIT 2", (tournament_id,)).fetchall()
    if len(running_rows) > 1:
        raise RuntimeError('Wznowienie zablokowane: turniej ma więcej niż jedno aktywne parowanie')
    if checkpoint:
        saved_pairing = checkpoint.get('pairing') or {}
        pairing_id = saved_pairing.get('id') if isinstance(saved_pairing, dict) else None
        if type(pairing_id) is not int:
            raise RuntimeError('Checkpoint nie wskazuje prawidłowego parowania')
        if running_rows and int(running_rows[0]['id']) != pairing_id:
            raise RuntimeError('Checkpoint wskazuje inne parowanie niż aktywne parowanie w bazie')
        row = c.execute(
            "SELECT id,white_model_id,black_model_id,stage,status FROM tournament_pairings "
            "WHERE tournament_id=? AND id=? AND status IN ('pending','running')",
            (tournament_id, pairing_id)).fetchone()
        if row is None:
            raise RuntimeError('Parowanie checkpointu nie jest oczekujące ani aktywne; wznowienie zablokowane')
        return row
    if running_rows:
        raise RuntimeError('Wykryto aktywne parowanie bez checkpointu; wznowienie zablokowane')
    return None


def pending_league_pairings(c, tournament_id, limit=-1):
    return c.execute(
        "SELECT id,white_model_id,black_model_id,stage,status FROM tournament_pairings "
        "WHERE tournament_id=? AND status='pending' AND stage='league' ORDER BY id LIMIT ?",
        (tournament_id, limit))


def _queue_snapshot(c, tournament, fixtures, live):
    tournament_id = tournament['id']
    rows = []
    blocker = None
    try:
        # Old read-only snapshots may predate the checkpoint schema.
        has_checkpoints = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tournament_checkpoints'").fetchone()
        checkpoint = tournament_checkpoint.load_from_connection(c, tournament_id) if has_checkpoints else None
        priority = checkpointed_pairing(c, tournament_id, checkpoint)
    except (ValueError, RuntimeError) as exc:
        blocker = str(exc)
    else:
        if priority is not None:
            rows.append((priority, 'checkpoint'))
        rows.extend((row, 'pending') for row in pending_league_pairings(c, tournament_id)
                    if priority is None or row['id'] != priority['id'])

        if tournament['rules_version'] == '2':
            round_no = c.execute(
                "SELECT MAX(round_no) FROM tournament_pairings WHERE tournament_id=? AND stage='draft'",
                (tournament_id,)).fetchone()[0]
            if round_no is not None:
                draft = c.execute(
                    "SELECT id,stage,status FROM tournament_pairings WHERE tournament_id=? "
                    "AND stage='draft' AND round_no=? AND status='pending' ORDER BY match_no,id",
                    (tournament_id, round_no))
                rows.extend((row, 'pending') for row in draft if priority is None or row['id'] != priority['id'])

    fixtures_by_id = {item['id']: item for item in fixtures}
    entrants = {entry['model_id']: entry for entry in tournament_entry_status(tournament_id, db=c)} if rows else {}

    def model_status(model_id):
        entry = entrants.get(model_id)
        if entry is None:
            return None
        return {
            'cache': 'available' if entry['local_file_available'] else 'unavailable',
            'download_on_demand': entry['download_on_demand'],
            'blockers': entry['blockers'],
        }

    items = []
    for position, (row, source) in enumerate(rows, 1):
        fixture = fixtures_by_id[row['id']]
        playing = (live.get('tournament_id') == tournament_id and live.get('pairing_id') == row['id']
                   and live.get('executor') in ('local', 'remote') and live.get('game_state') == 'active')
        items.append({
            'pairing_id': row['id'], 'position': position, 'stage': row['stage'],
            'status': row['status'], 'source': source, 'executor': live['executor'] if playing else None,
            'white_name': fixture['white_name'], 'black_name': fixture['black_name'],
            'white_model': model_status(fixture['white_model_id']),
            'black_model': model_status(fixture['black_model_id']),
        })
    return {
        'tournament_id': tournament_id, 'observed_at': time.time(),
        'state': 'blocked' if blocker else 'paused' if tournament['status'] == 'stopped' else 'observed',
        'blocker': blocker, 'pairings': items, 'worker_eligibility': None,
    }


def tournament_view(tournament_id,live=None):
 """Return a read-only tournament snapshot; never create seeds or pairings here."""
 live=live or {}
 with connect() as c:
  c.execute('BEGIN')
  tournament=c.execute('SELECT id,name,format,status,created_at,qualification_percent,initial_entrant_count,late_admission_limit,late_admission_used,parent_tournament_id,admission_batch_id,rules_version FROM tournaments WHERE id=?',(tournament_id,)).fetchone()
  if not tournament: raise KeyError('Nie znaleziono turnieju')
  standings=_league_standings(c,tournament_id,strict_game_linkage=True)
  roster_counts=tournament_roster_counts(c,tournament_id)
  game_columns={row[1] for row in c.execute('PRAGMA table_info(games)')}
  if not {'tournament_id','pairing_id'} <= game_columns:
   raise RuntimeError('Brak kolumn audytowych gier; widok turnieju pozostaje niedostępny')
  adjudication_status_col='g.adjudication_status' if 'adjudication_status' in game_columns else "'not_applicable'"
  adjudication_json_col='g.adjudication_json' if 'adjudication_json' in game_columns else "'{}'"
  rows=c.execute(f'''SELECT p.id,p.stage,p.round_no,p.match_no,p.leg,p.status,
    p.white_model_id,p.black_model_id,p.winner_model_id,p.game_id,
    w.name AS white_name,b.name AS black_name,
    sw.seed AS white_seed,sb.seed AS black_seed,
    g.id AS saved_game_id,g.result,g.ended_at,g.move_count,
    {adjudication_status_col} AS adjudication_status,
    {adjudication_json_col} AS adjudication_json
    FROM tournament_pairings p
    JOIN league_models w ON w.id=p.white_model_id
    JOIN league_models b ON b.id=p.black_model_id
    LEFT JOIN tournament_seeds sw ON sw.tournament_id=p.tournament_id AND sw.model_id=p.white_model_id
    LEFT JOIN tournament_seeds sb ON sb.tournament_id=p.tournament_id AND sb.model_id=p.black_model_id
    LEFT JOIN games g ON g.id=p.game_id AND g.tournament_id=p.tournament_id
      AND g.pairing_id=p.id AND g.result IN ('1-0','0-1','1/2-1/2')
      AND p.status='completed'
    WHERE p.tournament_id=? ORDER BY CASE p.stage WHEN 'league' THEN 0 ELSE 1 END,
      COALESCE(p.round_no,0),COALESCE(p.match_no,p.id),p.leg''',(tournament_id,)).fetchall()
  seeds=[dict(r) for r in c.execute('''SELECT s.model_id,s.seed,m.name
    FROM tournament_seeds s JOIN league_models m ON m.id=s.model_id
    WHERE s.tournament_id=? ORDER BY s.seed''',(tournament_id,)).fetchall()]
  admission_batches=[dict(r) for r in c.execute('''SELECT b.id,b.qualification_tournament_id,b.available_slots,b.status,b.created_at,b.completed_at,
    q.status AS qualification_status FROM tournament_admission_batches b
    JOIN tournaments q ON q.id=b.qualification_tournament_id
    WHERE b.parent_tournament_id=? ORDER BY b.id''',(tournament_id,)).fetchall()]
  admission_results=[dict(r) for r in c.execute('''SELECT r.model_id,m.name,r.rank,r.points,r.wins,r.draws,r.outcome,r.decided_at
    FROM tournament_admission_results r JOIN league_models m ON m.id=r.model_id
    WHERE r.parent_tournament_id=? ORDER BY r.batch_id,r.rank''',(tournament_id,)).fetchall()]
  existing_ids={int(r[0]) for r in c.execute('SELECT model_id FROM tournament_entries WHERE tournament_id=?',(tournament_id,)).fetchall()}
  attempted_ids={int(r[0]) for r in c.execute('SELECT model_id FROM tournament_admission_results WHERE parent_tournament_id=?',(tournament_id,)).fetchall()}
  candidate_rows=_roster_candidates(c,c.execute('''SELECT id,name,format,active FROM league_models
    WHERE format=? AND active=1 ORDER BY name COLLATE NOCASE''',(tournament['format'],)))
  admission_candidates=[{'model_id':int(r['id']),'name':r['name'],
                         **({'block_reason':r['block_reason']} if r.get('block_reason') else {})}
    for r in candidate_rows if int(r['id']) not in existing_ids and int(r['id']) not in attempted_ids
    and (r['version_id'] or r.get('block_reason'))
    and not is_excluded_model_identity(name=r['name'],source=r['source'],metadata=r['metadata_json'])]
  champion_row=c.execute('''SELECT p.winner_model_id,m.name FROM tournament_pairings p
    JOIN league_models m ON m.id=p.winner_model_id
    WHERE p.tournament_id=? AND p.stage='draft' AND p.status='completed'
      AND p.round_no=(SELECT MAX(round_no) FROM tournament_pairings WHERE tournament_id=? AND stage='draft')
    ORDER BY p.match_no''',(tournament_id,tournament_id)).fetchone()
  fixtures=[]
  for row in rows:
   item=dict(row)
   valid_saved=bool(item.get('saved_game_id'))
   status=item['status']
   if status=='completed' and not valid_saved: status='failed'
   live_stage=live.get('stage')
   live_active=live_stage in ('game_prepare','game_ready','game_running','move_played')
   if (not valid_saved and status=='pending' and live_active and
       live.get('tournament_id')==tournament_id and live.get('pairing_id')==item['id']):
    status='running'
   item['status']=status
   item['game_url']=f"/api/games/{item['saved_game_id']}/pgn" if valid_saved else None
   fixtures.append(item)
  league_fixtures=[x for x in fixtures if x['stage']=='league']
  draft_fixtures=[x for x in fixtures if x['stage']=='draft']
  def completed(items): return sum(1 for x in items if x['saved_game_id'] is not None)
  rounds={}
  for item in draft_fixtures:
   key=item['round_no'] if item['round_no'] is not None else 0
   rounds.setdefault(key,[]).append(item)
  bye_ids=set()
  if 0 in rounds and 1 in rounds:
   playin_ids={v for match in rounds[0] for v in (match['white_model_id'],match['black_model_id'])}
   first_round_ids={v for match in rounds[1] for v in (match['white_model_id'],match['black_model_id'])}
   bye_ids=first_round_ids-playin_ids
  bracket=[{'round_no':key,'matches':value,
    'byes':[s for s in seeds if s['model_id'] in bye_ids] if key==0 else []}
    for key,value in sorted(rounds.items())]
  league_total=len(league_fixtures); draft_total=len(draft_fixtures)
  league_done=completed(league_fixtures); draft_done=completed(draft_fixtures)
  active_pairing=next((x for x in fixtures if x['status']=='running'),None)
  if seeds: bracket_status='available'
  elif league_total and league_done==league_total: bracket_status='awaiting_bracket_generation'
  else: bracket_status='awaiting_league_completion'
  return {'tournament':dict(tournament),'standings':standings,'fixtures':fixtures,
   'roster_counts':roster_counts,
   'dispatch_queue':_queue_snapshot(c,tournament,fixtures,live),
   'bracket':bracket,'seeds':seeds,'champion':dict(champion_row) if champion_row else None,
   'bracket_status':bracket_status,'active_pairing':active_pairing,
   'live':{k:live.get(k) for k in ('stage','message','tournament_id','pairing_id','white','black','model','color','fen','moves','updated_at') if k in live},
   'progress':{'league':{'completed':league_done,'planned':league_total},
    'draft':{'completed':draft_done,'planned':draft_total},
    'total':{'completed':league_done+draft_done,'planned':league_total+draft_total}},
   'late_admission':{'initial_entrant_count':tournament['initial_entrant_count'],
    'limit':tournament['late_admission_limit'],'used':int(tournament['late_admission_used'] or 0),
    'remaining':max(0,int(tournament['late_admission_limit'] or 0)-int(tournament['late_admission_used'] or 0)),
    'batches':admission_batches,'results':admission_results,'candidates':admission_candidates}}

def _draft_qualifiers(standings,qualification_percent):
 target=max(2,math.ceil(len(standings)*qualification_percent/100))
 winners=[row for row in standings if row['wins']>0]
 non_winners=[row for row in standings if row['wins']==0]
 selected_ids={row['model_id'] for row in winners}
 for row in non_winners:
  if len(selected_ids)>=target: break
  selected_ids.add(row['model_id'])
 # Keep league standings order for seeding; every player with a win is retained
 # even when winners alone exceed the nominal percentage target.
 return [row for row in standings if row['model_id'] in selected_ids]

def _insert_draft_matches(c,tournament_id,round_no,pairs):
 for match_no,(white,black) in enumerate(pairs,1):
  existing=c.execute("SELECT leg FROM tournament_pairings WHERE tournament_id=? AND white_model_id=? AND black_model_id=?",(tournament_id,white,black)).fetchone()
  # The legacy uniqueness key includes leg; use the other leg slot for a draft rematch.
  leg=3-existing['leg'] if existing else 1
  c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,status,stage,round_no,match_no) VALUES(?,?,?,?, 'pending','draft',?,?)",
   (tournament_id,white,black,leg,round_no,match_no))

def next_draft_match(tournament_id):
 # Create each knockout round only after every match in the preceding round is complete.
 with connect() as c:
  entries=c.execute('SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?',(tournament_id,)).fetchone()[0]
  if entries<2: raise ValueError('Drabinka wymaga co najmniej dwóch zawodników')
  seeds=c.execute('SELECT model_id,seed FROM tournament_seeds WHERE tournament_id=? ORDER BY seed',(tournament_id,)).fetchall()
  if not seeds:
   total=c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='league' AND status='completed'",(tournament_id,)).fetchone()[0]
   if total != entries*(entries-1): return None
   tournament=c.execute('SELECT qualification_percent FROM tournaments WHERE id=?',(tournament_id,)).fetchone()
   standings=_league_standings(c,tournament_id)
   qualified=_draft_qualifiers(standings,tournament['qualification_percent'] if tournament else 80)
   for idx,row in enumerate(qualified,1):
    c.execute('INSERT INTO tournament_seeds(tournament_id,model_id,seed) VALUES(?,?,?)',(tournament_id,row['model_id'],idx))
   seeds=c.execute('SELECT model_id,seed FROM tournament_seeds WHERE tournament_id=? ORDER BY seed',(tournament_id,)).fetchall()
  seed_map={r['seed']:r['model_id'] for r in seeds}
  last=c.execute("SELECT MAX(round_no) FROM tournament_pairings WHERE tournament_id=? AND stage='draft'",(tournament_id,)).fetchone()[0]
  if last is None:
   n=len(seeds); size=1
   while size<n: size*=2
   playin=0 if n==size else 2*n-size
   if playin:
    lower=list(range(n-playin+1,n+1))
    pairs=[(seed_map[lower[i]],seed_map[lower[-1-i]]) for i in range(len(lower)//2)]
    _insert_draft_matches(c,tournament_id,0,pairs); last=0
   else:
    order=_seed_order(size)
    pairs=[(seed_map[order[i]],seed_map[order[i+1]]) for i in range(0,size,2)]
    _insert_draft_matches(c,tournament_id,1,pairs); last=1
  rows=c.execute("SELECT * FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND round_no=? ORDER BY match_no",(tournament_id,last)).fetchall()
  pending=next((dict(r) for r in rows if r['status']=='running'),None) or next((dict(r) for r in rows if r['status']=='pending'),None)
  if pending: return pending
  winners=[r['winner_model_id'] for r in rows]
  if not rows or any(w is None for w in winners): return None
  # A single play-in winner still advances when the rest received byes.
  if len(winners)==1 and last != 0: return None
  next_no=last+1
  existing=c.execute("SELECT 1 FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND round_no=? LIMIT 1",(tournament_id,next_no)).fetchone()
  if not existing:
   if last==0:
    n=len(seeds); size=1
    while size<n: size*=2
    byes=n-(2*n-size)
    reduced={i:seed_map[i] for i in range(1,byes+1)}
    for i,winner in enumerate(winners,byes+1): reduced[i]=winner
    bracket_size=1
    while bracket_size<len(reduced): bracket_size*=2
    order=_seed_order(bracket_size)
    pairs=[(reduced[order[i]],reduced[order[i+1]]) for i in range(0,bracket_size,2)]
   else:
    pairs=[(winners[i],winners[i+1]) for i in range(0,len(winners),2)]
   _insert_draft_matches(c,tournament_id,next_no,pairs)
  rows=c.execute("SELECT * FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND round_no=? ORDER BY match_no",(tournament_id,next_no)).fetchall()
  return next((dict(r) for r in rows if r['status']=='pending'),None)

def record_draft_result(pairing_id,result):
 with connect() as c:
  p=c.execute('''SELECT p.*,a.seed AS white_seed,b.seed AS black_seed
   FROM tournament_pairings p JOIN tournament_seeds a ON a.tournament_id=p.tournament_id AND a.model_id=p.white_model_id
   JOIN tournament_seeds b ON b.tournament_id=p.tournament_id AND b.model_id=p.black_model_id
   WHERE p.id=? AND p.stage='draft' ''',(pairing_id,)).fetchone()
  if not p: raise ValueError('Nie znaleziono meczu draft')
  if result=='1-0': winner=p['white_model_id']
  elif result=='0-1': winner=p['black_model_id']
  else:
   # A drawn knockout game is decided in favor of the higher seed (lower seed number).
   winner=p['white_model_id'] if p['white_seed']<p['black_seed'] else p['black_model_id']
  c.execute("UPDATE tournament_pairings SET status='completed',winner_model_id=? WHERE id=?",(winner,pairing_id))
  return winner

def draft_champion(tournament_id):
 with connect() as c:
  last=c.execute("SELECT MAX(round_no) FROM tournament_pairings WHERE tournament_id=? AND stage='draft'",(tournament_id,)).fetchone()[0]
  if last is None or last==0: return None
  rows=c.execute("SELECT winner_model_id,status FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND round_no=? ORDER BY match_no",(tournament_id,last)).fetchall()
  if len(rows)==1 and rows[0]['status']=='completed': return rows[0]['winner_model_id']
  return None

def elo_ratings(format='PURE_AI',k=32.0):
 with connect() as c:
  ps=c.execute('SELECT id,name FROM league_models WHERE active=1 AND format=? ORDER BY name',(format,)).fetchall(); ratings={p['id']:INITIAL_ELO for p in ps}; stats={p['id']:{'wins':0,'draws':0,'losses':0,'games':0,'score':0.0} for p in ps}
  rows=c.execute("SELECT g.white_model,g.black_model,g.result FROM games g JOIN league_models w ON w.name=g.white_model JOIN league_models b ON b.name=g.black_model WHERE w.format=? AND b.format=? AND g.white_model<>g.black_model AND g.result IN ('1-0','0-1','1/2-1/2') ORDER BY g.id",(format,format)).fetchall(); ids={p['name']:p['id'] for p in ps}
  for g in rows:
   w=ids.get(g['white_model']); b=ids.get(g['black_model'])
   if w is None or b is None: continue
   exp=1/(1+10**((ratings[b]-ratings[w])/400)); act=1.0 if g['result']=='1-0' else 0.0 if g['result']=='0-1' else .5; d=k*(act-exp); ratings[w]+=d; ratings[b]-=d
   for pid,score in ((w,act),(b,1-act)):
    s=stats[pid]; s['games']+=1; s['score']+=score
    if score==1:s['wins']+=1
    elif score==.5:s['draws']+=1
    else:s['losses']+=1
  return [dict(name=p['name'],elo=round(ratings[p['id']]),elo_change=round(ratings[p['id']]-INITIAL_ELO),**stats[p['id']],win_rate=round(100*stats[p['id']]['score']/stats[p['id']]['games'],1) if stats[p['id']]['games'] else 0.0) for p in sorted(ps,key=lambda p:ratings[p['id']],reverse=True)]


def read_model_directory(directory):
 """List GGUF files and disk usage without creating the directory.

 A missing directory is an empty store, measured on its nearest existing
 parent. An unreadable directory raises OSError instead of looking empty.
 """
 try:
  with os.scandir(directory) as entries: names=sorted(e.name for e in entries if e.name.endswith('.gguf') and e.is_file())
 except FileNotFoundError:
  return [],shutil.disk_usage(next(p for p in Path(directory).parents if p.is_dir()))
 return [{'filename':name,'size_bytes':(Path(directory)/name).stat().st_size} for name in names],shutil.disk_usage(directory)
def storage_status():
 files,u=read_model_directory(MODEL_DIR); files=[dict(f,managed_copy=True) for f in files]
 return {'free_bytes':u.free,'total_bytes':u.total,'models':files,'managed_directory':str(MODEL_DIR),'policy':'Arena odczytuje i usuwa wyłącznie własne pliki z managed-models.'}
