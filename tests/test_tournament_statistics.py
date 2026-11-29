import json
import sqlite3

import pytest

from tournament_statistics import read_statistics


def sample(ply, color, model, seconds, **fields):
    return dict(ply=ply, color=color, model_id=model, seconds=seconds, **fields)


def test_linked_results_distinguish_stage_configurations_failures_and_missing_values():
    with sqlite3.connect(':memory:') as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE tournaments(id);
            INSERT INTO tournaments VALUES(1),(2);
            CREATE TABLE tournament_entries(tournament_id,model_id);
            INSERT INTO tournament_entries VALUES(1,1),(1,2),(1,3);
            CREATE TABLE league_models(id,name);
            INSERT INTO league_models VALUES(1,'A'),(2,'B'),(3,'C');
            CREATE TABLE tournament_pairings(id,tournament_id,white_model_id,black_model_id,status,stage,game_id);
            INSERT INTO tournament_pairings VALUES
            (1,1,1,2,'completed','league',1),(2,1,2,1,'completed','league',2),
            (3,1,1,2,'completed','league',3),(4,1,1,2,'failed','league',4),
            (5,1,1,2,'completed','draft',5),(6,2,1,2,'completed','league',6);
            CREATE TABLE games(id,tournament_id,pairing_id,result,started_at,ended_at,adjudication_status,inference_metadata_json);
        """)
        moves = [
            sample(1,'white',1,2,model_version_id=7,inference={'max_tokens':16},
                   budget_observations=[{'attempt':1,'completion_tokens':4,'valid_move':False},
                                        {'attempt':2,'completion_tokens':6,'valid_move':True}]),
            sample(1,'white',1,2,model_version_id=7),  # duplicate
            sample(2,'black',1,3),  # wrong participant for the recorded side
            sample(3,'white',1,4,model_version_id=8,inference={'max_tokens':32}),
        ]
        args = ('2026-11-28T12:00:00Z','2026-11-28T12:02:00Z')
        db.executemany('INSERT INTO games VALUES(?,?,?,?,?,?,?,?)',[
            (1,1,1,'1-0',*args,'not_applicable',json.dumps(moves)),
            (2,1,2,'1/2-1/2',*args,'adjudicated','[]'),
            (3,1,55,'1-0',*args,'not_applicable','[]'),  # orphan
            (4,1,4,'failed',*args,'unresolved','{}'),
            (5,1,5,'0-1',*args,'not_applicable','[]'),
            (6,2,6,'0-1',*args,'not_applicable','[]'),
        ])
        result = read_statistics(db,1,'league')
        assert result['calendar_game_seconds'] == {'samples':1,'mean':120.0,'median':120.0}
        a,b,c = result['players']
        assert (a['wins'], a['draws'], a['losses'], a['failed'], a['adjudicated']) == (1,1,0,1,1)
        assert (b['losses'],b['draws'],b['failed']) == (1,1,1)
        assert c['win_rate'] is None
        first, second = a['configurations']
        assert first['version_id'] == 7
        assert first['move_seconds'] == {'samples':1,'mean':2.0,'median':2.0}
        assert first['effective_tokens_per_second']['median'] == 5
        assert second['version_id'] == 8
        assert second['effective_tokens_per_second']['median'] is None
        assert read_statistics(db,1,'draft')['players'][0]['losses'] == 1
        with pytest.raises(KeyError):
            read_statistics(db,3,'league')
        with pytest.raises(ValueError):
            read_statistics(db,1,'other')
