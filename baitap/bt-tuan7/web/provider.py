"""Transport adaptation for Gemini's OpenAI-compatible prompt tool mode."""
import re
import time

from openai import RateLimitError

from agent.llm_client import OpenAICompatClient


class GeminiWebClient(OpenAICompatClient):
    def chat(self, messages, tools=None):
        # Free-tier Gemini supplies an explicit retry delay for per-minute
        # limits. Keep the session/tool loop intact rather than failing midway.
        # No retry for an exhausted quota without a bounded retry hint.
        for attempt in range(3):
            try:
                return super().chat(messages, tools or [])
            except RateLimitError as exc:
                delay = re.search(r"retry in ([\d.]+)s", str(exc), re.IGNORECASE)
                if attempt == 2 or delay is None:
                    raise
                seconds = float(delay.group(1))
                if not 0 <= seconds <= 60:
                    raise
                time.sleep(seconds + 1)

    def _request(self, messages, tools):
        messages, kwargs = super()._request(messages, tools)
        # Core adds tool instructions as a second system message. Keep the
        # original instructions and injected memory in the same system message
        # as that schema, so the provider receives one complete system context.
        systems = [m.get('content') or '' for m in messages if m['role'] == 'system']
        conversation = [m for m in messages if m['role'] != 'system']
        return ([{'role': 'system', 'content': '\n\n'.join(systems)}] if systems else []) + conversation, kwargs
