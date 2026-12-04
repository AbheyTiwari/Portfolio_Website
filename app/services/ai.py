import asyncio
from html.parser import HTMLParser
from pathlib import Path

from app.core.config import Settings


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.contacts: list[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self.hidden_depth += 1
        if tag == "a" and not self.hidden_depth:
            href = dict(attrs).get("href", "")
            if href.startswith(("mailto:", "tel:")):
                contact = href.split(":", 1)[1].split("?", 1)[0]
                self.contacts.append(contact)
                self.parts.append(contact)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"} and self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data):
        if not self.hidden_depth and data.strip():
            self.parts.append(data.strip())


def _portfolio_content() -> tuple[str, list[str]]:
    page = Path(__file__).resolve().parents[2] / "app" / "fallback" / "index.html"
    parser = _VisibleText()
    try:
        parser.feed(page.read_text(encoding="utf-8"))
    except OSError:
        return "", []
    return "\n".join(parser.parts), parser.contacts


class AIService:
    def __init__(self, settings: Settings, client=None):
        self.settings = settings
        self.client = client
        if self.client is None and settings.gemini_api_key:
            from google import genai

            self.client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
        portfolio_text, self.contact_links = _portfolio_content()
        self.system_prompt = self._build_prompt(portfolio_text)

    @staticmethod
    def _build_prompt(portfolio_text: str) -> str:
        return f"""You are the AI assistant on a portfolio website. Represent the portfolio owner professionally. Answer accurately using only the published portfolio information below.

{portfolio_text}

Rules:
- Be concise and warm.
- Never invent skills, projects, credentials, or contact information.
- If someone expresses interest in hiring, collaborating, or contacting the owner, acknowledge it and ask for their name and email if not already provided. Say the owner will be notified and end with this exact marker on its own line: [CONTACT_INTENT].
- For details not on the page, say you do not have that detail and offer to pass the question along.
"""

    @property
    def configured(self) -> bool:
        return self.client is not None

    def unavailable_reply(self) -> str:
        contact = " or ".join(self.contact_links)
        if contact:
            return f"AI assistant isn't configured on this deployment. Contact Abhey at {contact}."
        return "The AI assistant is not available right now. Please use the portfolio contact options instead."

    def connection_error_reply(self) -> str:
        contact = " or ".join(self.contact_links)
        if contact:
            return f"Connection issue right now. Reach Abhey at {contact}."
        return "The chat service is temporarily unavailable. Please try again shortly."

    async def reply(self, history: list[dict[str, str]]) -> str:
        if not self.client:
            raise RuntimeError("AI service is not configured")
        from google.genai import types

        contents = [
            types.Content(
                role="model" if item["role"] == "assistant" else "user",
                parts=[types.Part(text=item["text"])],
            )
            for item in history
        ]
        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.settings.gemini_model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=self.system_prompt,
                max_output_tokens=512,
                temperature=0.7,
            ),
        )
        return response.text or ""
