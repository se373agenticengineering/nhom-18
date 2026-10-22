"""Transport adaptation for Gemini's OpenAI-compatible prompt tool mode."""
from agent.llm_client import OpenAICompatClient


class GeminiWebClient(OpenAICompatClient):
    def _request(self, messages, tools):
        messages, kwargs = super()._request(messages, tools)
        # Core adds tool instructions as a second system message. Keep the
        # original instructions and injected memory in the same system message
        # as that schema, so the provider receives one complete system context.
        systems = [m.get('content') or '' for m in messages if m['role'] == 'system']
        conversation = [m for m in messages if m['role'] != 'system']
        return ([{'role': 'system', 'content': '\n\n'.join(systems)}] if systems else []) + conversation, kwargs
