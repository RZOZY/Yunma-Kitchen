from aistudio_api.application import response_cache as cache


def test_disk_cache_scopes_and_reload(tmp_path, monkeypatch):
    monkeypatch.setenv("AISTUDIO_RESPONSE_CACHE_FILE", str(tmp_path / "index.json"))
    monkeypatch.setenv("AISTUDIO_RESPONSE_CACHE", "1")
    monkeypatch.setattr(cache, "_cache", {})
    monkeypatch.setattr(cache, "_loaded", False)
    token = cache._scope.set("")
    try:
        cache.bind_scope("A", "key", "s")
        cache.save("model", "x"*200000)
        assert "text" not in next(iter(cache._cache.values()))
        assert cache.storage_path().stat().st_size < 1024
        cache.arm("model")
        cache._cache.clear()
        assert cache.load() == 1
        for args in (("B", "key", "s"), ("A", "other", "s"), ("A", "key", "other")):
            cache.bind_scope(*args)
            assert cache.take("model") is None
        cache.bind_scope("A", "key", "s")
        assert cache.take("model")["text"] == "x"*200000
        assert cache.take("model") is None
    finally:
        cache._scope.reset(token)
