from admission_fixture import pin_fixture_models
import tempfile,unittest,sqlite3,json
from pathlib import Path
import league

class LeagueTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.old=league.DB; league.DB=Path(self.tmp.name)/'league.sqlite3'; league.init()
  with league.connect() as c:
   c.execute('CREATE TABLE games(id INTEGER PRIMARY KEY,white_model TEXT,black_model TEXT,result TEXT)')
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('Alpha','PURE_AI','now')")
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('Beta','PURE_AI','now')")
   c.execute("INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,source,license,license_verified,created_at) VALUES(1,'alpha-v1','alpha.gguf',? ,100,'https://example.test/alpha.gguf','Apache-2.0',1,'now')", ('a'*64,))
   c.execute("INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,source,license,license_verified,created_at) VALUES(2,'beta-v1','beta.gguf',?,100,'https://example.test/beta.gguf','Apache-2.0',1,'now')", ('b'*64,))
 def tearDown(self):
  league.DB=self.old; self.tmp.cleanup()
 def test_truncated_move_schedules_larger_budget_only_for_next_tournament(self):
  pin_fixture_models()
  first=league.create_round_robin('First budget tournament')
  first_snapshot=league.prepare_tournament_budgets(first['id'])
  self.assertEqual(first_snapshot[1],16)
  outcome=league.record_token_budget_observations(first['id'],1,'a'*64,'',{},
   [{'max_tokens':16,'completion_tokens':16,'finish_reason':'length',
     'truncated':True,'valid_move':False,'attempt':1}])
  self.assertEqual(outcome['current_max_tokens'],16)
  self.assertEqual(outcome['pending_max_tokens'],32)
  pin_fixture_models()
  second=league.create_round_robin('Second budget tournament')
  second_snapshot=league.prepare_tournament_budgets(second['id'])
  self.assertEqual(second_snapshot[1],32)
  self.assertEqual(second_snapshot[2],16)
  self.assertEqual(league.prepare_tournament_budgets(first['id'])[1],16)
  info=league.token_budget_info('a'*64,'',{})
  self.assertEqual(info['current_max_tokens'],32)
  self.assertIsNone(info['pending_max_tokens'])

 def test_repeated_low_usage_schedules_bounded_reduction_for_next_tournament(self):
  with league.connect() as c:
   c.execute("UPDATE model_versions SET metadata_json=json_patch(metadata_json,?) WHERE model_id=1",
    ('{"inference":{"thinking":true,"temperature":0,"max_tokens":512}}',))
  pin_fixture_models()
  first=league.create_round_robin('Large budget tournament')
  snapshot=league.prepare_tournament_budgets(first['id'])
  self.assertEqual(snapshot[1],512)
  observations=[{'max_tokens':512,'completion_tokens':5,'finish_reason':'stop',
                 'truncated':False,'valid_move':True,'attempt':1} for _ in range(20)]
  outcome=league.record_token_budget_observations(first['id'],1,'a'*64,'',
   {'inference':{'thinking':True,'temperature':0,'max_tokens':512}},observations)
  self.assertEqual(outcome['pending_max_tokens'],384)
  pin_fixture_models()
  second=league.create_round_robin('Reduced budget tournament')
  self.assertEqual(league.prepare_tournament_budgets(second['id'])[1],384)

 def test_high_usage_cancels_a_pending_reduction(self):
  with league.connect() as c:
   c.execute("UPDATE model_versions SET metadata_json=json_patch(metadata_json,?) WHERE model_id=1",
    ('{"inference":{"thinking":true,"temperature":0,"max_tokens":512}}',))
  pin_fixture_models()
  tournament=league.create_round_robin('Conflicting evidence')
  league.prepare_tournament_budgets(tournament['id'])
  low=[{'max_tokens':512,'completion_tokens':5,'finish_reason':'stop',
        'truncated':False,'valid_move':True,'attempt':1} for _ in range(20)]
  league.record_token_budget_observations(tournament['id'],1,'a'*64,'',
   {'inference':{'thinking':True,'temperature':0,'max_tokens':512}},low)
  self.assertEqual(league.token_budget_info('a'*64,'',
   {'inference':{'thinking':True,'temperature':0,'max_tokens':512}})['pending_max_tokens'],384)
  high=[{'max_tokens':512,'completion_tokens':5,'finish_reason':'stop',
         'truncated':False,'valid_move':True,'attempt':1},
        {'max_tokens':512,'completion_tokens':300,'finish_reason':'stop',
         'truncated':False,'valid_move':True,'attempt':2}]
  result=league.record_token_budget_observations(tournament['id'],1,'a'*64,'',
   {'inference':{'thinking':True,'temperature':0,'max_tokens':512}},high)
  self.assertIsNone(result['pending_max_tokens'])

 def test_missing_usage_or_invalid_move_does_not_adjust_budget(self):
  pin_fixture_models()
  tournament=league.create_round_robin('No evidence tournament')
  league.prepare_tournament_budgets(tournament['id'])
  outcome=league.record_token_budget_observations(tournament['id'],1,'a'*64,'',{},
   [{'max_tokens':16,'completion_tokens':None,'finish_reason':None,
     'truncated':False,'valid_move':False,'attempt':1}])
  self.assertIsNone(outcome['pending_max_tokens'])
  self.assertEqual(league.token_budget_info('a'*64,'',{})['low_usage_samples'],0)

 def test_adaptive_budget_identity_includes_base_token_budget(self):
  key_a=league.adaptive_budget_config_key('a'*64,'',{'inference':{'thinking':True,'temperature':0.2,'max_tokens':512}})
  key_b=league.adaptive_budget_config_key('a'*64,'',{'inference':{'thinking':True,'temperature':0.2,'max_tokens':1024}})
  key_c=league.adaptive_budget_config_key('a'*64,'',{'inference':{'thinking':False,'temperature':0.2,'max_tokens':512}})
  key_d=league.adaptive_budget_config_key('a'*64,'c'*64,{'inference':{'thinking':True,'temperature':0.2,'max_tokens':512}})
  self.assertNotEqual(key_a,key_b)
  self.assertNotEqual(key_a,key_c)
  self.assertNotEqual(key_a,key_d)

 def test_legacy_tournament_schema_migrates_admission_columns_safely(self):
  legacy=Path(self.tmp.name)/'legacy.sqlite3'
  with sqlite3.connect(legacy) as c:
   c.execute("CREATE TABLE tournaments(id INTEGER PRIMARY KEY,name TEXT NOT NULL,format TEXT NOT NULL DEFAULT 'PURE_AI',status TEXT NOT NULL DEFAULT 'planned',created_at TEXT NOT NULL,rules_version TEXT NOT NULL DEFAULT '1',qualification_percent INTEGER NOT NULL DEFAULT 80)")
   c.execute("INSERT INTO tournaments(name,created_at) VALUES('Legacy tournament','now')")
  league.DB=legacy
  league.init()
  with league.connect() as c:
   columns={row['name'] for row in c.execute('PRAGMA table_info(tournaments)')}
   self.assertTrue({'initial_entrant_count','late_admission_limit','late_admission_used','parent_tournament_id','admission_batch_id'}<=columns)
   tables={row['name'] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
   self.assertTrue({'tournament_admission_batches','tournament_admission_results'}<=tables)
   self.assertEqual(c.execute('SELECT status,initial_entrant_count,late_admission_used FROM tournaments WHERE id=1').fetchone()['status'],'planned')

 def test_prestart_roster_can_be_extended_without_a_fixed_limit(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Unlimited prestart')
  candidate_ids=[]
  for index in range(6):
   result=league.register_model(f'Prestart Candidate {index}',source=f'https://example.test/prestart-{index}',license='Apache-2.0',license_verified=True,
    metadata={'filename':f'prestart-{index}.gguf','sha256':format(index+1,'064x'),'size_bytes':100})
   candidate_ids.append(result['id'])
  pin_fixture_models()
  added=league.add_prestart_tournament_entries(tournament['id'],candidate_ids)
  self.assertEqual(added['added_count'],6)
  self.assertEqual(added['total_entrants'],8)
  with league.connect() as c:
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='league'",(tournament['id'],)).fetchone()[0],56)
  league.initialize_late_admission_quota(tournament['id'])
  with self.assertRaises(ValueError): league.add_prestart_tournament_entries(tournament['id'],[candidate_ids[0]])

 def test_late_admission_quota_is_frozen_from_original_roster(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Quota snapshot')
  snapshot=league.initialize_late_admission_quota(tournament['id'])
  self.assertEqual(snapshot,{'initial_entrant_count':2,'late_admission_limit':5})
  with league.connect() as c:
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('Gamma','PURE_AI','now')")
   model_id=c.execute('SELECT last_insert_rowid()').fetchone()[0]
   c.execute("INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,NULL)",(tournament['id'],model_id))
  self.assertEqual(league.initialize_late_admission_quota(tournament['id']),snapshot)

 def test_late_admission_quota_examples(self):
  for count,expected in ((6,5),(20,10),(40,20)):
   league.DB=Path(self.tmp.name)/f'quota-{count}.sqlite3'; league.init()
   with league.connect() as c:
    for model_id in range(1,count+1):
     c.execute('INSERT INTO league_models(name,format,created_at) VALUES(?,?,?)',(f'Quota Model {count}-{model_id}','PURE_AI','now'))
     new_id=c.execute('SELECT last_insert_rowid()').fetchone()[0]
     c.execute('INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,source,license,license_verified,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(new_id,f'q-{count}-{model_id}',f'q-{count}-{model_id}.gguf',format(model_id,'064x'),100,'https://example.test/q.gguf','Apache-2.0',1,'now'))
    c.execute("INSERT INTO tournaments(name,format,created_at) VALUES(?,?,?)",(f'Quota {count}','PURE_AI','now'))
    tournament_id=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) SELECT ?,id,(SELECT MAX(id) FROM model_versions WHERE model_id=league_models.id) FROM league_models',(tournament_id,))
   self.assertEqual(league.initialize_late_admission_quota(tournament_id)['late_admission_limit'],expected)

 def test_late_admission_elimination_ranks_and_appends_only_winners(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Admission parent')
  league.initialize_late_admission_quota(tournament['id'])
  candidates=[]
  for name in ('Candidate A','Candidate B','Candidate C','Candidate D','Candidate E','Candidate F'):
   result=league.register_model(name,source='https://example.test/'+name.lower().replace(' ','-'),license='Apache-2.0',license_verified=True,
    metadata={'filename':name.lower().replace(' ','-')+'.gguf','sha256':('c'*63)+str(len(candidates)),'size_bytes':100})
   candidates.append(result['id'])
  with league.connect() as c: c.execute("UPDATE tournaments SET status='stopped' WHERE id=?",(tournament['id'],))
  pin_fixture_models()
  batch=league.create_late_admission_batch(tournament['id'],candidates)
  self.assertEqual(batch['available_slots'],5)
  child_id=batch['qualification_tournament_id']
  with league.connect() as c:
   pairings=c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? AND stage='league' ORDER BY id",(child_id,)).fetchall()
   for pairing in pairings:
    # Every candidate earns exactly one win; deterministic name order breaks ties.
    winner=pairing['white_model_id']
    white=c.execute('SELECT name FROM league_models WHERE id=?',(pairing['white_model_id'],)).fetchone()['name']
    black=c.execute('SELECT name FROM league_models WHERE id=?',(pairing['black_model_id'],)).fetchone()['name']
    cur=c.execute('INSERT INTO games(white_model,black_model,result) VALUES(?,?,?)',(white,black,'1-0'))
    c.execute("UPDATE tournament_pairings SET status='completed',game_id=? WHERE id=?",(cur.lastrowid,pairing['id']))
   c.execute("UPDATE tournaments SET status='completed' WHERE id=?",(child_id,))
  finalized=league.finalize_late_admission_batch(child_id)
  self.assertEqual(finalized['qualified_count'],5)
  self.assertEqual(len(finalized['ranking']),6)
  self.assertEqual(sum(1 for row in finalized['ranking'] if row['outcome']=='capacity_exhausted'),1)
  with league.connect() as c:
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?',(tournament['id'],)).fetchone()[0],7)
   self.assertEqual(c.execute('SELECT late_admission_used FROM tournaments WHERE id=?',(tournament['id'],)).fetchone()[0],5)
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='league'",(tournament['id'],)).fetchone()[0],42)
  self.assertTrue(league.finalize_late_admission_batch(child_id)['already_finalized'])
  with self.assertRaises(ValueError): league.create_late_admission_batch(tournament['id'],candidates[:2])
  with self.assertRaises(ValueError):
   extra=[]
   for index in range(2):
    item=league.register_model(f'After limit {index}',source=f'https://example.test/after-limit-{index}',license='Apache-2.0',license_verified=True,
     metadata={'filename':f'after-limit-{index}.gguf','sha256':format(index+90,'064x'),'size_bytes':100})
    extra.append(item['id'])
   league.create_late_admission_batch(tournament['id'],extra)

 def test_elimination_does_not_fill_places_with_candidates_without_a_win(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Admission pass criterion')
  league.initialize_late_admission_quota(tournament['id'])
  candidates=[]
  for index in range(3):
   item=league.register_model(f'Pass Candidate {index}',source=f'https://example.test/pass-{index}',license='Apache-2.0',license_verified=True,
    metadata={'filename':f'pass-{index}.gguf','sha256':format(index+101,'064x'),'size_bytes':100})
   candidates.append(item['id'])
  with league.connect() as c: c.execute("UPDATE tournaments SET status='stopped' WHERE id=?",(tournament['id'],))
  pin_fixture_models()
  batch=league.create_late_admission_batch(tournament['id'],candidates)
  child_id=batch['qualification_tournament_id']
  with league.connect() as c:
   pairings=c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? AND stage='league' ORDER BY id",(child_id,)).fetchall()
   for pairing in pairings:
    if pairing['white_model_id']==candidates[0]: result='1-0'
    elif pairing['black_model_id']==candidates[0]: result='0-1'
    else: result='1/2-1/2'
    white=c.execute('SELECT name FROM league_models WHERE id=?',(pairing['white_model_id'],)).fetchone()['name']
    black=c.execute('SELECT name FROM league_models WHERE id=?',(pairing['black_model_id'],)).fetchone()['name']
    game=c.execute('INSERT INTO games(white_model,black_model,result) VALUES(?,?,?)',(white,black,result))
    c.execute("UPDATE tournament_pairings SET status='completed',game_id=? WHERE id=?",(game.lastrowid,pairing['id']))
   c.execute("UPDATE tournaments SET status='completed' WHERE id=?",(child_id,))
  finalized=league.finalize_late_admission_batch(child_id)
  self.assertEqual(finalized['qualified_model_ids'],[candidates[0]])
  self.assertEqual(finalized['qualified_count'],1)
  self.assertEqual(sum(1 for row in finalized['ranking'] if row['outcome']=='not_qualified'),2)
  with league.connect() as c:
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?',(tournament['id'],)).fetchone()[0],3)

 def test_late_admission_rejects_duplicate_and_concurrent_batches(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Admission duplicate')
  league.initialize_late_admission_quota(tournament['id'])
  candidate_ids=[]
  for index in range(2):
   result=league.register_model(f'Batch Candidate {index}',source=f'https://example.test/batch-{index}',license='Apache-2.0',license_verified=True,
    metadata={'filename':f'batch-{index}.gguf','sha256':str(index+1)*64,'size_bytes':100})
   candidate_ids.append(result['id'])
  with league.connect() as c: c.execute("UPDATE tournaments SET status='stopped' WHERE id=?",(tournament['id'],))
  with self.assertRaises(ValueError): league.create_late_admission_batch(tournament['id'],[candidate_ids[0],candidate_ids[0]])
  pin_fixture_models()
  import concurrent.futures, threading
  barrier=threading.Barrier(2)
  def create_batch():
   barrier.wait()
   try:
    league.create_late_admission_batch(tournament['id'],candidate_ids)
    return 'created'
   except ValueError:
    return 'rejected'
  with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
   outcomes=list(pool.map(lambda _:create_batch(),range(2)))
  self.assertEqual(sorted(outcomes),['created','rejected'])
  with league.connect() as c:
   child_id=c.execute('SELECT qualification_tournament_id FROM tournament_admission_batches WHERE parent_tournament_id=?',(tournament['id'],)).fetchone()[0]
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('Nested Candidate','PURE_AI','now')")
   nested_id=c.execute('SELECT last_insert_rowid()').fetchone()[0]
   c.execute("INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,source,license,license_verified,created_at) VALUES(?,?,?,?,?,?,?,?,?)",(nested_id,'nested','nested.gguf','e'*64,100,'https://example.test/nested.gguf','Apache-2.0',1,'now'))
  with self.assertRaises(ValueError): league.add_prestart_tournament_entries(child_id,[nested_id])
  with self.assertRaises(ValueError): league.create_late_admission_batch(child_id,[candidate_ids[0],nested_id])

 def test_round_robin_has_two_legs_per_pair(self):
  pin_fixture_models()
  t=league.create_round_robin('Test Cup')
  self.assertEqual(t['games_planned'],2)
  with league.connect() as c:
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_pairings').fetchone()[0],2)
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_entries').fetchone()[0],2)
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_pairings WHERE white_model_id=black_model_id').fetchone()[0],0)
   pairings=c.execute('SELECT white_model_id,black_model_id FROM tournament_pairings').fetchall()
   self.assertTrue(all(row['white_model_id'] != row['black_model_id'] for row in pairings))

 def test_ten_entrants_all_reach_draft_and_bracket_advances_to_champion(self):
  for i in range(8):
   league.register_model(f'Extra {i}',source=f'https://example.test/extra-{i}',license='Apache-2.0',
    license_verified=True,metadata={'filename':f'extra-{i}.gguf','sha256':format(i+10,'064x'),'size_bytes':100})
  pin_fixture_models()
  tournament=league.create_round_robin('Ten player championship')
  self.assertEqual(tournament['players'],10)
  self.assertEqual(tournament['games_planned'],90)
  self.assertEqual(tournament['draft_games_planned'],7)
  self.assertEqual(tournament['total_games_planned'],97)
  with league.connect() as c:
   pairings=c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? AND stage='league'",(tournament['id'],)).fetchall()
   for p in pairings:
    cur=c.execute("INSERT INTO games(white_model,black_model,result) VALUES(?,?,?)",
     (f'Model {p["white_model_id"]}',f'Model {p["black_model_id"]}','1-0'))
    c.execute("UPDATE tournament_pairings SET status='completed',game_id=? WHERE id=?",(cur.lastrowid,p['id']))
  first=league.next_draft_match(tournament['id'])
  self.assertIsNotNone(first)
  with league.connect() as c:
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_seeds WHERE tournament_id=?",(tournament['id'],)).fetchone()[0],10)
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND round_no=0",(tournament['id'],)).fetchone()[0],2)
  # Both play-in winners advance; the top six get byes into the eight-player bracket.
  current=first
  while current:
   league.record_draft_result(current['id'],'1-0')
   current=league.next_draft_match(tournament['id'])
  champion=league.draft_champion(tournament['id'])
  self.assertIsNotNone(champion)
  with league.connect() as c:
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='draft'",(tournament['id'],)).fetchone()[0],9)
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND white_model_id=black_model_id",(tournament['id'],)).fetchone()[0],0)

 def test_nine_qualifiers_get_one_play_in_and_seven_byes(self):
  for i in range(8):
   league.register_model(f'Extra {i}',source=f'https://example.test/extra-{i}',license='Apache-2.0',
    license_verified=True,metadata={'filename':f'extra-{i}.gguf','sha256':format(i+10,'064x'),'size_bytes':100})
  pin_fixture_models()
  tournament=league.create_round_robin('Nine qualifier bracket',qualification_percent=80)
  with league.connect() as c:
   pairings=c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? AND stage='league'",(tournament['id'],)).fetchall()
   for p in pairings:
    w,b=p['white_model_id'],p['black_model_id']
    # Entrants 1-9 each win; entrant 10 loses every league game.
    result='0-1' if w==10 else '1-0'
    cur=c.execute("INSERT INTO games(white_model,black_model,result) VALUES(?,?,?)",(f'Model {w}',f'Model {b}',result))
    c.execute("UPDATE tournament_pairings SET status='completed',game_id=? WHERE id=?",(cur.lastrowid,p['id']))
  first=league.next_draft_match(tournament['id'])
  self.assertIsNotNone(first)
  with league.connect() as c:
   seeds=c.execute("SELECT model_id,seed FROM tournament_seeds WHERE tournament_id=? ORDER BY seed",(tournament['id'],)).fetchall()
   play_in=c.execute("SELECT * FROM tournament_pairings WHERE tournament_id=? AND stage='draft' AND round_no=0",(tournament['id'],)).fetchall()
  self.assertEqual(len(seeds),9)
  self.assertEqual({r['model_id'] for r in seeds},{1,2,3,4,5,6,7,8,9})
  self.assertEqual(len(play_in),1)
  self.assertEqual({play_in[0]['white_model_id'],play_in[0]['black_model_id']},{8,9})
  # A drawn match advances the higher seed (lower seed number).
  higher_seed_id=next(r['model_id'] for r in seeds if r['seed']==8)
  winner=league.record_draft_result(first['id'],'1/2-1/2')
  self.assertEqual(winner,higher_seed_id)
  current=league.next_draft_match(tournament['id'])
  while current:
   league.record_draft_result(current['id'],'1-0')
   current=league.next_draft_match(tournament['id'])
  self.assertIsNotNone(league.draft_champion(tournament['id']))
  with league.connect() as c:
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND stage='draft'",(tournament['id'],)).fetchone()[0],8)

 def test_draft_qualification_keeps_all_winners_then_best_remaining(self):
  for i in range(8):
   league.register_model(f'Extra {i}',source=f'https://example.test/extra-{i}',license='Apache-2.0',
    license_verified=True,metadata={'filename':f'extra-{i}.gguf','sha256':format(i+10,'064x'),'size_bytes':100})
  pin_fixture_models()
  tournament=league.create_round_robin('Selective draft',qualification_percent=80)
  self.assertEqual(tournament['expected_qualifiers'],8)
  with league.connect() as c:
   pairings=c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? AND stage='league'",(tournament['id'],)).fetchall()
   for p in pairings:
    w,b=p['white_model_id'],p['black_model_id']
    if w<=4 and b<=4: result='1-0'
    elif w<=4: result='1-0'
    elif b<=4: result='0-1'
    else: result='1/2-1/2'
    cur=c.execute("INSERT INTO games(white_model,black_model,result) VALUES(?,?,?)",(f'Model {w}',f'Model {b}',result))
    c.execute("UPDATE tournament_pairings SET status='completed',game_id=? WHERE id=?",(cur.lastrowid,p['id']))
  first=league.next_draft_match(tournament['id'])
  self.assertIsNotNone(first)
  with league.connect() as c:
   qualified={r['model_id'] for r in c.execute("SELECT model_id FROM tournament_seeds WHERE tournament_id=?",(tournament['id'],))}
  self.assertEqual(qualified,{1,2,3,4,5,6,7,8})
  self.assertEqual(len(qualified),8)

 def test_draft_qualification_percent_must_be_between_75_and_90(self):
  for invalid in (74,91,True,80.0):
   with self.assertRaises(ValueError):
    league.create_round_robin('Invalid qualification',qualification_percent=invalid)

 def test_catalogued_models_are_tournament_eligible_without_local_gguf(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Remote cache test')
  with league.connect() as c:
   rows=c.execute('''SELECT v.status,v.managed_copy,v.filename,v.sha256,v.size_bytes
     FROM tournament_entries e JOIN model_versions v ON v.id=e.version_id
     WHERE e.tournament_id=? ORDER BY e.model_id''',(tournament['id'],)).fetchall()
  self.assertEqual(len(rows),2)
  self.assertTrue(all(r['status']=='catalogued' and r['managed_copy']==0 for r in rows))
  self.assertTrue(all(r['filename'] and r['sha256'] and r['size_bytes'] for r in rows))

 def test_registration_stores_remote_manifest_without_downloading_file(self):
  result=league.register_model('Remote GGUF',source='https://huggingface.co/example/model',
   license='Apache-2.0',license_verified=True,
   metadata={'filename':'remote.gguf','sha256':'c'*64,'size_bytes':12345})
  version=result['versions'][0]
  self.assertEqual(version['status'],'catalogued')
  self.assertEqual(version['managed_copy'],0)
  self.assertEqual((version['filename'],version['sha256'],version['size_bytes']),('remote.gguf','c'*64,12345))

 def test_registration_rejects_incomplete_remote_manifest(self):
  with self.assertRaises(ValueError):
   league.register_model('Incomplete GGUF',source='https://huggingface.co/example/model',
    license='Apache-2.0',metadata={'filename':'only-name.gguf'})
 def test_duplicate_upstream_filename_gets_content_specific_cache_name(self):
  first=league.register_model('Remote One',source='https://huggingface.co/example/one',license='Apache-2.0',
   metadata={'filename':'model.gguf','sha256':'1'*64,'size_bytes':100},license_verified=True)
  second=league.register_model('Remote Two',source='https://huggingface.co/example/two',license='Apache-2.0',
   metadata={'filename':'model.gguf','sha256':'2'*64,'size_bytes':200},license_verified=True)
  a=first['versions'][0]; b=second['versions'][0]
  self.assertEqual(a['filename'],'model.gguf')
  self.assertEqual(b['filename'],'model-'+'2'*16+'.gguf')
  import json
  self.assertEqual(json.loads(b['metadata_json'])['source_path'],'model.gguf')
 def test_elo_starts_at_1200_without_games(self):
  rows=league.elo_ratings()
  self.assertEqual({x['name']:x['elo'] for x in rows},{'Alpha':1200,'Beta':1200})
 def test_formats_are_separate(self):
  with league.connect() as c:
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('Engine','AI_ENGINE','now')")
  self.assertEqual(len(league.elo_ratings('AI_ENGINE')),1)
 def test_self_play_is_excluded_from_elo_and_comparison_stats(self):
  with league.connect() as c:
   c.execute("INSERT INTO games(white_model,black_model,result) VALUES('Alpha','Alpha','1-0')")
  rows={x['name']:x for x in league.elo_ratings()}
  for name in ('Alpha','Beta'):
   self.assertEqual(rows[name]['elo'],1200)
   self.assertEqual(rows[name]['games'],0)
   self.assertEqual((rows[name]['wins'],rows[name]['draws'],rows[name]['losses']),(0,0,0))

 def test_self_play_does_not_distort_a_real_model_match(self):
  with league.connect() as c:
   c.execute("INSERT INTO games(white_model,black_model,result) VALUES('Alpha','Alpha','1-0')")
   c.execute("INSERT INTO games(white_model,black_model,result) VALUES('Alpha','Beta','1-0')")
  rows={x['name']:x for x in league.elo_ratings()}
  self.assertEqual((rows['Alpha']['elo'],rows['Beta']['elo']),(1216,1184))
  self.assertEqual((rows['Alpha']['games'],rows['Beta']['games']),(1,1))
  self.assertEqual((rows['Alpha']['wins'],rows['Beta']['losses']),(1,1))
  self.assertEqual((rows['Alpha']['elo_change'],rows['Beta']['elo_change']),(16,-16))

 def test_elo_changes_after_a_decisive_game(self):
  with league.connect() as c:
   c.execute("INSERT INTO games(white_model,black_model,result) VALUES('Alpha','Beta','1-0')")
  rows={x['name']:x for x in league.elo_ratings()}
  self.assertEqual(rows['Alpha']['elo'],1216)
  self.assertEqual(rows['Beta']['elo'],1184)
  self.assertEqual((rows['Alpha']['wins'],rows['Beta']['losses']),(1,1))
 def test_model_file_is_hashed_but_not_auto_approved(self):
  old=league.MODEL_DIR
  try:
   league.MODEL_DIR=Path(self.tmp.name)/'managed-models'; league.MODEL_DIR.mkdir()
   (league.MODEL_DIR/'gamma.gguf').write_bytes(b'GGUF test bytes')
   result=league.register_model('Gamma','gamma.gguf',source='test source',license='test license')
   version=result['versions'][0]
   self.assertEqual(version['size_bytes'],15)
   self.assertEqual(len(version['sha256']),64)
   self.assertEqual(version['license_verified'],0)
  finally: league.MODEL_DIR=old
 def test_unverified_license_is_not_approved(self):
  with league.connect() as c:
   cols={r[1] for r in c.execute('PRAGMA table_info(model_versions)')}
  self.assertIn('license_verified',cols)
  with league.connect() as c:
   c.execute("INSERT INTO model_versions(model_id,version_key,license,created_at) VALUES(1,'test-sha','UNVERIFIED','now')")
   v=c.execute("SELECT license_verified FROM model_versions WHERE version_key='test-sha'").fetchone()[0]
  self.assertEqual(v,0)
 def test_registration_cannot_approve_unknown_license(self):
  for license_name in ('unknown','nieustalona','n/a','unverified',''):
   with self.subTest(license=license_name):
    with self.assertRaises(ValueError):
     league.register_model('Blocked '+(license_name or 'empty'),source='https://huggingface.co/example/model',license=license_name,license_verified=True)
 def test_registration_cannot_approve_without_https_source(self):
  with self.assertRaises(ValueError):
   league.register_model('Blocked Source',source='http://example.test/model',license='Apache-2.0',license_verified=True)
 def test_target_solo_and_target_with_draft_are_distinct_competitors(self):
  paired=league.register_model('Alpha target + MTP',source='https://huggingface.co/example/alpha',license='Apache-2.0',license_verified=True,
   metadata={'filename':'alpha-pair.gguf','sha256':'a'*64,'size_bytes':100,
    'draft_model':{'filename':'alpha-draft.gguf','sha256':'c'*64,'size_bytes':25,
     'download_url':'https://huggingface.co/example/alpha/resolve/main/alpha-draft.gguf','source_path':'alpha-draft.gguf'}})
  pin_fixture_models()
  tournament=league.create_round_robin('Target variants')
  with league.connect() as c:
   entries=c.execute('''SELECT m.name,v.sha256,v.draft_sha256 FROM tournament_entries e
    JOIN league_models m ON m.id=e.model_id JOIN model_versions v ON v.id=e.version_id
    WHERE e.tournament_id=? ORDER BY m.name''',(tournament['id'],)).fetchall()
  self.assertEqual(len(entries),3)
  configs={(r['sha256'],r['draft_sha256'] or '') for r in entries}
  self.assertIn(('a'*64,''),configs)
  self.assertIn(('a'*64,'c'*64),configs)
  self.assertTrue(any(r['name']=='Alpha target + MTP' for r in entries))
  self.assertEqual(paired['versions'][0]['draft_filename'],'alpha-draft.gguf')

 def test_every_active_registry_entry_is_enrolled_including_duplicate_configurations(self):
  league.register_model('Alpha thinking ON',source='https://example.test/alpha',license='Apache-2.0',
   license_verified=True,metadata={'filename':'alpha-on.gguf','sha256':'a'*64,'size_bytes':100,
                                   'inference':{'thinking':True}})
  # Every active registry model is enrolled, even if two registry rows share a configuration.
  league.register_model('Alpha thinking ON duplicate',source='https://example.test/alpha',license='Apache-2.0',
   license_verified=True,metadata={'filename':'alpha-on-duplicate.gguf','sha256':'a'*64,'size_bytes':100,
                                   'inference':{'thinking':True}})
  pin_fixture_models()
  tournament=league.create_round_robin('Thinking variants')
  self.assertEqual(tournament['players'],4)
  self.assertEqual(tournament['games_planned'],12)
  with league.connect() as c:
   rows=c.execute('''SELECT m.name,json_extract(v.metadata_json,'$.inference.thinking') AS thinking
    FROM tournament_entries e JOIN league_models m ON m.id=e.model_id
    JOIN model_versions v ON v.id=e.version_id WHERE e.tournament_id=?''',(tournament['id'],)).fetchall()
   pairings=c.execute('SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND white_model_id=black_model_id',(tournament['id'],)).fetchone()[0]
  self.assertEqual({(r['name'],bool(r['thinking'])) for r in rows if r['name'].startswith('Alpha')},
                   {('Alpha',False),('Alpha thinking ON',True),('Alpha thinking ON duplicate',True)})
  self.assertEqual(pairings,0)

 def test_inference_config_rejects_non_boolean_thinking(self):
  with self.assertRaisesRegex(ValueError,'true albo false'):
   league.register_model('Bad thinking',metadata={'inference':{'thinking':'yes'}})

 def test_inference_config_defaults_and_validates_generation_parameters(self):
  self.assertEqual(league.normalize_inference_config({}),{'thinking':False,'temperature':0.0,'max_tokens':16})
  self.assertEqual(league.normalize_inference_config({'inference':{'thinking':True}}),
                   {'thinking':True,'temperature':0.0,'max_tokens':512})
  for invalid in ({'temperature':2.1},{'temperature':True},{'max_tokens':0},{'max_tokens':8193},{'max_tokens':2.5}):
   with self.assertRaises(ValueError):
    league.register_model('Bad config '+str(invalid),metadata={'inference':invalid})

 def test_identical_weights_under_different_registry_ids_are_still_enrolled(self):
  with league.connect() as c:
   c.execute("UPDATE model_versions SET sha256=? WHERE model_id=2", ('a'*64,))
  pin_fixture_models()
  tournament=league.create_round_robin('Duplicate weights remain visible')
  self.assertEqual(tournament['players'],2)
  with league.connect() as c:
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?',(tournament['id'],)).fetchone()[0],2)
   self.assertEqual(c.execute('SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND white_model_id=black_model_id',(tournament['id'],)).fetchone()[0],0)

 def test_excluded_manifest_models_cannot_be_registered_even_with_license_approval(self):
  for repo in ('JonathanColetti/Qwen3.8-27B-Uncensored-GGUF',
               'mradermacher/JonathanColetti-Qwen3.8-27B-Uncensored-GGUF'):
   with self.subTest(repo=repo), self.assertRaisesRegex(ValueError,'Issue #71'):
    league.register_model('Excluded '+repo,source='https://huggingface.co/'+repo,
     license='Apache-2.0',license_verified=True,metadata={'repo_id':repo})

 def test_excluded_manifest_models_never_enter_new_tournaments(self):
  for idx,repo in enumerate(('JonathanColetti/Qwen3.8-27B-Uncensored-GGUF',
                             'mradermacher/JonathanColetti-Qwen3.8-27B-Uncensored-GGUF'),3):
   with league.connect() as c:
    c.execute('INSERT INTO league_models(id,name,format,created_at) VALUES(?,?,?,?)',
              (idx,repo,'PURE_AI','now'))
    c.execute('INSERT INTO model_versions(model_id,version_key,source,license,license_verified,metadata_json,created_at) VALUES(?,?,?,?,?,?,?)',
              (idx,'excluded-'+str(idx),'https://huggingface.co/'+repo,'Apache-2.0',1,
               json.dumps({'repo_id':repo,'revision':'a'*40,'download_url':'https://huggingface.co/'+repo+'/resolve/'+'a'*40+'/model.gguf','filename':'model.gguf','sha256':'a'*64,'size_bytes':100}),'now'))
  tournament=league.create_round_robin('Excluded catalog entries')
  self.assertEqual(tournament['players'],2)
  with league.connect() as c:
   entrants={r[0] for r in c.execute('SELECT model_id FROM tournament_entries WHERE tournament_id=?',(tournament['id'],))}
  self.assertEqual(entrants,{1,2})

 def test_existing_tournament_entry_for_excluded_model_is_not_runnable_or_downloadable(self):
  with league.connect() as c:
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('JonathanColetti/Qwen3.8-27B-Uncensored-GGUF','PURE_AI','now')")
   c.execute("INSERT INTO model_versions(model_id,version_key,source,license,license_verified,metadata_json,created_at) VALUES(3,'excluded','https://huggingface.co/JonathanColetti/Qwen3.8-27B-Uncensored-GGUF','Apache-2.0',1,?,'now')",
             (json.dumps({'repo_id':'JonathanColetti/Qwen3.8-27B-Uncensored-GGUF'}),))
  tournament=league.create_round_robin('Legacy tournament')
  with league.connect() as c:
   c.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,?)',(tournament['id'],3,3))
  entry=next(x for x in league.tournament_entry_status(tournament['id']) if x['model_id']==3)
  self.assertFalse(entry['tournament_entrant'])
  self.assertFalse(entry['download_on_demand'])
  self.assertFalse(entry['ready'])
  self.assertTrue(any('Issue #71' in reason for reason in entry['blockers']))

 def test_tournament_entry_status_exposes_version_license_and_legacy_repo_key(self):
  with league.connect() as c:
   c.execute("UPDATE model_versions SET metadata_json=json_patch(metadata_json,?) WHERE model_id=1", (
    json.dumps({'repo':'Qwen/Qwen2.5-0.5B-Instruct-GGUF','revision':'a'*40}),))
  pin_fixture_models()
  tournament=league.create_round_robin('Version metadata exposure')
  alpha=next(x for x in league.tournament_entry_status(tournament['id']) if x['model_id']==1)
  self.assertEqual(alpha['license'],'Apache-2.0')
  self.assertEqual(alpha['repo_id'],'Qwen/Qwen2.5-0.5B-Instruct-GGUF')
  self.assertEqual(alpha['revision'],'a'*40)

 def test_required_model_versions_follow_pending_and_resumable_pairings(self):
  league.register_model('Gamma',source='https://example.test/gamma.gguf',
   license='Apache-2.0',license_verified=True,
   metadata={'filename':'gamma.gguf','sha256':'c'*64,'size_bytes':100})
  pin_fixture_models()
  tournament=league.create_round_robin('Model cache lifecycle')
  with league.connect() as c:
   c.execute("UPDATE tournament_pairings SET status='completed' WHERE tournament_id=? AND (white_model_id=3 OR black_model_id=3)",(tournament['id'],))
  self.assertEqual(league.tournament_required_version_ids(tournament['id']),{1,2})
  with league.connect() as c:
   c.execute("UPDATE tournament_pairings SET status='running' WHERE tournament_id=? AND id=(SELECT id FROM tournament_pairings WHERE tournament_id=? AND status='pending' LIMIT 1)",(tournament['id'],tournament['id']))
  self.assertEqual(league.tournament_required_version_ids(tournament['id']),{1,2})

 def test_single_player_tournament_rejected(self):
  with league.connect() as c: c.execute("UPDATE league_models SET active=0 WHERE name='Beta'")
  with self.assertRaises(ValueError): league.create_round_robin('Invalid')
 def test_unverified_model_remains_an_entrant_but_is_blocked_at_preflight(self):
  with league.connect() as c: c.execute("UPDATE model_versions SET license_verified=0 WHERE model_id=2")
  tournament=league.create_round_robin('Unverified license entrant')
  self.assertEqual(tournament['players'],2)
  entries=league.tournament_entry_status(tournament['id'])
  beta=next(entry for entry in entries if entry['name']=='Beta')
  self.assertTrue(beta['tournament_entrant'])
  self.assertFalse(beta['license_verified'])
  self.assertIn('licencja niezatwierdzona',beta['blockers'])

 def test_missing_local_gguf_is_not_a_start_blocker_and_is_downloaded_on_demand(self):
  pin_fixture_models()
  tournament=league.create_round_robin('Lazy download')
  entries=league.tournament_entry_status(tournament['id'])
  self.assertEqual(len(entries),2)
  self.assertTrue(all(entry['ready'] for entry in entries))
  self.assertTrue(all(entry['download_on_demand'] for entry in entries))
  self.assertTrue(all(not entry['local_file_available'] for entry in entries))
  self.assertTrue(all(not entry['local_file_required_before_start'] for entry in entries))

 def test_active_registry_model_without_any_version_is_still_enrolled(self):
  with league.connect() as c:
   c.execute("INSERT INTO league_models(name,format,created_at) VALUES('No manifest','PURE_AI','now')")
  pin_fixture_models()
  tournament=league.create_round_robin('Includes unmanifested registry entry')
  self.assertEqual(tournament['players'],3)
  self.assertEqual(tournament['games_planned'],6)
  entries=league.tournament_entry_status(tournament['id'])
  missing=next(entry for entry in entries if entry['name']=='No manifest')
  self.assertTrue(missing['tournament_entrant'])
  self.assertFalse(missing['manifest_ready'])
  self.assertIn('brak wersji modelu',missing['blockers'])
 def test_read_only_tournament_view_counts_only_linked_saved_results(self):
  with league.connect() as c:
   c.execute('ALTER TABLE games ADD COLUMN tournament_id INTEGER')
   c.execute('ALTER TABLE games ADD COLUMN pairing_id INTEGER')
   c.execute('ALTER TABLE games ADD COLUMN ended_at TEXT')
   c.execute('ALTER TABLE games ADD COLUMN move_count INTEGER')
  pin_fixture_models()
  tournament=league.create_round_robin('Read-only tournament view')
  with league.connect() as c:
   pairings=c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? ORDER BY id",(tournament['id'],)).fetchall()
   first,second=pairings
   cur=c.execute("INSERT INTO games(white_model,black_model,result,tournament_id,pairing_id,ended_at,move_count) VALUES(?,?,?,?,?,?,?)",
    ('Alpha','Beta','1-0',tournament['id'],first['id'],'2026-11-14T12:00:00Z',24))
   c.execute("UPDATE tournament_pairings SET status='completed',game_id=? WHERE id=?",(cur.lastrowid,first['id']))
   # The game row points to another pairing and must not be counted.
   orphan=c.execute("INSERT INTO games(white_model,black_model,result,tournament_id,pairing_id) VALUES(?,?,?,?,?)",
    ('Beta','Alpha','0-1',tournament['id'],999999))
   c.execute("UPDATE tournament_pairings SET game_id=? WHERE id=?",(orphan.lastrowid,second['id']))
  view=league.tournament_view(tournament['id'],{'tournament_id':tournament['id'],'pairing_id':second['id'],'stage':'game_running'})
  self.assertEqual(len(view['standings']),2)
  alpha=next(row for row in view['standings'] if row['name']=='Alpha')
  beta=next(row for row in view['standings'] if row['name']=='Beta')
  self.assertEqual((alpha['points'],alpha['played'],alpha['wins'],alpha['draws'],alpha['losses']),(3,1,1,0,0))
  self.assertEqual((beta['points'],beta['played'],beta['wins'],beta['draws'],beta['losses']),(0,1,0,0,1))
  self.assertEqual(view['progress']['league'],{'completed':1,'planned':2})
  self.assertEqual(view['fixtures'][1]['status'],'running')
  self.assertIsNone(view['fixtures'][1]['saved_game_id'])
  with league.connect() as c:
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_seeds WHERE tournament_id=?",(tournament['id'],)).fetchone()[0],0)
   self.assertEqual(c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=?",(tournament['id'],)).fetchone()[0],2)

 def test_tournament_roster_counts_are_unique_and_follow_bracket_eliminations(self):
  with league.connect() as c:
   c.executemany("INSERT INTO league_models(name,format,created_at) VALUES(?,?,?)",
    [(name,'PURE_AI','now') for name in ('Gamma','Delta')])
   c.execute("INSERT INTO tournaments(name,format,status,created_at,rules_version) VALUES('Roster counters','PURE_AI','running','now','2')")
   tournament_id=c.execute('SELECT last_insert_rowid()').fetchone()[0]
   c.executemany('INSERT INTO tournament_entries(tournament_id,model_id) VALUES(?,?)',
    [(tournament_id,model_id) for model_id in (1,2,3,4)])
   c.executemany('INSERT INTO tournament_seeds(tournament_id,model_id,seed) VALUES(?,?,?)',
    [(tournament_id,model_id,seed) for seed,model_id in enumerate((1,2,3),1)])
  with league.connect() as c:
   before=league.tournament_roster_counts(c,tournament_id)
  self.assertEqual(before,{'eliminated':1,'remaining':3,'total':4})
  with league.connect() as c:
   c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,status,stage,round_no,match_no,winner_model_id) VALUES(?,?,?,1,'completed','draft',1,1,?)",
    (tournament_id,1,3,1))
  with league.connect() as c:
   after=league.tournament_roster_counts(c,tournament_id)
   repeated=league.tournament_roster_counts(c,tournament_id)
  self.assertEqual(after,{'eliminated':2,'remaining':2,'total':4})
  self.assertEqual(repeated,after)
  with league.connect() as c:
   c.execute("UPDATE tournaments SET status='stopped' WHERE id=?",(tournament_id,))
   stopped=league.tournament_roster_counts(c,tournament_id)
   c.execute("UPDATE tournaments SET status='running' WHERE id=?",(tournament_id,))
   resumed=league.tournament_roster_counts(c,tournament_id)
  self.assertEqual(stopped,after)
  self.assertEqual(resumed,after)


if __name__=='__main__': unittest.main(verbosity=2)


def test_dispatch_queue_prioritizes_checkpoint_and_shows_no_inferred_worker(tmp_path, monkeypatch):
    import server
    import tournament_checkpoint

    db = tmp_path / 'queue.sqlite3'
    monkeypatch.setattr(league, 'DB', db)
    monkeypatch.setattr(league, 'MODEL_DIR', tmp_path)
    monkeypatch.setattr(server, 'DB', db)
    league.init()
    tournament_checkpoint.ensure_schema(db)
    with league.connect() as c:
        c.execute('CREATE TABLE games(id INTEGER PRIMARY KEY, tournament_id INTEGER, pairing_id INTEGER, result TEXT, ended_at TEXT, move_count INTEGER)')
        c.executemany('INSERT INTO league_models(id,name,created_at) VALUES(?,?,?)', [(1,'White','now'),(2,'Black','now')])
        c.executemany("""INSERT INTO model_versions(id,model_id,version_key,filename,sha256,size_bytes,
            source,status,license_verified,managed_copy,created_at) VALUES(?,?,?,?,?,100,?,'downloaded',1,1,'now')""",
            [(1,1,'v1','white.gguf','a'*64,'https://example.test/white.gguf'),
             (2,2,'v1','black.gguf','b'*64,'https://example.test/black.gguf')])
    (tmp_path/'white.gguf').write_bytes(b'x'*100)
    pin_fixture_models()
    tournament_id = league.create_round_robin('Dispatch queue')['id']
    with league.connect() as c:
        c.execute("UPDATE tournaments SET status='stopped' WHERE id=?", (tournament_id,))
        pair_ids = [r[0] for r in c.execute('SELECT id FROM tournament_pairings ORDER BY id')]
    tournament_checkpoint.save(db,tournament_id,{
        'schema_version': tournament_checkpoint.SCHEMA_VERSION,'tournament_id': tournament_id,
        'pairing': {'id': pair_ids[1]},
    })

    queue = league.tournament_view(tournament_id)['dispatch_queue']
    assert queue['state'] == 'paused'
    assert [p['pairing_id'] for p in queue['pairings']] == pair_ids[::-1]
    assert [p['position'] for p in queue['pairings']] == [1,2]
    assert queue['pairings'][0]['source'] == 'checkpoint'
    assert queue['pairings'][0]['executor'] is None
    assert queue['worker_eligibility'] is None
    assert queue['pairings'][1]['white_model']['cache'] == 'available'
    assert queue['pairings'][1]['black_model']['download_on_demand']
    assert server._select_tournament_pairing(tournament_id, True)[0]['id'] == pair_ids[1]

    with league.connect() as c:
        c.execute("UPDATE tournament_checkpoints SET sha256='corrupted'")
    queue = league.tournament_view(tournament_id)['dispatch_queue']
    assert queue['state'] == 'blocked'
    assert queue['pairings'] == []
    assert 'uszkodzony' in queue['blocker']
