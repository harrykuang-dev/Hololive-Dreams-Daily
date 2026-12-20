"""Validate interface/pipeline schemas, references, and required blank counts."""
import json
from pathlib import Path
import re
import sys

import jsonschema
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daily.contracts import USER_ENTERED_ROUNDS
from daily.settings import defaults, setting_node


def load(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))


def validate():
    interface = load('interface.json')
    pipeline = load('resource/pipeline/tasks.json')
    jsonschema.validate(interface, load('schemas/interface.schema.json'))
    base = 'https://local.invalid/schemas/'
    registry = Registry().with_resources(
        (base + path.name, Resource.from_contents(load('schemas/' + path.name)))
        for path in (ROOT / 'schemas').glob('*.json'))
    pipeline_schema = load('schemas/pipeline.schema.json')
    pipeline_schema['$id'] = base + 'pipeline.schema.json'
    jsonschema.Draft202012Validator(pipeline_schema, registry=registry).validate(pipeline)
    for lang_path in interface['languages'].values():
        strings = load(lang_path)
        def walk(value):
            if isinstance(value, str) and value.startswith('$'):
                assert value[1:] in strings, value
            elif isinstance(value, dict):
                for child in value.values(): walk(child)
            elif isinstance(value, list):
                for child in value: walk(child)
        walk(interface)
    for task in interface['task']:
        assert task['entry'] in pipeline
        assert all(option in interface['option'] for option in task['option'])
        for field, value in defaults(task['name']).items():
            node = pipeline[setting_node(task['name'], field)]
            assert node['custom_action_param'] == {field: value}
            assert 'next' not in node
    for task in USER_ENTERED_ROUNDS:
        field = interface['option'][task + '_rounds']['inputs'][0]
        assert 'default' not in field
        assert pipeline[setting_node(task, 'rounds')]['custom_action_param']['rounds'] == ''
    language_strings = [load(lang_path) for lang_path in interface['languages'].values()]
    for option_name, option in interface['option'].items():
        if 'description' in option:
            description = option['description']
            assert isinstance(description, str) and description.startswith('$'), option_name
            assert all(description[1:] in strings for strings in language_strings), option_name
    fishing_verify = interface['option']['fishing_target']['inputs'][0]['verify']
    assert re.search(fishing_verify, '') is None
    print(f'Validated {len(interface["task"])} tasks, {len(interface["option"])} options and two languages.')


if __name__ == '__main__':
    validate()
