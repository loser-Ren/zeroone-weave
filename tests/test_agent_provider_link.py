# -*- coding: utf-8 -*-
"""AI 助手关联「设置 → 模型接入」的契约测试。

只测配置解析这一层：地址、Key、模型名、鉴权头从 provider_store 取，
未关联时保持原来的手填行为。不发网络、不碰真实 data/ 目录。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import agent_store, routes_agent
from app.agent_providers import openai_http


class AgentProviderLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = {
            "id": "chat-conn", "label": "聊天连接", "base": "https://api.test.com/v1",
            "enabled": True,
            "auth": {"mode": "header", "header": "Authorization",
                     "prefix": "Bearer ", "secret_ref": "prov_chat"},
            "headers": {"X-Client": "tingyin"},
        }
        self.model = {"id": "chat-conn/chat-model", "provider": "chat-conn",
                      "capability": "text"}

    def _agent(self, **extra) -> dict:
        row = {"id": "a1", "type": "openai-http",
               "provider_ref": "chat-conn", "model_ref": "chat-conn/chat-model"}
        row.update(extra)
        return row

    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_base_url_comes_from_linked_connection(self, provider_of, model_of):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        agent = self._agent(base_url="https://stale.example/v1")
        self.assertEqual(openai_http.base_url(agent), "https://api.test.com/v1")

    @patch.object(openai_http.provider_store, "provider_of")
    def test_missing_base_fails_with_clear_message(self, provider_of):
        provider_of.return_value = {**self.provider, "base": ""}
        with self.assertRaises(openai_http.ProviderError) as raised:
            openai_http.base_url(self._agent())
        self.assertIn("聊天连接", str(raised.exception))

    @patch.object(openai_http.provider_store, "key_of")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_key_comes_from_linked_connection(self, provider_of, model_of, key_of):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        key_of.return_value = "sk-linked-1234"
        self.assertEqual(openai_http._key(self._agent(_key="sk-stale")), "sk-linked-1234")

    @patch.object(openai_http.provider_store, "key_of")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_missing_key_fails_with_actionable_hint(self, provider_of, model_of, key_of):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        key_of.return_value = ""
        with self.assertRaises(openai_http.ProviderError) as raised:
            openai_http._key(self._agent())
        self.assertIn("模型接入", str(raised.exception))

    @patch.object(openai_http.provider_store, "models")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_model_name_strips_provider_prefix(self, provider_of, model_of, models):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        models.return_value = [self.model]
        self.assertEqual(openai_http.model_of(self._agent()), "chat-model")
        self.assertEqual(openai_http.model_of(self._agent(), "chat-model"), "chat-model")

    @patch.object(openai_http.provider_store, "models")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_foreign_model_name_falls_back(self, provider_of, model_of, models):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        models.return_value = [self.model]
        self.assertEqual(openai_http.model_of(self._agent(), "other-model"), "chat-model")

    @patch.object(openai_http.provider_store, "key_of")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_headers_respect_custom_auth(self, provider_of, model_of, key_of):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        key_of.return_value = "sk-linked"
        headers = openai_http._headers(self._agent())
        self.assertEqual(headers["Authorization"], "Bearer sk-linked")
        self.assertEqual(headers["X-Client"], "tingyin")
        self.assertEqual(headers["Accept"], "text/event-stream")

    @patch.object(openai_http.provider_store, "key_of")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_query_auth_goes_into_url(self, provider_of, model_of, key_of):
        provider_of.return_value = {**self.provider, "auth": {
            "mode": "query", "query": "api_key"}}
        model_of.return_value = self.model
        key_of.return_value = "sk-linked"
        url = openai_http._endpoint(self._agent())
        self.assertIn("api_key=sk-linked", url)
        self.assertNotIn("Authorization", openai_http._headers(self._agent()))

    @patch.object(openai_http.provider_store, "provider_of")
    def test_unknown_reference_falls_back_to_manual(self, provider_of):
        provider_of.return_value = None
        agent = {"base_url": "https://manual.example/v1", "_key": "sk-manual",
                 "models": ["manual-model"], "provider_ref": "gone"}
        self.assertEqual(openai_http.base_url(agent), "https://manual.example/v1")
        self.assertEqual(openai_http._key(agent), "sk-manual")
        self.assertEqual(openai_http.model_of(agent), "manual-model")

    def test_no_reference_keeps_legacy_behavior(self):
        agent = {"base_url": "https://manual.example/v1", "_key": "sk-manual",
                 "models": ["manual-model"]}
        self.assertEqual(openai_http.base_url(agent), "https://manual.example/v1")
        self.assertEqual(openai_http._key(agent), "sk-manual")
        self.assertEqual(openai_http.model_of(agent), "manual-model")
        self.assertEqual(openai_http._headers(agent)["Authorization"], "Bearer sk-manual")

    @patch.object(openai_http.provider_store, "models")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_models_of_resolves_linked_connection(self, provider_of, model_of, models):
        provider_of.return_value = self.provider
        model_of.return_value = self.model
        models.return_value = [self.model]
        from app import agent_vision

        agent = self._agent()
        self.assertEqual(openai_http.models_of(agent), ["chat-model"])
        # 没显式 model 时，视觉判断要能读到关联连接的模型名
        self.assertEqual(agent_vision._model_name(agent), "chat-model")

    @patch.object(openai_http.provider_store, "models")
    @patch.object(openai_http.provider_store, "model_of")
    @patch.object(openai_http.provider_store, "provider_of")
    def test_other_entrypoints_see_linked_models(self, provider_of, model_of, models):
        provider_of.return_value = self.provider
        model_of.return_value = None
        models.return_value = [self.model]
        self.assertEqual(openai_http.models_of(self._agent(model_ref="")), ["chat-model"])

    def test_sanitize_keeps_reference_fields(self):
        row = agent_store.sanitize({"provider_ref": "chat-conn",
                                    "model_ref": "chat-conn/chat-model"})
        self.assertEqual(row["provider_ref"], "chat-conn")
        self.assertEqual(row["model_ref"], "chat-conn/chat-model")
        self.assertEqual(agent_store.sanitize({})["provider_ref"], "")

    def test_max_tokens_zero_means_auto(self):
        """0 = 不传 max_tokens，交给上游模型默认；显式值仍要保留。"""
        self.assertEqual(agent_store.sanitize({"max_tokens": 0})["max_tokens"], 0)
        self.assertEqual(agent_store.sanitize({})["max_tokens"], 0)
        self.assertEqual(agent_store.sanitize({"max_tokens": 4096})["max_tokens"], 4096)


class AgentSetupGuidanceTests(unittest.TestCase):
    """没配助手时的 400 要给出可执行的配置路径，不只是状态码。"""

    @patch.object(routes_agent.agent_store, "binding_of", return_value="")
    @patch.object(routes_agent.agent_store, "list_agents", return_value=[])
    @patch.object(routes_agent.agent_store, "get_agent", return_value=None)
    def test_no_agent_error_points_to_config_path(self, _get, _list, _binding):
        with self.assertRaises(HTTPException) as raised:
            routes_agent._pick_agent("", "canvas-x")
        self.assertEqual(raised.exception.status_code, 400)
        detail = str(raised.exception.detail)
        self.assertIn("还没有配置可用的助手", detail)
        self.assertIn("齿轮", detail)
        self.assertIn("设置 → 模型接入", detail)


if __name__ == "__main__":
    unittest.main()
