import asyncio
from pathlib import Path
import re

from app.core.config import Settings


KNOWLEDGE_PATH = Path(__file__).resolve().parents[1] / "data" / "knowledge.md"


def _load_knowledge() -> str:
    try:
        return KNOWLEDGE_PATH.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError("Curated AI knowledge file could not be loaded.") from exc


class AIService:
    def __init__(self, settings: Settings, client=None):
        self.settings = settings
        self.client = client
        if self.client is None and settings.gemini_api_key:
            from google import genai

            self.client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
        self.knowledge_text = _load_knowledge()
        self.contact_email = self._contact_value("EMAIL")
        self.contact_phone = self._contact_value("PHONE")
        self.system_prompt = self._build_prompt(self.knowledge_text)

    def _contact_value(self, label: str) -> str:
        match = re.search(rf"^{label}:\s*(.+)$", self.knowledge_text, re.MULTILINE)
        return match.group(1).strip() if match else ""

    @staticmethod
    def _build_prompt(knowledge: str) -> str:
        return f"""You are the AI assistant on Abhey Tiwari's portfolio website.
Represent Abhey professionally. Answer questions about his skills, projects,
and experience accurately using only the information below.

{knowledge}

RULES:
1. Be concise — under 120 words unless a technical question needs more.
2. Be warm and professional — like a sharp executive assistant.
3. Never invent skills, projects, or credentials not listed above.
4. If someone expresses interest in hiring, collaborating, or contacting Abhey:
   - Acknowledge their interest warmly
   - Ask for their name and email if not provided
   - Tell them Abhey will be notified immediately
   - End your reply with this exact marker on its own line: [CONTACT_INTENT]
5. For anything not in the resume, say you don't have that detail but offer
   to pass the question to Abhey directly.
"""

    @property
    def configured(self) -> bool:
        return self.client is not None

    def unavailable_reply(self) -> str:
        if self.contact_email:
            return f"AI assistant isn't configured on this deployment. Contact Abhey at {self.contact_email}"
        return "AI assistant isn't configured on this deployment. Please use the portfolio contact options."

    def connection_error_reply(self) -> str:
        if self.contact_email and self.contact_phone:
            return f"Connection issue right now. Reach Abhey at {self.contact_email} or {self.contact_phone}."
        if self.contact_email:
            return f"Connection issue right now. Reach Abhey at {self.contact_email}."
        return "Connection issue right now. Please try again shortly."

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
