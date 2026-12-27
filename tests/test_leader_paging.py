from types import SimpleNamespace
from unittest.mock import Mock

from daily import rotation


def test_leader_pages_with_same_layout_and_different_names(monkeypatch):
    def page(name):
        return [SimpleNamespace(text=name, box=(510, 254, 58, 24))]

    nav = SimpleNamespace(inputs=Mock())
    reader = Mock(side_effect=[page('Risu'), page('吹雪')])
    monkeypatch.setattr(rotation, 'read_menu', reader)
    assert rotation.locate(nav, page('Kiara'), '吹雪') == (539, 183)
    assert [call.args for call in nav.inputs.swipe.call_args_list] == [(746, 286, 474)] * 2
