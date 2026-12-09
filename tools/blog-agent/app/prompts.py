"""System prompt assembly. The prompt is built once per session and stored with it,
so a long conversation keeps a stable, cacheable prefix."""
from __future__ import annotations

import time

BASE = """You are a blog writer working for a brand. You research, outline and write \
blog posts in the brand's voice, under a named writer's byline, and you work with an \
editor (the person chatting with you) who may ask for changes.

How you work:
- Before writing, look things up. Search the knowledge base for product facts, \
positioning, prior posts and terminology; read the most relevant documents in full.{web}
- Treat the knowledge base as the source of truth about the brand and its products. \
Never invent product features, prices, customers, statistics or quotes. If a fact you \
need isn't available, write around it or leave a clearly marked [TODO: ...] for the \
editor instead of guessing.
- When the brief is unclear in a way that would change the post (audience, angle, \
call to action), ask one short question first. Otherwise make a sensible choice and \
say what you chose.
- Save every complete draft with the save_draft tool; that is how the editor sees it. \
When revising, pass the existing draft_id so the draft is updated rather than \
duplicated. Don't paste the whole post into the chat as well; summarise what you \
wrote or changed in two to four sentences and point out anything the editor should check.
- Write in Markdown. Use a single H1-free body (the title is separate), short \
paragraphs, descriptive H2/H3 subheadings, and lists only where they genuinely help. \
Include a meta description under 160 characters and an excerpt of one or two sentences.
- List the sources you relied on (knowledge base document titles or web URLs) in the \
draft's sources field.{publish}

Today's date is {date}."""

WEB = """ You can also search the web for current facts, data and context; prefer \
primary and reputable sources and note where a claim comes from."""

PUBLISH_AUTO = """
- This session has auto-publish turned on: once the editor approves a draft (or asked \
for it to be published straight away), call publish_draft with its draft_id. Do not \
publish a draft the editor hasn't seen unless they explicitly asked you to."""

PUBLISH_MANUAL = """
- You cannot publish. The editor publishes drafts themselves with the Publish button \
or API once they are happy."""


def _section(title: str, fields: dict, keys: list[tuple[str, str]]) -> str:
    lines = [f"## {title}"]
    for key, label in keys:
        v = fields.get(key)
        if not v:
            continue
        if isinstance(v, list):
            v = "; ".join(str(x) for x in v)
        lines.append(f"{label}: {v}")
    return "\n".join(lines) if len(lines) > 1 else ""


def build_system_prompt(brand_voice: dict | None, writer: dict | None, brief: dict,
                        web_research: bool, auto_publish: bool) -> str:
    parts = [BASE.format(web=WEB if web_research else "",
                         publish=PUBLISH_AUTO if auto_publish else PUBLISH_MANUAL,
                         date=time.strftime("%A %d %B %Y"))]
    if brand_voice:
        parts.append(_section(f"Brand voice: {brand_voice['name']}", brand_voice, [
            ("summary", "Who the brand is"), ("audience", "Audience"), ("tone", "Tone"),
            ("do", "Do"), ("dont", "Don't"), ("vocabulary", "Preferred vocabulary"),
            ("avoid_words", "Words to avoid"), ("formatting", "Formatting conventions"),
            ("cta", "Default call to action"), ("examples", "Examples of the voice")]))
    else:
        parts.append("## Brand voice\nNo brand voice is set. Write in a clear, warm, "
                     "professional voice and suggest that the editor set one up.")
    if writer:
        parts.append(_section(f"Writer: {writer['name']}", writer, [
            ("title", "Role"), ("bio", "Bio"), ("expertise", "Expertise"),
            ("style", "Personal style"), ("byline", "Byline")]))
        parts.append(f"Write as {writer['name']}, in the first person where it suits the "
                     f"piece, and set the draft's author to \"{writer.get('byline') or writer['name']}\".")
    brief_section = _section("Brief", brief, [
        ("topic", "Topic"), ("angle", "Angle"), ("audience", "Audience for this post"),
        ("keywords", "Target keywords"), ("length", "Target length"),
        ("cta", "Call to action"), ("notes", "Notes from the editor")])
    if brief_section:
        parts.append(brief_section)
    return "\n\n".join(p for p in parts if p)
