from pathlib import Path
from unittest.mock import Mock

from dotenv import dotenv_values
import pytest

import start_foodai as launcher


def test_fresh_configuration_prompts_once_and_preserves_saved_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, 'ROOT', tmp_path)
    for key in (*launcher.DEFAULTS, 'BOT_TOKEN', 'GROQ_API_KEY'):
        monkeypatch.setenv(key, '')
        monkeypatch.delenv(key)
    (tmp_path / '.env.example').write_text('BOT_TOKEN=\nGROQ_API_KEY=\nLLM_MODE=mock\n', encoding='utf-8')
    monkeypatch.setattr(launcher.sys.stdin, 'isatty', lambda: True)
    prompt = Mock(side_effect=['test-bot-token', 'test-groq-key'])
    monkeypatch.setattr(launcher.getpass, 'getpass', prompt)
    launcher.configure()
    saved = dotenv_values(tmp_path / '.env')
    assert saved == {**launcher.DEFAULTS, 'BOT_TOKEN': 'test-bot-token', 'GROQ_API_KEY': 'test-groq-key'}
    monkeypatch.delenv('BOT_TOKEN')
    monkeypatch.delenv('GROQ_API_KEY')
    launcher.configure()
    assert prompt.call_count == 2


def test_catalog_is_built_once_from_published_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, 'ROOT', tmp_path)
    calls = []

    def run(*args):
        calls.append(args)
        module = args[1]
        if module == 'foodai.fetch_team_catalogs':
            path = tmp_path / launcher.ZONES
        elif module == 'zipfile' and args[-1] == launcher.GEOJSON.parent:
            path = tmp_path / launcher.GEOJSON
        elif module == 'foodai.enrich_catalog_nutrition':
            path = tmp_path / Path(args[-1])
        else:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('test data', encoding='utf-8')

    monkeypatch.setattr(launcher, 'run', run)
    launcher.prepare_catalog(launcher.DEFAULTS)
    assert [args[1] for args in calls] == [
        'foodai.fetch_team_catalogs', 'zipfile', 'zipfile', 'foodai.import_catalog',
        'foodai.import_team_catalogs', 'foodai.enrich_catalog_nutrition',
    ]
    assert (tmp_path / launcher.CATALOG).is_file()
    assert not (tmp_path / launcher.CATALOG.with_suffix('.json.tmp')).exists()
    calls.clear()
    launcher.prepare_catalog(launcher.DEFAULTS)
    assert not calls


def test_existing_custom_catalog_is_respected(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, 'ROOT', tmp_path)
    run = Mock()
    monkeypatch.setattr(launcher, 'run', run)
    (tmp_path / 'custom.json').write_text('{}', encoding='utf-8')
    launcher.prepare_catalog({'CATALOG_PATH': 'custom.json'})
    run.assert_not_called()
    with pytest.raises(ValueError, match='CATALOG_PATH'):
        launcher.prepare_catalog({'CATALOG_PATH': 'missing.json'})
