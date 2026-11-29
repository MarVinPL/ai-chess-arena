from unittest.mock import patch

import tournament_eta


def view(status='running', queue_state='observed', stages=('league', 'league')):
    return {
        'tournament': {'id': 7, 'status': status, 'rules_version': '1'},
        'dispatch_queue': {
            'state': queue_state, 'observed_at': 1000,
            'pairings': [{'stage': stage} for stage in stages],
        },
        'progress': {'draft': {'completed': 0}},
    }


def test_eta_reuses_observed_calendar_times_and_stays_sequential():
    current = view()
    with patch.object(tournament_eta,'calendar_duration_samples',return_value=[60,120,180]) as read:
        result = tournament_eta.estimate(None,current)
        assert result['state'] == 'estimated'
        assert (result['lower_seconds'],result['upper_seconds']) == (168,312)
        assert result['quality'] == 'limited'
        assert result['sample_counts'] == {'league':3}
        read.assert_called_once_with(None,7,'league',1000)

        paused = tournament_eta.estimate(None,view('stopped','paused',('league',)))
        assert paused['state'] == 'after_resume'
        assert (paused['lower_seconds'],paused['upper_seconds']) == (84,156)


def test_terminal_and_blocked_states_do_not_query_history():
    with patch.object(tournament_eta,'calendar_duration_samples') as read:
        result = tournament_eta.estimate(None,view('completed'))
        assert result['state'] == 'completed'
        assert result['lower_seconds'] == result['upper_seconds'] == 0
        assert tournament_eta.estimate(None,view(queue_state='blocked'))['reason'] == 'blocked'
        assert tournament_eta.estimate(None,view('failed'))['reason'] == 'blocked'
        read.assert_not_called()


def test_missing_bracket_and_unrepresented_phase_do_not_emit_a_range():
    current = view()
    current['tournament']['rules_version'] = '2'
    assert tournament_eta.estimate(None,current)['reason'] == 'bracket_unknown'
    current['seeds'] = [1,2,3,4]
    current['progress']['draft']['completed'] = 1
    with patch.object(tournament_eta,'calendar_duration_samples',side_effect=[[60,120,180],[200]]) as read:
        result = tournament_eta.estimate(None,current)
    assert result['remaining'] == {'league':2,'draft':2}
    assert result['sample_counts'] == {'league':3,'draft':1}
    assert result['reason'] == 'insufficient_samples'
    assert result['upper_seconds'] is None
    assert read.call_count == 2
