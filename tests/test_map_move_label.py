from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from daily.navigation import Navigator, Observation


@pytest.mark.parametrize('roi', [(780, 400, 450, 240), (780, 480, 450, 100)])
@pytest.mark.parametrize('first,card_visible,expected_calls', [([], True, 2), ([], False, 1), ([1], True, 1), ([1, 2], True, 1)])
def test_map_move_label(roi, first, card_visible, expected_calls):
    nav = Navigator.__new__(Navigator)
    card = Observation(None, 'park_map', 0)
    nav.vision = SimpleNamespace(match=Mock(return_value=card_visible))
    nav.text = Mock(side_effect=[first, [3]])
    assert nav.map_moves(card, roi) == ([3] if expected_calls == 2 else first)
    assert nav.text.call_count == expected_calls
    if expected_calls == 2:
        nav.text.assert_called_with(card, '^移動$', (1005, 518, 54, 31), only_rec=True)
