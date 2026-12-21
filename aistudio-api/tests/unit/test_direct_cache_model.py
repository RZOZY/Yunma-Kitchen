from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from aistudio_api.api.app import app
from aistudio_api.api.dependencies import require_api_key
from aistudio_api.application import moon_upstream, request_log, response_cache


class TestDirectCacheModel(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cache_file = os.environ.get("AISTUDIO_RESPONSE_CACHE_FILE")
        self._orig_up_file = os.environ.get("AISTUDIO_UPSTREAMS_FILE")
        os.environ["AISTUDIO_RESPONSE_CACHE_FILE"] = str(
            Path(self._tmp.name) / "response_cache.json"
        )
        os.environ["AISTUDIO_UPSTREAMS_FILE"] = str(
            Path(self._tmp.name) / "upstreams.json"
        )
        app.dependency_overrides[require_api_key] = lambda: None
        response_cache.clear()

    def tearDown(self) -> None:
        app.dependency_overrides.pop(require_api_key, None)
        response_cache.clear()
        if self._orig_cache_file is None:
            os.environ.pop("AISTUDIO_RESPONSE_CACHE_FILE", None)
        else:
            os.environ["AISTUDIO_RESPONSE_CACHE_FILE"] = self._orig_cache_file
        if self._orig_up_file is None:
            os.environ.pop("AISTUDIO_UPSTREAMS_FILE", None)
        else:
            os.environ["AISTUDIO_UPSTREAMS_FILE"] = self._orig_up_file
        self._tmp.cleanup()

    def test_detect_source_and_normalize_model(self) -> None:
        self.assertEqual(
            request_log.detect_request_source({"host": "127.0.0.1:8080"}), "本地直连"
        )
        self.assertEqual(
            request_log.detect_request_source({"host": "100.64.0.1:8080"}), "中转站"
        )
        self.assertEqual(
            request_log.detect_request_source(
                {"host": "127.0.0.1:8080", "x-relay-source": "sumo-gateway"}
            ),
            "中转站",
        )
        self.assertEqual(
            response_cache.normalize_model("流式扛截断-gemini-3.8-flash-缓存"),
            "gemini-3.8-flash",
        )
        self.assertEqual(
            response_cache.normalize_model("抗截断-moon-gemini-4-neon-缓存"),
            "moon-gemini-4-neon",
        )

    def test_models_exposes_cache_variant_only_for_direct(self) -> None:
        fake_models = [
            {"id": "gemini-3.8-flash", "name": "models/gemini-3.8-flash"},
        ]
        with patch(
            "aistudio_api.infrastructure.gateway.model_discovery.model_discovery.get_models",
            new=AsyncMock(return_value=fake_models),
        ), patch.object(
            moon_upstream,
            "fetch_all_prefixed_models",
            new=AsyncMock(return_value=[]),
        ):
            client = TestClient(app)
            r_direct = client.get("/v1/models", headers={"host": "127.0.0.1:8080"})
            self.assertEqual(r_direct.status_code, 200)
            ids_direct = [m["id"] for m in r_direct.json()["data"]]
            self.assertIn("pg-gemini-3.8-flash", ids_direct)
            self.assertIn("pg-gemini-3.8-flash-缓存", ids_direct)

            r_relay = client.get(
                "/v1/models",
                headers={"host": "127.0.0.1:8080", "x-relay-source": "sumo-gateway"},
            )
            self.assertEqual(r_relay.status_code, 200)
            ids_relay = [m["id"] for m in r_relay.json()["data"]]
            self.assertIn("pg-gemini-3.8-flash", ids_relay)
            self.assertFalse(any(mid.endswith("-缓存") for mid in ids_relay))

    def test_cache_model_replay_and_only_direct_saves(self) -> None:
        client = TestClient(app)
        # 无缓存时返回 404
        miss = client.post(
            "/v1/chat/completions",
            headers={"host": "127.0.0.1:8080"},
            json={"model": "gemini-3.8-flash-缓存", "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(miss.status_code, 404)

        # 保存后可通过 -缓存 直接提取（非流与流式）
        response_cache.save("gemini-3.8-flash", "hello direct cache", finish_reason="STOP")
        hit_ns = client.post(
            "/v1/chat/completions",
            headers={"host": "127.0.0.1:8080"},
            json={"model": "gemini-3.8-flash-缓存", "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(hit_ns.status_code, 200)
        self.assertEqual(hit_ns.headers.get("X-Aistudio-Cache"), "hit")
        self.assertEqual(hit_ns.json()["choices"][0]["message"]["content"], "hello direct cache")

        hit_st = client.post(
            "/v1/chat/completions",
            headers={"host": "127.0.0.1:8080"},
            json={
                "model": "gemini-3.8-flash-缓存",
                "stream": True,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        self.assertEqual(hit_st.status_code, 200)
        self.assertEqual(hit_st.headers.get("X-Aistudio-Cache"), "hit")
        self.assertIn("hello direct cache", hit_st.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
