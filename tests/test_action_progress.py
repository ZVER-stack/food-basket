import pytest
from foodai.config import Settings
from foodai.services.action_progress import ActionProgress, optional_tool_limit


def test_same_action_can_continue_when_state_or_result_changes():
    progress = ActionProgress()
    args = {'sku': 'one'}
    assert not progress.repeated('details', args, {'quantity': 1}, {'error': 'missing'})
    assert not progress.repeated('details', args, {'quantity': 2}, {'error': 'missing'})
    assert not progress.repeated('details', args, {'quantity': 2}, {'product': 'found'})
    assert progress.repeated('details', args, {'quantity': 2}, {'product': 'found'})


def test_different_actions_and_products_have_no_shared_count_limit():
    progress = ActionProgress()
    for i in range(100):
        assert not progress.repeated('details', {'sku': str(i)}, {}, {'product': str(i)})


def test_default_config_disables_count_limit(monkeypatch):
    monkeypatch.setattr('foodai.config.load_dotenv', lambda: None)
    monkeypatch.delenv('AGENT_MAX_TOOLS', raising=False)
    assert Settings.load().max_tools == 0
    assert optional_tool_limit(None) is None and optional_tool_limit(0) is None
    assert optional_tool_limit(25) == 25
    for bad in (-1, True, '8'):
        with pytest.raises(ValueError):
            optional_tool_limit(bad)
