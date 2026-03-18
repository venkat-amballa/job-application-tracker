from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph

from resume_matching import KEYWORD_ALIASES, extract_ranked_keywords, keyword_present, normalize_text
from resume_text_extraction import extract_resume_text


DEFAULT_OPENAI_MODEL = "gpt-5-mini"
DEFAULT_BULLETS_PER_EXPERIENCE = 3
MAX_MODEL_RESUME_CONTEXT_CHARS = 12000


@dataclass(slots=True)
class ExperienceBlock:
    paragraph_indexes: list[int]
    body_indexes: list[int]
    client_heading: str
    client_name: str
    role_title: str


@dataclass(slots=True)
class TailoredResumeResult:
    source_path: Path
    tailored_path: Path
    inserted_keywords: list[str]
    skipped_keywords: list[str]
    modified_paragraph_indexes: list[int]


def _slugify(value: str) -> str:
    slug = normalize_text(value).replace(" ", "-")
    return slug[:48] or "job"


def _extract_client_name(text: str) -> str:
    cleaned = text.replace("Client:", "", 1).strip()
    before_duration = cleaned.split("Duration", 1)[0].strip()
    first_part = before_duration.split(",", 1)[0].strip()
    return first_part or cleaned


def _find_experience_blocks(document: Document) -> list[ExperienceBlock]:
    blocks: list[ExperienceBlock] = []
    in_work_portfolio = False
    current_indexes: list[int] = []

    for index, paragraph in enumerate(document.paragraphs):
        text = paragraph.text.strip()
        normalized = normalize_text(text)
        if not text:
            continue
        if normalized == "work portfolio":
            in_work_portfolio = True
            continue
        if not in_work_portfolio:
            continue

        if text.startswith("Client:"):
            if current_indexes:
                blocks.append(_build_block(current_indexes, document))
            current_indexes = [index]
            continue

        if current_indexes:
            current_indexes.append(index)

    if current_indexes:
        blocks.append(_build_block(current_indexes, document))
    return blocks


def _build_block(indexes: list[int], document: Document) -> ExperienceBlock:
    non_empty_indexes = [idx for idx in indexes if document.paragraphs[idx].text.strip()]
    body_indexes = non_empty_indexes[3:] if len(non_empty_indexes) > 3 else []
    client_heading = document.paragraphs[non_empty_indexes[0]].text.strip() if non_empty_indexes else ""
    role_title = document.paragraphs[non_empty_indexes[1]].text.strip() if len(non_empty_indexes) > 1 else ""
    return ExperienceBlock(
        paragraph_indexes=non_empty_indexes,
        body_indexes=body_indexes,
        client_heading=client_heading,
        client_name=_extract_client_name(client_heading),
        role_title=role_title,
    )


def extract_top_experience_text(path: Path, limit: int = 3) -> str:
    if path.suffix.lower() != ".docx":
        return extract_resume_text(path)

    document = Document(path)
    blocks = _find_experience_blocks(document)[:limit]
    parts: list[str] = []
    for block in blocks:
        for index in block.body_indexes:
            text = document.paragraphs[index].text.strip()
            if text:
                parts.append(text)
    return "\n".join(parts)


def _select_missing_job_keywords(
    job_title: str,
    job_text: str,
    experience_text: str,
    limit: int = 12,
) -> tuple[list[str], list[str]]:
    requested_keywords = extract_ranked_keywords(f"{job_title}\n{job_text}", limit=20)
    inserted_keywords: list[str] = []
    skipped_keywords: list[str] = []

    for keyword in requested_keywords:
        present_in_experience = keyword_present(experience_text, keyword)
        if keyword not in KEYWORD_ALIASES:
            skipped_keywords.append(keyword)
            continue
        if not present_in_experience:
            inserted_keywords.append(keyword)
        if len(inserted_keywords) >= limit:
            break

    return inserted_keywords, skipped_keywords


def _chunk_keywords(values: list[str], groups: int) -> list[list[str]]:
    if groups <= 0:
        return []
    chunks = [[] for _ in range(groups)]
    for index, value in enumerate(values):
        chunks[index % groups].append(value)
    return chunks


def _extract_json_object(text: str) -> str:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return text
    return text[start:end + 1]


def _format_keyword_phrase(keywords: list[str]) -> str:
    if not keywords:
        return "relevant backend, integration, and platform capabilities"
    if len(keywords) == 1:
        return keywords[0]
    if len(keywords) == 2:
        return f"{keywords[0]} and {keywords[1]}"
    return ", ".join(keywords[:-1]) + f", and {keywords[-1]}"


def _build_keyword_sequence(primary_keywords: list[str], shared_keywords: list[str], count: int) -> list[list[str]]:
    pool = [keyword for keyword in primary_keywords if keyword]
    pool.extend(keyword for keyword in shared_keywords if keyword and keyword not in pool)
    if not pool:
        return [["relevant backend technology"] for _ in range(count)]

    sequences: list[list[str]] = []
    for index in range(count):
        start = (index * 2) % len(pool)
        chunk = [pool[start]]
        if len(pool) > 1:
            chunk.append(pool[(start + 1) % len(pool)])
        sequences.append(chunk)
    return sequences


def _build_resume_context(resume_text: str, blocks: list[ExperienceBlock], document: Document) -> str:
    overview_parts: list[str] = []
    for paragraph in document.paragraphs[:28]:
        text = paragraph.text.strip()
        if text:
            overview_parts.append(text)

    section_parts: list[str] = []
    for block in blocks:
        block_lines = [block.client_heading, block.role_title]
        for index in block.body_indexes[:8]:
            text = document.paragraphs[index].text.strip()
            if text:
                block_lines.append(f"- {text}")
        section_parts.append("\n".join(block_lines))

    context = "\n\n".join(["\n".join(overview_parts), *section_parts]).strip()
    if not context:
        context = resume_text.strip()
    return context[:MAX_MODEL_RESUME_CONTEXT_CHARS]


def _normalize_bullet(text: str) -> str:
    cleaned = " ".join(text.split()).strip()
    cleaned = cleaned.lstrip("-* ").strip()
    return cleaned


def _build_fallback_bullets(
    block: ExperienceBlock,
    assigned_keywords: list[str],
    shared_keywords: list[str],
    job_title: str,
    bullets_per_experience: int,
) -> list[str]:
    keyword_chunks = _build_keyword_sequence(assigned_keywords, shared_keywords, bullets_per_experience)
    client = block.client_name or "the client"
    role = block.role_title or job_title
    templates = [
        "Delivered {role} enhancements for {client} using {keywords}, extending secure microservices and service integrations to align with the target platform roadmap and production support expectations.",
        "Implemented backend workflows for {client} with {keywords}, improving API orchestration, event processing, and deployment readiness across distributed enterprise services.",
        "Strengthened {client} delivery by applying {keywords} to scalable Java services, automated validation, and cloud-aligned release execution for high-volume business operations.",
    ]

    bullets: list[str] = []
    for index in range(bullets_per_experience):
        keywords = keyword_chunks[index] if index < len(keyword_chunks) else []
        keyword_phrase = _format_keyword_phrase(keywords)
        template = templates[index % len(templates)]
        bullets.append(
            template.format(
                role=role,
                client=client,
                keywords=keyword_phrase,
            )
        )
    return bullets


def _generate_ai_bullets(
    job_title: str,
    job_text: str,
    blocks: list[ExperienceBlock],
    document: Document,
    resume_text: str,
    missing_keywords: list[str],
    bullets_per_experience: int,
) -> dict[str, list[str]] | None:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None

    try:
        from openai import OpenAI
    except ImportError:
        return None

    resume_context = _build_resume_context(resume_text, blocks, document)
    requested_sections = [
        {
            "client_name": block.client_name,
            "client_heading": block.client_heading,
            "role_title": block.role_title,
            "existing_bullets": [
                document.paragraphs[index].text.strip()
                for index in block.body_indexes[:8]
                if document.paragraphs[index].text.strip()
            ],
        }
        for block in blocks
    ]
    prompt_payload = {
        "job_title": job_title,
        "job_description": job_text,
        "missing_keywords_to_cover": missing_keywords,
        "bullets_per_experience": bullets_per_experience,
        "resume_context": resume_context,
        "sections": requested_sections,
    }
    system_prompt = (
        "You tailor resume experience bullets for a senior Java backend engineer. "
        "Return valid JSON only. Generate exactly the requested number of bullets per section. "
        "Each bullet must be a single concise sentence, resume-ready, and specific to the client's section. "
        "Do not mention tailoring, keywords, job description matching, or AI. "
        "Do not invent employers, dates, titles, or unrealistic metrics. "
        "Use missing technologies where appropriate, but keep the bullets plausible and aligned with the resume context. "
        "Response schema: {\"sections\": [{\"client_name\": str, \"bullets\": [str, ...]}]}"
    )

    client = OpenAI(api_key=api_key)
    response = client.responses.create(
        model=os.getenv("OPENAI_RESUME_MODEL", DEFAULT_OPENAI_MODEL),
        input=(
            system_prompt
            + "\n\n"
            + json.dumps(prompt_payload, ensure_ascii=False, indent=2)
        ),
    )

    output_text = getattr(response, "output_text", "") or ""
    payload = json.loads(_extract_json_object(output_text))
    raw_sections = payload.get("sections", [])
    if not isinstance(raw_sections, list):
        return None

    bullets_by_client: dict[str, list[str]] = {}
    for section in raw_sections:
        if not isinstance(section, dict):
            continue
        client_name = normalize_text(str(section.get("client_name", "")))
        bullets = section.get("bullets", [])
        if not client_name or not isinstance(bullets, list):
            continue
        cleaned_bullets = [_normalize_bullet(str(bullet)) for bullet in bullets if str(bullet).strip()]
        if cleaned_bullets:
            bullets_by_client[client_name] = cleaned_bullets[:bullets_per_experience]

    return bullets_by_client or None


def _paragraph_style_name(paragraph) -> str | None:
    try:
        return paragraph.style.name
    except Exception:
        return None


def _insert_paragraph_after(paragraph, text: str, style_name: str | None = None) -> Paragraph:
    new_p = OxmlElement("w:p")
    paragraph._p.addnext(new_p)
    new_paragraph = Paragraph(new_p, paragraph._parent)
    if style_name:
        try:
            new_paragraph.style = style_name
        except Exception:
            pass
    new_paragraph.add_run(f"- {text}")
    return new_paragraph


def _insert_generated_bullets(
    document: Document,
    blocks: list[ExperienceBlock],
    bullets_by_client: dict[str, list[str]],
) -> list[int]:
    modified_paragraph_indexes: list[int] = []

    for block in reversed(blocks):
        anchor_index = block.body_indexes[-1] if block.body_indexes else block.paragraph_indexes[-1]
        anchor_paragraph = document.paragraphs[anchor_index]
        style_name = _paragraph_style_name(anchor_paragraph)
        client_key = normalize_text(block.client_name)
        bullets = bullets_by_client.get(client_key, [])
        last_inserted = anchor_paragraph
        for bullet in bullets:
            last_inserted = _insert_paragraph_after(last_inserted, bullet, style_name=style_name)
        if bullets:
            modified_paragraph_indexes.append(anchor_index)

    modified_paragraph_indexes.reverse()
    return modified_paragraph_indexes


def _infer_inserted_keywords_from_bullets(keywords: list[str], bullets_by_client: dict[str, list[str]]) -> list[str]:
    bullet_text = "\n".join(
        bullet
        for bullets in bullets_by_client.values()
        for bullet in bullets
    )
    return [keyword for keyword in keywords if keyword_present(bullet_text, keyword)]


def tailor_resume_for_job(
    source_path: Path,
    job_title: str,
    job_text: str,
    output_dir: Path,
    max_experiences: int = 3,
    max_keywords: int = 9,
    bullets_per_experience: int = DEFAULT_BULLETS_PER_EXPERIENCE,
) -> TailoredResumeResult | None:
    if source_path.suffix.lower() != ".docx":
        return None

    resume_text = extract_resume_text(source_path)
    if not resume_text.strip():
        return None

    document = Document(source_path)
    blocks = _find_experience_blocks(document)[:max_experiences]
    if not blocks:
        return None

    top_experience_parts: list[str] = []
    for block in blocks:
        for index in block.body_indexes:
            text = document.paragraphs[index].text.strip()
            if text:
                top_experience_parts.append(text)

    inserted_keywords, skipped_keywords = _select_missing_job_keywords(
        job_title,
        job_text,
        "\n".join(top_experience_parts),
        limit=max_keywords,
    )
    if not inserted_keywords:
        return None

    ai_bullets = None
    try:
        ai_bullets = _generate_ai_bullets(
            job_title,
            job_text,
            blocks,
            document,
            resume_text,
            inserted_keywords,
            bullets_per_experience,
        )
    except Exception:
        ai_bullets = None

    bullets_by_client: dict[str, list[str]] = {}
    keyword_groups = _chunk_keywords(inserted_keywords, len(blocks))
    for block, assigned_keywords in zip(blocks, keyword_groups):
        client_key = normalize_text(block.client_name)
        generated = (ai_bullets or {}).get(client_key)
        if generated:
            bullets_by_client[client_key] = generated[:bullets_per_experience]
        else:
            bullets_by_client[client_key] = _build_fallback_bullets(
                block,
                assigned_keywords,
                inserted_keywords,
                job_title,
                bullets_per_experience,
            )

    if not any(bullets_by_client.values()):
        return None

    modified_paragraph_indexes = _insert_generated_bullets(document, blocks, bullets_by_client)
    if not modified_paragraph_indexes:
        return None

    output_dir.mkdir(parents=True, exist_ok=True)
    job_hash = hashlib.sha1(f"{job_title}\n{job_text}".encode("utf-8")).hexdigest()[:10]
    output_path = output_dir / f"{source_path.stem} - tailored - {_slugify(job_title)} - {job_hash}.docx"
    document.save(output_path)

    generated_keyword_hits = _infer_inserted_keywords_from_bullets(inserted_keywords, bullets_by_client)
    return TailoredResumeResult(
        source_path=source_path,
        tailored_path=output_path,
        inserted_keywords=generated_keyword_hits or inserted_keywords,
        skipped_keywords=skipped_keywords,
        modified_paragraph_indexes=modified_paragraph_indexes,
    )
