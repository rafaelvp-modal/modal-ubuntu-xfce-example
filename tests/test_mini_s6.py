import mini_s6


def service(*deps, contents=()):
    return {"deps": list(deps), "contents": list(contents)}


def test_dependencies_start_first():
    order = mini_s6.topo_order({"desktop": service("nginx", "init"), "nginx": service("init"), "init": service()})
    assert order == ["init", "nginx", "desktop"]


def test_cycles_and_unknown_dependencies_dont_stop_the_boot(tmp_path, monkeypatch):
    monkeypatch.setattr(mini_s6, "LOG_DIR", tmp_path)
    order = mini_s6.topo_order({"a": service("b", "missing"), "b": service("a")})
    assert sorted(order) == ["a", "b"]
    assert "cycle" in (tmp_path / "mini_s6.log").read_text()
