"""Tests for the local targets feature of the gateway module."""
from foremankit import gateway
from foremankit import nodes

def test_node_url_with_lan_address(monkeypatch, tmp_path):
    """Test node_url returns the first LAN address with the node's port."""
    cfg = {"nodes": {"node1": {"lan": ["192.168.1.1"], "port": 8081}}}
    assert nodes.node_url("node1", cfg) == "http://192.168.1.1:8081"

def test_node_url_with_full_url(monkeypatch, tmp_path):
    """Test node_url returns a full URL as written without port."""
    cfg = {"nodes": {"node1": {"lan": ["https://x.ts.net"]}}}
    assert nodes.node_url("node1", cfg) == "https://x.ts.net"

def test_node_url_with_env_override(monkeypatch, tmp_path):
    """Test node_url returns the first address from FOREMANKIT_NODE_<NAME>_LAN."""
    monkeypatch.setenv("FOREMANKIT_NODE_NODE1_LAN", "192.168.1.2,192.168.1.3")
    cfg = {"nodes": {"node1": {"lan": ["192.168.1.1"], "port": 8081}}}
    assert nodes.node_url("node1", cfg) == "http://192.168.1.2:8081"

def test_node_url_with_unknown_node(monkeypatch, tmp_path):
    """Test node_url returns None for an unknown node."""
    cfg = {"nodes": {"node1": {"lan": ["192.168.1.1"], "port": 8081}}}
    assert nodes.node_url("node2", cfg) is None

def test_node_url_with_no_address(monkeypatch, tmp_path):
    """Test node_url returns None when the node has no address."""
    cfg = {"nodes": {"node1": {"port": 8081}}}
    assert nodes.node_url("node1", cfg) is None

def test_pinned_url_with_url(monkeypatch, tmp_path):
    """Test pinned_url returns the URL from local_targets."""
    cfg = {"local_targets": {"model1": {"url": "http://192.168.1.1:8081"}}}
    assert gateway.pinned_url("model1", cfg) == "http://192.168.1.1:8081"

def test_pinned_url_with_node(monkeypatch, tmp_path):
    """Test pinned_url returns the URL from node_url for a node."""
    cfg = {"local_targets": {"model1": {"node": "node1"}}}
    monkeypatch.setattr(nodes, "node_url", lambda name, nodes_cfg=None: "http://192.168.1.1:8081")
    assert gateway.pinned_url("model1", cfg) == "http://192.168.1.1:8081"

def test_pinned_url_with_unknown_model(monkeypatch, tmp_path):
    """Test pinned_url returns None for an unknown model."""
    cfg = {"local_targets": {"model1": {"url": "http://192.168.1.1:8081"}}}
    assert gateway.pinned_url("model2", cfg) is None

def test_for_model_with_pinned_model(monkeypatch, tmp_path):
    """Test for_model returns a new config with local_url set."""
    cfg = {"local_targets": {"model1": {"url": "http://192.168.1.1:8081"}}}
    new_cfg = gateway.for_model(cfg, "model1")
    assert new_cfg is not cfg
    assert new_cfg["local_url"] == "http://192.168.1.1:8081"
    assert new_cfg["pinned"] == "model1"

def test_for_model_without_pinned_model(monkeypatch, tmp_path):
    """Test for_model returns the original config when the model is not pinned."""
    cfg = {"local_targets": {"model1": {"url": "http://192.168.1.1:8081"}}}
    assert gateway.for_model(cfg, "model2") is cfg

def test_refusal_with_pinned_model_and_local_url(monkeypatch, tmp_path):
    """Test refusal returns None when the model is pinned and local_url is set."""
    monkeypatch.setattr(gateway, "local_role", lambda: "worker")
    monkeypatch.setattr(gateway, "orchestrator_target", lambda: None)
    cfg = {"pinned": "model1", "local_url": "http://192.168.1.1:8081"}
    assert gateway.refusal(cfg) is None

def test_refusal_with_pinned_model_and_empty_local_url(monkeypatch, tmp_path):
    """Test refusal returns a string when the model is pinned and local_url is empty."""
    cfg = {"pinned": "model1", "local_url": ""}
    assert isinstance(gateway.refusal(cfg), str)

def test_refusal_without_cfg(monkeypatch, tmp_path):
    """Test refusal returns the old behaviour when no cfg is provided."""
    monkeypatch.setattr(gateway, "local_role", lambda: "worker")
    monkeypatch.setattr(gateway, "orchestrator_target", lambda: None)
    assert gateway.refusal() is not None

def test_context_file_without_pinned_model(monkeypatch, tmp_path):
    """Test context_file returns 'gateway_context.json' when no model is pinned."""
    cfg = {}
    assert gateway.context_file(cfg) == "gateway_context.json"

def test_context_file_with_pinned_model(monkeypatch, tmp_path):
    """Test context_file returns 'gateway_context-fm-hp.json' when 'fm-hp' is pinned."""
    cfg = {"pinned": "fm-hp"}
    assert gateway.context_file(cfg) == "gateway_context-fm-hp.json"

def test_server_window_caches_per_url(monkeypatch, tmp_path):
    """Test server_window caches per URL and does not call httpx.get again for the same URL."""
    gateway._window_cache.clear()
    calls = []

    class MockResponse:
        def json(self):
            return {"default_generation_settings": {"n_ctx": 4096}}

    def mock_get(url, headers=None, timeout=None):
        calls.append(url)
        return MockResponse()

    monkeypatch.setattr(gateway.httpx, "get", mock_get)
    monkeypatch.setattr(gateway, "peer_key", lambda: None)

    cfg1 = {"local_url": "http://192.168.1.1:8081"}
    cfg2 = {"local_url": "http://192.168.1.2:8081"}

    assert gateway.server_window(cfg1) == 4096
    assert gateway.server_window(cfg1) == 4096
    assert gateway.server_window(cfg2) == 4096
    assert len(calls) == 2
