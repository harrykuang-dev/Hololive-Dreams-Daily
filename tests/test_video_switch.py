import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

from agent import desktop, scheduled
from daily.recording import video_enabled


def test_session_reset_preserves_other_settings(tmp_path):
    path = tmp_path / 'config/instances/custom.json'
    path.parent.mkdir(parents=True)
    options = [{'name': 'other', 'index': 1}, {'name': 'record_video', 'index': 1}]
    config = {'ResourceOptionItems': {'TraditionalChinese': options}, 'TaskItems': ['日常']}
    path.write_text(json.dumps(config), encoding='utf-8')
    desktop.reset_recording(tmp_path)
    options[1]['index'] = 0
    assert json.loads(path.read_bytes()) == config
    desktop.reset_recording(tmp_path)
    assert json.loads(path.read_bytes()) == config


def test_ui_requires_explicit_video_switch():
    root = Path(__file__).resolve().parents[1]
    interface = json.loads((root / 'interface.json').read_bytes())
    assert 'record_video' in interface['resource'][0]['option']
    switch = interface['option']['record_video']
    assert switch['default_case'] == 'No'
    assert not video_enabled(SimpleNamespace(get_node_data=lambda _: None))
    for case in switch['cases']:
        def read(name):
            return {'action': {'type': 'Custom', 'param': case['pipeline_override'][name]}}
        assert video_enabled(SimpleNamespace(get_node_data=read)) is (case['name'] == 'Yes')


@pytest.mark.parametrize('record', [False, True])
def test_schedule_opt_in_is_local_to_run(monkeypatch, tmp_path, record):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scheduled, 'ROOT', tmp_path)
    monkeypatch.setattr(sys, 'argv', ['scheduled.py'] + (['--record'] if record else []))
    calls = []
    monkeypatch.setattr(scheduled, 'run', lambda tasks, **kw: calls.append(kw['record']))
    scheduled.main()
    assert calls == [record]
