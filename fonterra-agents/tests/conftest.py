from types import SimpleNamespace

import pytest

from fonterra_agents.network import load_network
from fonterra_agents.runstore import RunStore


@pytest.fixture
def net():
    return load_network()


@pytest.fixture
def store(tmp_path):
    return RunStore(tmp_path)


def text(t):
    return SimpleNamespace(type="text", text=t)


def tool_use(i, name, args):
    return SimpleNamespace(type="tool_use", id=f"tu_{i}", name=name, input=args)


class FakeClient:
    """Stands in for anthropic.Anthropic(): returns scripted responses, records requests."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        content, stop = self.script.pop(0)
        return SimpleNamespace(content=content, stop_reason=stop, stop_details=None,
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0))
