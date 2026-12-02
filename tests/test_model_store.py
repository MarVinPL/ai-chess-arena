import hashlib, tempfile, unittest, io, json
from pathlib import Path
from unittest.mock import patch
import league, model_store, server

class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.old_db=league.DB; self.old_dir=model_store.MANAGED_DIR
        league.DB=Path(self.tmp.name)/'db.sqlite3'; league.init()
        model_store.MANAGED_DIR=Path(self.tmp.name)/'managed'
        with league.connect() as c:
            c.execute("INSERT INTO league_models(name,format,created_at) VALUES('Test','PURE_AI','now')")
            c.execute("INSERT INTO model_versions(model_id,version_key,source,license,license_verified,created_at) VALUES(1,'v1','https://example.test/model.gguf','MIT',1,'now')")
    def tearDown(self):
        league.DB=self.old_db; model_store.MANAGED_DIR=self.old_dir; self.tmp.cleanup()
    def test_requires_explicit_license(self):
        with self.assertRaises(ValueError): model_store.download_version(1,'https://example.test/a.gguf','a.gguf','0'*64,10,False)
    def test_rejects_http_and_bad_filename(self):
        with self.assertRaises(ValueError): model_store.download_version(1,'http://example.test/a.gguf','a.gguf','0'*64,10,True)
        with self.assertRaises(ValueError): model_store.download_version(1,'https://example.test/a.gguf','../a.gguf','0'*64,10,True)
    def test_rejects_unpinned_hash(self):
        with self.assertRaises(ValueError): model_store.download_version(1,'https://example.test/a.gguf','a.gguf','bad',10,True)
    def test_excluded_model_cannot_be_downloaded_even_if_license_flag_is_set(self):
        repo='JonathanColetti/Qwen3.8-27B-Uncensored-GGUF'
        with league.connect() as c:
            c.execute("INSERT INTO league_models(name,format,created_at) VALUES(?,?,?)", (repo,'PURE_AI','now'))
            c.execute("INSERT INTO model_versions(model_id,version_key,source,license,license_verified,metadata_json,created_at) VALUES(?,?,?,?,?,?,?)",
                      (2,'excluded','https://huggingface.co/'+repo,'Apache-2.0',1,'{}','now'))
        with self.assertRaisesRegex(ValueError,'Issue #71'):
            model_store.download_version(2,'https://huggingface.co/'+repo+'/resolve/'+'a'*40+'/model.gguf',
                                         'model.gguf','a'*64,100,True)

    def test_download_success_verifies_hash_and_marks_managed(self):
        payload, digest, url, Response = self._pinned_download()
        with patch.object(model_store.urllib.request,'urlopen',return_value=Response(payload)):
            result=model_store.download_version(1,url,'test.gguf',digest,len(payload),True)
        self.assertEqual(result['sha256'],digest)
        self.assertTrue(result['managed_copy'])
        self.assertEqual((model_store.MANAGED_DIR/'test.gguf').read_bytes(),payload)
        with league.connect() as c:
            row=c.execute('SELECT filename,status,managed_copy,sha256 FROM model_versions WHERE id=1').fetchone()
        self.assertEqual((row['filename'],row['status'],row['managed_copy'],row['sha256']),('test.gguf','downloaded',1,digest))

    def test_download_bad_hash_removes_partial_file(self):
        payload=b'bad-hash-payload'
        class Response:
            def __init__(self): self.stream=io.BytesIO(payload)
            def __enter__(self): return self
            def __exit__(self,*args): self.stream.close()
            def geturl(self): return 'https://example.test/model.gguf'
            def read(self,n=-1): return self.stream.read(n)
        with patch.object(model_store.urllib.request,'urlopen',return_value=Response()):
            with self.assertRaises(ValueError): model_store.download_version(1,'https://example.test/model.gguf','bad.gguf','0'*64,len(payload),True)
        self.assertFalse((model_store.MANAGED_DIR/'bad.gguf.part').exists())
        self.assertFalse((model_store.MANAGED_DIR/'bad.gguf').exists())
    def _pinned_download(self):
        payload = b'GGUF-pinned-payload'
        digest = hashlib.sha256(payload).hexdigest()
        repo, revision, source_path = 'owner/model', 'a' * 40, 'files/model.gguf'
        source = f'https://huggingface.co/{repo}'
        url = f'{source}/resolve/{revision}/{source_path}'
        snapshot = json.dumps({
            'model_id': 1, 'repo_id': repo, 'revision': revision,
            'status': 'eligible', 'admission_scope': ['PURE_AI'], 'license': 'MIT',
            'artifact_pin': {'version_id': 1, 'source_path': source_path,
                             'sha256': digest, 'size_bytes': len(payload)},
        })
        metadata = json.dumps({'repo_id': repo, 'revision': revision,
                               'source_path': source_path, 'download_url': url})
        with league.connect() as c:
            c.execute("UPDATE model_versions SET source=?,sha256=?,size_bytes=?,metadata_json=? WHERE id=1",
                      (source, digest, len(payload), metadata))
            c.execute("""INSERT INTO model_admission_decisions
                (model_id,status,actor,decided_at,repo_id,revision,snapshot_json)
                VALUES(1,'admitted','arena','now',?,?,?)""", (repo, revision, snapshot))
            c.execute("""INSERT INTO model_admission_history
                (model_id,event,actor,occurred_at,repo_id,revision,snapshot_json)
                VALUES(1,'admitted','arena','now',?,?,?)""", (repo, revision, snapshot))
        class Response(io.BytesIO):
            def geturl(self):
                return url
        return payload, digest, url, Response

    def test_pinned_size_mismatch_refuses_transfer(self):
        payload, digest, url, _ = self._pinned_download()
        with patch.object(model_store.urllib.request, 'urlopen') as request:
            with self.assertRaisesRegex(ValueError, 'zatwierdzonemu artefaktowi'):
                model_store.download_version(1, url, 'cache.gguf', digest, len(payload) + 1, True)
        request.assert_not_called()

    def test_pinned_download_updates_local_copy_only(self):
        payload, digest, url, response = self._pinned_download()
        with patch.object(model_store.urllib.request, 'urlopen', return_value=response(payload)):
            result = model_store.download_version(1, url, 'cache.gguf', digest, len(payload), True)
        self.assertEqual(result['size_bytes'], len(payload))
        self.assertEqual((model_store.MANAGED_DIR / 'cache.gguf').read_bytes(), payload)
        with league.connect() as c:
            row = c.execute("SELECT filename,sha256,size_bytes,metadata_json FROM model_versions").fetchone()
            self.assertEqual(tuple(row)[:3], ('cache.gguf', digest, len(payload)))
            self.assertEqual(json.loads(row['metadata_json'])['source_path'], 'files/model.gguf')

    def test_pinned_download_rejects_actual_size_mismatch(self):
        payload, digest, url, response = self._pinned_download()
        for body in (payload[:-1], payload + b'x'):
            with self.subTest(size=len(body)):
                with patch.object(model_store.urllib.request, 'urlopen', return_value=response(body)):
                    with self.assertRaisesRegex(ValueError, 'rozmiar|Rozmiar'):
                        model_store.download_version(1, url, 'cache.gguf', digest, len(payload), True)
                self.assertEqual(list(model_store.MANAGED_DIR.iterdir()), [])

    def test_revocation_while_downloading_blocks_publish(self):
        payload, digest, url, response = self._pinned_download()

        def revoke(received, total):
            if received == total:
                with league.connect() as c:
                    c.execute("UPDATE model_admission_decisions SET status='revoked' WHERE model_id=1")

        with patch.object(model_store.urllib.request, 'urlopen', return_value=response(payload)):
            with self.assertRaises(ValueError):
                model_store.download_version(1, url, 'cache.gguf', digest, len(payload), True,
                                             on_progress=revoke)
        self.assertEqual(list(model_store.MANAGED_DIR.iterdir()), [])
        with league.connect() as c:
            self.assertEqual(c.execute('SELECT managed_copy FROM model_versions').fetchone()[0], 0)

    def test_revocation_prevents_reuse_of_verified_managed_gguf(self):
        payload, digest, url, response = self._pinned_download()
        with patch.object(model_store.urllib.request, 'urlopen', return_value=response(payload)):
            model_store.download_version(1, url, 'cache.gguf', digest, len(payload), True)
        self.assertEqual(server._ensure_version_file(1), str(model_store.MANAGED_DIR / 'cache.gguf'))

        def revoke(stage, _message, **_details):
            if stage == 'model_verifying':
                with league.connect() as c:
                    c.execute("UPDATE model_admission_decisions SET status='revoked' WHERE model_id=1")

        with self.assertRaises(ValueError):
            server._ensure_version_file(1, on_status=revoke)
        self.assertTrue((model_store.MANAGED_DIR / 'cache.gguf').is_file())

    def test_decision_cannot_drop_an_existing_exact_pin(self):
        payload, digest, url, _ = self._pinned_download()
        with league.connect() as c:
            c.execute("""UPDATE model_admission_decisions
                SET snapshot_json=json_remove(snapshot_json, '$.artifact_pin') WHERE model_id=1""")
        with patch.object(model_store.urllib.request, 'urlopen') as request:
            with self.assertRaisesRegex(ValueError, 'Brak aktualnego dokładnego przypięcia'):
                model_store.download_version(1, url, 'cache.gguf', digest, len(payload), True)
        request.assert_not_called()

    def test_model_lifecycle_lock_is_reentrant(self):
        with model_store.MODEL_LIFECYCLE_LOCK:
            self.assertTrue(model_store.MODEL_LIFECYCLE_LOCK.acquire(blocking=False))
            model_store.MODEL_LIFECYCLE_LOCK.release()

    def test_cleanup_lifecycle_lock_is_reentrant_for_tournament_worker(self):
        lock = model_store.MODEL_LIFECYCLE_LOCK
        with lock:
            self.assertTrue(lock.acquire(blocking=False))
            lock.release()

    def test_cleanup_refuses_unmanaged_version(self):
        with self.assertRaises(PermissionError): model_store.cleanup_version(1)
    def test_cleanup_preserves_pinned_manifest_for_next_game(self):
        model_store.MANAGED_DIR.mkdir()
        q=model_store.MANAGED_DIR/'repeat.gguf'; q.write_bytes(b'GGUF test')
        with league.connect() as c:
            c.execute("UPDATE model_versions SET filename='repeat.gguf',sha256=?,size_bytes=?,status='downloaded',managed_copy=1 WHERE id=1",
                      (hashlib.sha256(b'GGUF test').hexdigest(),len(b'GGUF test')))
        with patch.object(model_store, '_open_by_process', return_value=([], False)):
            result=model_store.cleanup_version(1)
        self.assertTrue(result['removed'])
        self.assertFalse(q.exists())
        with league.connect() as c:
            row=c.execute('SELECT filename,sha256,size_bytes,status,managed_copy,source,license_verified FROM model_versions WHERE id=1').fetchone()
        self.assertEqual(row['filename'],'repeat.gguf')
        self.assertEqual(row['status'],'catalogued')
        self.assertEqual(row['managed_copy'],0)
        self.assertEqual(row['source'],'https://example.test/model.gguf')
        self.assertEqual(row['license_verified'],1)
    def test_open_fd_detection(self):
        p=Path(self.tmp.name)/'open.gguf'; p.write_bytes(b'x')
        with p.open('rb') as f:
            with patch.object(model_store, '_open_by_process', return_value=([123], False)):
                with self.assertRaises(RuntimeError):
                    # Mark an actual file under managed dir as arena-owned.
                    model_store.MANAGED_DIR.mkdir()
                    q=model_store.MANAGED_DIR/'open.gguf'; q.write_bytes(b'x')
                    with league.connect() as c: c.execute("UPDATE model_versions SET filename='open.gguf',managed_copy=1 WHERE id=1")
                    model_store.cleanup_version(1)
            self.assertTrue(q.exists())
    def test_cleanup_fails_closed_when_proc_scan_is_incomplete(self):
        model_store.MANAGED_DIR.mkdir()
        q=model_store.MANAGED_DIR/'unknown.gguf'; q.write_bytes(b'x')
        with league.connect() as c: c.execute("UPDATE model_versions SET filename='unknown.gguf',managed_copy=1 WHERE id=1")
        with patch.object(model_store, '_open_by_process', return_value=([], True)):
            with self.assertRaises(RuntimeError): model_store.cleanup_version(1)
        self.assertTrue(q.exists())



    def test_legacy_without_pin_never_transfers_or_authorizes_cached_use(self):
        payload, digest, url, _ = self._pinned_download()
        with league.connect() as c:
            for table in ('model_admission_decisions', 'model_admission_history'):
                c.execute(f"UPDATE {table} SET snapshot_json=json_remove(snapshot_json,'$.artifact_pin')")
        with patch.object(model_store.urllib.request, 'urlopen') as request:
            with self.assertRaisesRegex(ValueError, 'dokładnego przypięcia'):
                model_store.download_version(1, url, 'cache.gguf', digest, len(payload), True)
            request.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'dokładnego przypięcia'):
            model_store.read_version_admission(1)

    def _draft_fixture(self):
        self._pinned_download()
        payload = b'GGUF companion test'
        digest = hashlib.sha256(payload).hexdigest()
        url = 'https://huggingface.co/owner/model/resolve/' + 'a'*40 + '/draft.gguf'
        with league.connect() as c:
            c.execute("""UPDATE model_versions SET draft_filename='draft.gguf',draft_source_path='draft.gguf',
                draft_sha256=?,draft_size_bytes=?,draft_download_url=? WHERE id=1""",
                (digest,len(payload),url))
            for table in ('model_admission_decisions','model_admission_history'):
                c.execute(f"UPDATE {table} SET snapshot_json=json_set(snapshot_json,'$.draft_pin',json(?))",(json.dumps(dict(source_path='draft.gguf',sha256=digest,size_bytes=len(payload))),))
        class Response(io.BytesIO):
            def geturl(self):
                return url
        return payload,digest,url,Response

    def test_draft_revocation_during_transfer_rolls_back(self):
        payload,digest,url,Response = self._draft_fixture()
        def revoke(received,total):
            if received:
                with league.connect() as c:
                    c.execute("UPDATE model_admission_decisions SET status='revoked' WHERE model_id=1")
        with patch.object(model_store.urllib.request,'urlopen',return_value=Response(payload)):
            with self.assertRaises(ValueError):
                model_store.download_draft_version(1,url,'draft.gguf',digest,len(payload),True,on_progress=revoke)
        self.assertFalse((model_store.MANAGED_DIR/'draft.gguf').exists())
        self.assertFalse((model_store.MANAGED_DIR/'draft.gguf.part').exists())
        with league.connect() as c:
            self.assertEqual(c.execute('SELECT draft_managed_copy FROM model_versions WHERE id=1').fetchone()[0],0)

    def test_draft_legacy_denies_before_network(self):
        payload,digest,url,_ = self._draft_fixture()
        with league.connect() as c:
            for table in ('model_admission_decisions','model_admission_history'):
                c.execute(f"UPDATE {table} SET snapshot_json=json_remove(snapshot_json,'$.artifact_pin')")
        with patch.object(model_store.urllib.request,'urlopen') as request:
            with self.assertRaises(ValueError):
                model_store.download_draft_version(1,url,'draft.gguf',digest,len(payload),True)
            request.assert_not_called()

    def test_draft_publish_keeps_manifest_and_exclusive_file(self):
        payload,digest,url,Response = self._draft_fixture()
        with patch.object(model_store.urllib.request,'urlopen',return_value=Response(payload)):
            model_store.download_draft_version(1,url,'draft.gguf',digest,len(payload),True)
        self.assertEqual((model_store.MANAGED_DIR/'draft.gguf').read_bytes(),payload)
        with league.connect() as c:
            self.assertEqual(tuple(c.execute('SELECT draft_sha256,draft_size_bytes,draft_managed_copy FROM model_versions WHERE id=1').fetchone()),(digest,len(payload),1))

    def test_draft_manifest_swap_before_transfer_is_denied(self):
        payload,digest,url,_ = self._draft_fixture()
        with league.connect() as c:
            c.execute("UPDATE model_versions SET draft_sha256=? WHERE id=1",('c'*64,))
        with patch.object(model_store.urllib.request,'urlopen') as request:
            with self.assertRaisesRegex(ValueError,'draft_pin'):
                model_store.download_draft_version(1,url,'draft.gguf','c'*64,len(payload),True)
            request.assert_not_called()

    def test_missing_draft_pin_denies_target_and_companion(self):
        payload,digest,url,_ = self._draft_fixture()
        with league.connect() as c:
            for table in ('model_admission_decisions','model_admission_history'):
                c.execute(f"UPDATE {table} SET snapshot_json=json_remove(snapshot_json,'$.draft_pin')")
        with self.assertRaisesRegex(ValueError,'draft_pin'):
            model_store.read_version_admission(1)
        with patch.object(model_store.urllib.request,'urlopen') as request:
            with self.assertRaisesRegex(ValueError,'draft_pin'):
                model_store.download_draft_version(1,url,'draft.gguf',digest,len(payload),True)
            request.assert_not_called()

if __name__=='__main__': unittest.main(verbosity=2)
