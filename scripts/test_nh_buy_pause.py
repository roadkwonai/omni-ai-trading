from unittest.mock import Mock

import pytest

import nh_etf_auto_v2
import nh_paper_isolated as runner
from src.tools.nh_buy_pause import buy_paused, pause_path


def test_paused_inverse_keeps_observation_bars_without_being_a_choice(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path))
    path = pause_path()
    path.parent.mkdir()
    path.touch()
    ask = Mock()
    monkeypatch.setattr(nh_etf_auto_v2, '_jev7_question', ask)
    bars = {'INV': [], '114800': [], 'K200': []}
    nh_etf_auto_v2.jev7(bars, [], candidates={'114800': '직접 후보'})
    sent_bars, _, _, criteria = ask.call_args.args
    assert 'INV' in sent_bars and 'INV' not in criteria and '114800' not in criteria
    assert 'K200' in criteria and 'KQ150INV' in criteria
    assert buy_paused('114800') and not buy_paused('251340')
    db = Mock()
    with pytest.raises(runner.PaperOrderNotSent, match='paused'):
        runner.submit(db, Mock(), 'unused', '20261130', '114800', 'BUY', 1, 1000)
    db.execute.assert_not_called()
