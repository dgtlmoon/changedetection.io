import unittest
from unittest.mock import MagicMock, patch

from changedetectionio.llm import client as m
from changedetectionio.llm import evaluator as ev


class TestGeminiFlashLiteClientHandling(unittest.TestCase):
    def _mock_success_response(
        self, text="test response", total_tokens=50, input_tokens=30, output_tokens=20
    ):
        mock_resp = MagicMock()
        mock_resp.choices = [
            MagicMock(message=MagicMock(content=text, parts=None), finish_reason="stop")
        ]
        mock_usage = MagicMock()
        mock_usage.total_tokens = total_tokens
        mock_usage.prompt_tokens = input_tokens
        mock_usage.completion_tokens = output_tokens
        mock_resp.usage = mock_usage
        return mock_resp

    def _bad_request(self, message="Request contains an invalid argument."):
        import litellm

        return litellm.BadRequestError(
            message=message,
            model="gemini/gemini-2.0-flash-lite",
            llm_provider="gemini",
            response=MagicMock(status_code=400),
        )

    def test_flash_lite_model_omits_temperature_initially(self):
        mock_resp = self._mock_success_response()
        with patch("litellm.completion", return_value=mock_resp) as mock_call:
            text, total_tok, in_tok, out_tok = m.completion(
                model="gemini/gemini-2.0-flash-lite",
                messages=[{"role": "user", "content": "hi"}],
            )
            self.assertEqual(text, "test response")
            self.assertEqual(total_tok, 50)
            self.assertEqual(in_tok, 30)
            self.assertEqual(out_tok, 20)

        kwargs = mock_call.call_args.kwargs
        self.assertNotIn("temperature", kwargs)

    def test_standard_model_includes_temperature_zero(self):
        mock_resp = self._mock_success_response()
        with patch("litellm.completion", return_value=mock_resp) as mock_call:
            m.completion(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": "hi"}],
            )
        kwargs = mock_call.call_args.kwargs
        self.assertEqual(kwargs.get("temperature"), 0)

    def test_bad_request_strips_temperature_and_extra_body_and_retries(self):
        exc = self._bad_request()
        mock_resp = self._mock_success_response()
        with patch("litellm.completion", side_effect=[exc, mock_resp]) as mock_call:
            text, total_tok, in_tok, out_tok = m.completion(
                model="gemini/gemini-2.5-flash",
                messages=[{"role": "user", "content": "hi"}],
                extra_body={"generationConfig": {"thinkingConfig": {"thinkingBudget": 0}}},
            )
            self.assertEqual(text, "test response")
            self.assertEqual(mock_call.call_count, 2)

            first_call_kwargs = mock_call.call_args_list[0].kwargs
            second_call_kwargs = mock_call.call_args_list[1].kwargs

            self.assertIn("temperature", first_call_kwargs)
            self.assertIn("extra_body", first_call_kwargs)
            self.assertNotIn("temperature", second_call_kwargs)
            self.assertNotIn("extra_body", second_call_kwargs)

    def test_does_not_infinite_loop_when_nothing_left_to_strip(self):
        exc = self._bad_request("another 400 error")
        with patch("litellm.completion", side_effect=exc) as mock_call:
            with self.assertRaises(type(exc)):
                m.completion(
                    model="gemini/gemini-2.0-flash-lite",
                    messages=[{"role": "user", "content": "hi"}],
                )
        self.assertEqual(mock_call.call_count, 1)

    def test_only_retries_once_on_persistent_400(self):
        exc1 = self._bad_request("first 400")
        exc2 = self._bad_request("second 400")
        with patch("litellm.completion", side_effect=[exc1, exc2]) as mock_call:
            with self.assertRaises(type(exc2)):
                m.completion(
                    model="gemini/gemini-2.5-flash",
                    messages=[{"role": "user", "content": "hi"}],
                    extra_body={"generationConfig": {"thinkingConfig": {"thinkingBudget": 0}}},
                )
        self.assertEqual(mock_call.call_count, 2)


class TestThinkingExtraBodyFlashLite(unittest.TestCase):
    def test_flash_lite_model_gets_no_thinking_config(self):
        self.assertIsNone(ev._thinking_extra_body("gemini/gemini-2.0-flash-lite", budget=0))
        self.assertIsNone(ev._thinking_extra_body("gemini/gemini-2.5-flash-lite", budget=0))

    def test_non_gemini_model_gets_no_thinking_config(self):
        self.assertIsNone(ev._thinking_extra_body("gpt-4o-mini", budget=100))

    @patch("litellm.get_model_info")
    def test_gemini_supporting_reasoning_gets_thinking_config(self, mock_info):
        mock_info.return_value = {"supports_reasoning": True}
        result = ev._thinking_extra_body("gemini/gemini-2.5-flash", budget=512)
        self.assertEqual(result, {"generationConfig": {"thinkingConfig": {"thinkingBudget": 512}}})


class TestGemini3ThinkingLevel(unittest.TestCase):
    NEW = ("gemini/gemini-3-pro-preview", "gemini/gemini-3.5-flash", "gemini/gemini-3.5-flash-lite",
           "gemini/gemini-4-carbon", "gemini/gemini-helium", "gemini/gemini-flash-latest",
           "gemini/gemini-flash-lite-latest", "gemini/gemini-pro-latest")
    OLD = ("gemini/gemini-2.5-flash", "gemini/gemini-2.5-pro", "gemini/gemini-2.0-flash-lite", "gemini/gemini-1.5-pro",
           "gemini/gemini-pro", "gemini/gemini-exp-1206", "gemini/gemma-3-27b-it", "gpt-4o-mini", "", None)

    def _sent(self, model, budget):
        """The generationConfig that litellm really puts in the HTTP request."""
        import httpx
        import litellm
        from litellm.llms.custom_httpx.http_handler import HTTPHandler

        reply = httpx.Response(200, request=httpx.Request("POST", "http://localhost"), json={
            "candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2}})
        with patch.object(HTTPHandler, "post", return_value=reply) as post:
            litellm.in_memory_llm_clients_cache.flush_cache()
            text = m.completion(model=model, messages=[{"role": "user", "content": "hi"}], api_key="x",
                                extra_body=ev._thinking_extra_body(model, budget))[0]
        self.assertEqual(text, "ok")
        self.assertEqual(post.call_count, 1)
        return post.call_args.kwargs["json"]["generationConfig"]

    def test_which_models(self):
        for model in self.NEW:
            self.assertTrue(m.is_gemini_3_or_newer(model), model)
        for model in self.OLD:
            self.assertFalse(m.is_gemini_3_or_newer(model), model)

    def test_request_has_a_level_and_no_budget(self):
        for model, budget, level in (
            ("gemini/gemini-3.5-flash", 0, "minimal"),
            ("gemini/gemini-3.5-flash", 500, "low"),
            ("gemini/gemini-3.5-flash", 2000, "medium"),
            ("gemini/gemini-3-pro-preview", 0, "low"),  # has no 'minimal'
        ):
            sent = self._sent(model, budget)
            self.assertEqual(sent["thinkingConfig"]["thinkingLevel"], level, model)
            self.assertNotIn("thinkingBudget", sent["thinkingConfig"])
            # litellm fills in Google's default when we don't set one
            self.assertNotEqual(sent.get("temperature"), 0)

    def test_older_gemini_still_gets_the_budget(self):
        sent = self._sent("gemini/gemini-2.5-flash", 500)
        self.assertEqual(sent["thinkingConfig"], {"thinkingBudget": 500})
        self.assertEqual(sent["temperature"], 0)

    def test_rejected_level_is_dropped_and_retried(self):
        import litellm
        model = "gemini/gemini-3.5-flash"
        exc = litellm.BadRequestError("Request contains an invalid argument.", model=model, llm_provider="gemini")
        ok = TestGeminiFlashLiteClientHandling()._mock_success_response()
        with patch("litellm.completion", side_effect=[exc, ok]) as mock_call:
            m.completion(model=model, messages=[], extra_body={"reasoning_effort": "none"})
        first, second = (c.kwargs for c in mock_call.call_args_list)
        self.assertEqual(first["reasoning_effort"], "none")
        self.assertNotIn("extra_body", first)
        self.assertNotIn("reasoning_effort", second)

    def test_room_for_thinking_in_max_tokens(self):
        self.assertEqual(ev.apply_local_token_multiplier(400, {"model": "gemini/gemini-3.8-flash"}), 2000)
        self.assertEqual(ev.apply_local_token_multiplier(400, {"model": "gemini/gemini-2.5-flash"}), 400)


if __name__ == "__main__":
    unittest.main()
