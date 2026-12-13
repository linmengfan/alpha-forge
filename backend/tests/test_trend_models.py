import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from stock_shared import trend_models as m, trend_runtime as rt


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    monkeypatch.setattr(m, '_path', lambda: tmp_path / 'research_models.json')
    monkeypatch.setattr(m.secrets_store, 'get_ai_config', lambda name, default='': 'https://api.deepseek.com/v1' if name == 'ai_base_url' else default)
    monkeypatch.setattr(m.secrets_store, 'get_ai_key', lambda: 'shared-private-key')
    monkeypatch.setattr(m.ai_provider, 'current_ai_model', lambda: 'deepseek-v4-pro')
    monkeypatch.setattr(m.ai_provider, 'is_codex_cli_provider', lambda: False)
    monkeypatch.setattr(m.ai_provider, 'current_ai_context_window', lambda: 131072)


def test_modes_default_to_explicit_deepseek_options_and_no_credentials_in_identity(profiles):
    normal, deep = m.identity('normal'), m.identity('deep')
    assert normal['thinking'] == 'disabled' and deep['thinking'] == 'enabled'
    assert deep['reasoning_effort'] == 'high' and deep['max_output_tokens'] > normal['max_output_tokens']
    assert 'shared-private-key' not in json.dumps([normal, deep, m.public('deep')])


def test_profile_persistence_independent_keys_cas_and_other_mode_unchanged(profiles):
    normal = m.identity('normal')
    config = m.Profile(**m.defaults('deep'))
    config.model, config.base_url, config.key_source = 'other-reasoner', 'https://independent.example/v1', 'independent'
    result = m.save('deep', m.Update(config=config, expected_revision=0, api_key='independent-private-key'))
    assert result['revision'] == 1 and result['configured']
    assert m.identity('normal') == normal
    with pytest.raises(HTTPException) as e:
        m.save('deep', m.Update(config=config, expected_revision=0))
    assert e.value.status_code == 409
    m.save('deep', m.Update(config=config, expected_revision=1, api_key=''))
    assert m._resolve('deep')[1] == 'independent-private-key'
    assert 'independent-private-key' not in json.dumps(m.public('deep'))
    m.save('deep', m.Update(config=config, expected_revision=2, clear_api_key=True))
    assert not m.public('deep')['configured']


def test_shared_key_cannot_be_forwarded_to_another_origin(profiles):
    config = m.Profile(**m.defaults('deep'))
    config.base_url = 'https://another.example/v1'
    with pytest.raises(HTTPException):
        m.save('deep', m.Update(config=config, expected_revision=0))
    assert not m._path().exists()


@pytest.mark.parametrize('url', ['https://user:secret@example.com', 'https://example.com?key=secret', 'file:///secret', 'https://example.com#token'])
def test_secrets_and_non_http_addresses_are_rejected(url):
    with pytest.raises(ValidationError):
        m.Profile(base_url=url, model='test')


def test_unknown_provider_requires_an_explicit_deep_model(profiles, monkeypatch):
    monkeypatch.setattr(m.secrets_store, 'get_ai_config', lambda name, default='': 'https://other.example/v1' if name == 'ai_base_url' else default)
    assert m.public('normal')['configured']
    assert not m.public('deep')['configured']
    with pytest.raises(ValueError): m.identity('deep')


def fake_client(monkeypatch):
    msg = SimpleNamespace(content='', tool_calls=[], reasoning_content='opaque private provider replay')
    response = SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)
    create = AsyncMock(return_value=response)
    client = AsyncMock()
    client.__aenter__.return_value = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    factory = MagicMock(return_value=client)
    monkeypatch.setattr(m, 'AsyncOpenAI', factory)
    return factory, create


def test_runtime_uses_selected_profile_and_replays_reasoning_without_changing_tool_protocol(profiles, monkeypatch):
    factory, create = fake_client(monkeypatch)
    messages = [{'role':'user','content':'分析'}, {'role':'assistant','content':'', 'reasoning_content':'opaque history'}]
    result, _ = asyncio.run(rt.model_step(messages, m.identity('deep')))
    kwargs = create.call_args.kwargs
    assert kwargs['extra_body'] == {'thinking': {'type': 'enabled'}}
    assert kwargs['reasoning_effort'] == 'high' and kwargs['max_tokens'] == 8192
    assert kwargs['messages'][1]['reasoning_content'] == 'opaque history'
    assert result['reasoning_content'] == 'opaque private provider replay'
    assert kwargs['tools'] and kwargs['tool_choice'] == 'auto'
    assert factory.call_args.kwargs['api_key'] == 'shared-private-key'
    asyncio.run(rt.model_step(messages[:1], m.identity('normal')))
    assert create.call_args.kwargs['extra_body']['thinking']['type'] == 'disabled'
    assert 'reasoning_effort' not in create.call_args.kwargs


def test_config_drift_stops_before_network_and_context_includes_reasoning(profiles, monkeypatch):
    factory, _ = fake_client(monkeypatch)
    bound = m.identity('deep')
    m.save('deep', m.Update(config=m.Profile(**m.defaults('deep')), expected_revision=0))
    with pytest.raises(ValueError, match='配置已变更'):
        asyncio.run(m.completion([], bound, []))
    factory.assert_not_called()
    config = m.Profile(**m.defaults('deep')); config.context_window = 10000
    m.save('deep', m.Update(config=config, expected_revision=1))
    with pytest.raises(ValueError, match='上下文'):
        asyncio.run(m.completion([{'role':'assistant','content':'','reasoning_content':'字'*12000}], m.identity('deep'), []))
    factory.assert_not_called()


def test_legacy_jobs_still_use_their_original_global_model(profiles, monkeypatch):
    _, create = fake_client(monkeypatch)
    client = AsyncMock()
    client.__aenter__.return_value = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(rt.ai_provider, '_openai_client', lambda *args: client)
    identity = rt.model_identity()
    asyncio.run(rt.model_step([{'role':'user','content':'hello'}], identity))
    assert 'extra_body' not in create.call_args.kwargs
    assert create.call_args.kwargs['model'] == identity['model']
