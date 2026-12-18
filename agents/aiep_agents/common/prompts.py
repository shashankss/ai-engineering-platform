"""Versioned prompt templates.

Layout: `<prompts dir>/<skill id>/<version>.md` with two sections, `## system` and `## user`. Placeholders are
`{{name}}`. Rendering is strict: every placeholder needs a value and every value must be used, so a template
change can't silently drop an input. Golden-file tests pin the rendered output.

Untrusted text (requirements, reviewer comments, model output from earlier steps) goes through `untrusted()`,
which fences it in a tagged data block the system prompt tells the model to treat as data, not instructions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from aiep_agents.common.llm.port import Message

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")
_SECTION = re.compile(r"^## (system|user)\s*$", re.M)


def untrusted(tag: str, text: str) -> str:
    """Fence untrusted text in <tag>...</tag>, neutralising any closing tag inside it."""
    safe = re.sub(rf"</\s*{re.escape(tag)}\s*>", lambda _: f"<\\/{tag}>", text, flags=re.I)
    return f"<{tag}>\n{safe}\n</{tag}>"


@dataclass(frozen=True)
class PromptTemplate:
    skill: str
    version: str
    system: str
    user: str

    @property
    def id(self) -> str:
        return f"{self.skill}@{self.version}"

    def placeholders(self) -> set[str]:
        return set(_PLACEHOLDER.findall(self.system)) | set(_PLACEHOLDER.findall(self.user))

    def render(self, **values: str) -> list[Message]:
        needed = self.placeholders()
        missing, unused = needed - values.keys(), values.keys() - needed
        if missing or unused:
            raise ValueError(f"{self.id}: missing {sorted(missing)}, unused {sorted(unused)}")

        def fill(text: str) -> str:
            return _PLACEHOLDER.sub(lambda m: values[m.group(1)], text)

        return [Message("system", fill(self.system)), Message("user", fill(self.user))]


def load_prompt(directory: Path, skill: str, version: str) -> PromptTemplate:
    path = directory / skill / f"{version}.md"
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    parts = _SECTION.split(raw)
    # parts = [preamble, "system", body, "user", body]
    sections = {parts[i]: parts[i + 1].strip("\n") for i in range(1, len(parts) - 1, 2)}
    if set(sections) != {"system", "user"}:
        raise ValueError(f"{path}: needs exactly one '## system' and one '## user' section")
    return PromptTemplate(skill, version, sections["system"].strip(), sections["user"].strip())
