"""Plain-English briefing from the latest recorded commits."""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from prism.core.explainer import (
    LARGE_CHANGE_LINES,
    AreaRule,
    CommitFacts,
    area_for,
    categorise,
    clean_model_text,
    deterministic,
    is_current_stamp,
    touches_security,
)
from prism.logging_config import get_logger

logger = get_logger("prism.digest")

MAX_CHANGE_ITEMS = 8
MAX_WATCH_ITEMS = 4
_CACHE_TTL_SECONDS = 900.0
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@dataclass
class AreaSummary:
    name: str
    count: int
    visible: bool


@dataclass
class WatchItem:
    sha: str
    text: str
    reason: str


@dataclass
class Digest:
    since: str | None
    until: str | None
    commit_count: int
    author_count: int
    authors: list[str]
    additions: int
    deletions: int
    files_touched: int
    what_happened: str
    what_changed: list[str]
    why_it_matters: str | None
    behind_the_scenes: str | None
    worth_checking: list[WatchItem]
    main_areas: list[str]
    areas: list[AreaSummary]
    used_llm: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _join(items: list[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def _first_sentence(text: str) -> str:
    text = " ".join(text.split())
    stop = text.find(". ")
    return text[: stop + 1] if stop != -1 else text


def _plain_line(facts: CommitFacts) -> str:
    return _first_sentence(facts.current_explanation or deterministic(facts))


def _representative(group: list[CommitFacts]) -> CommitFacts:
    for facts in group:
        if not facts.is_merge:
            return facts
    return group[0]


def collect_facts(commits: list[Any]) -> list[CommitFacts]:
    return [CommitFacts.from_commit(commit) for commit in commits]


def _group(facts: list[CommitFacts]) -> list[tuple[AreaRule, list[CommitFacts]]]:
    groups: dict[str, tuple[AreaRule, list[CommitFacts]]] = {}
    for facts in facts:
        area = area_for(facts.files)
        groups.setdefault(area.key, (area, []))[1].append(facts)
    return sorted(groups.values(), key=lambda pair: len(pair[1]), reverse=True)


def _why_it_matters(
    visible: list[tuple[AreaRule, list[CommitFacts]]],
) -> str | None:
    if not visible:
        return None
    kinds = [categorise(facts) for _, group in visible for facts in group]
    fixes = kinds.count("bug fix")
    features = kinds.count("new feature")
    if fixes and features:
        return (
            "Part of this work addresses problems people may have encountered, and "
            "part of it adds something new for them to use."
        )
    if fixes:
        return "This work addresses problems people may have encountered while using the product."
    if features:
        return "This work adds capabilities people did not have before."
    return "These changes alter how the affected parts of the product behave in specific situations."


def _behind_the_scenes(
    hidden: list[tuple[AreaRule, list[CommitFacts]]],
    has_visible: bool,
) -> str | None:
    if not hidden:
        return None
    lines: list[str] = []
    for _, group in hidden:
        line = _plain_line(_representative(group))
        if line and line not in lines:
            lines.append(line)
        if len(lines) == 2:
            break
    if not lines:
        return None
    lead = "Other recorded changes: " if has_visible else ""
    return lead + " ".join(lines)


def _worth_checking(facts: list[CommitFacts]) -> list[WatchItem]:
    items: list[WatchItem] = []
    for item in facts:
        if touches_security(item):
            reason = (
                "it changes who is allowed in or what they can access, so it "
                "deserves a careful look"
            )
        elif item.line_count > LARGE_CHANGE_LINES:
            reason = (
                f"it is a very large change (around {item.line_count:,} lines), "
                "which is harder to check"
            )
        else:
            continue
        items.append(WatchItem(sha=item.sha[:12], text=_plain_line(item), reason=reason))
        if len(items) >= MAX_WATCH_ITEMS:
            break
    return items


def build_structure(facts: list[CommitFacts]) -> dict[str, Any]:
    groups = _group(facts)
    visible = [(area, group) for area, group in groups if area.visible]
    hidden = [(area, group) for area, group in groups if not area.visible]

    what_changed: list[str] = []
    seen: set[str] = set()
    for item in facts:
        line = _plain_line(item)
        key = line.casefold()
        if line and key not in seen:
            what_changed.append(line)
            seen.add(key)
        if len(what_changed) >= MAX_CHANGE_ITEMS:
            break

    return {
        "what_changed": what_changed,
        "why_it_matters": _why_it_matters(visible),
        "behind_the_scenes": _behind_the_scenes(hidden, bool(visible)),
        "worth_checking": _worth_checking(facts),
        "main_areas": [area.noun for area, _ in groups[:2]],
    }


def _date_label(dt: datetime) -> str:
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"


def _period(since: datetime | None, until: datetime | None) -> str:
    if since is None or until is None:
        return "in the recorded history"
    if _as_utc(since).date() == _as_utc(until).date():
        return f"on {_date_label(_as_utc(until))}"
    return f"from {_date_label(_as_utc(since))} to {_date_label(_as_utc(until))}"


def deterministic_overview(
    facts: list[CommitFacts],
    structure: dict[str, Any],
    since: datetime | None,
    until: datetime | None,
) -> str:
    if not facts:
        return "No commits have been recorded for this branch yet."

    authors = {facts.author_name for facts in facts if facts.author_name}
    who = "one person" if len(authors) <= 1 else f"{len(authors)} people"
    if len(facts) == 1:
        lead = f"The latest recorded change was made {_period(since, until)} by {who}."
    else:
        lead = (
            f"The latest {len(facts)} recorded changes were made "
            f"{_period(since, until)} by {who}."
        )

    areas = structure["main_areas"]
    if not areas:
        return lead
    if len(areas) == 1:
        return f"{lead} It touches {areas[0]}."
    return f"{lead} They touch {_join(areas)}."


async def polish(overview: str, provider: Any) -> tuple[str, bool]:
    try:
        response = await provider.generate(
            f"""Rewrite this status note for someone who has never written code.

NOTE: {overview}

RULES:
- Keep every number, date, and fact exactly as it is. Do not add claims.
- 2-3 short sentences, everyday English, no jargon, no markdown, no bullet points.
- Never use the words repository, commit, merge, branch, pipeline, deploy, API or file.
- Do not promise faster speed, better performance or improved stability unless the note says so.
- If the note says no commits are recorded, say that plainly and stop there.""",
            system_prompt=(
                "You rewrite status notes for an adult who does not work in technology. "
                "You keep every fact and number, use plain everyday English, and never "
                "add claims that are not in the note."
            ),
            temperature=0.3,
        )
        text = clean_model_text(response.text) if response.success else ""
        if len(text) > 40 and "\n-" not in text and not text.lstrip().startswith("{"):
            return text, True
    except Exception as exc:
        logger.debug("digest_polish_failed", error=str(exc))
    return overview, False


def assemble(
    facts: list[CommitFacts],
    structure: dict[str, Any],
    overview: str,
    since: datetime | None,
    until: datetime | None,
    used_llm: bool,
) -> Digest:
    authors = sorted({facts.author_name for facts in facts if facts.author_name})
    files: set[str] = set()
    for item in facts:
        files.update(item.files)
    groups = _group(facts)
    return Digest(
        since=since.isoformat() if since else None,
        until=until.isoformat() if until else None,
        commit_count=len(facts),
        author_count=len(authors),
        authors=authors[:10],
        additions=sum(facts.additions for facts in facts),
        deletions=sum(facts.deletions for facts in facts),
        files_touched=len(files),
        what_happened=overview,
        what_changed=structure["what_changed"],
        why_it_matters=structure["why_it_matters"],
        behind_the_scenes=structure["behind_the_scenes"],
        worth_checking=structure["worth_checking"],
        main_areas=structure["main_areas"],
        areas=[
            AreaSummary(name=area.noun, count=len(group), visible=area.visible)
            for area, group in groups
        ],
        used_llm=used_llm,
    )


def _digest_cache_key(
    repo_id: str,
    commits: list[Any],
    explained: int,
    branch: str | None,
) -> str:
    commit_set = "\0".join(commit.sha for commit in commits)
    scope = hashlib.sha256(
        f"{branch or ''}\0{commit_set}".encode("utf-8")
    ).hexdigest()
    return f"v3:{repo_id}:{explained}:{scope}"


def _cached_digest(key: str) -> Digest | None:
    hit = _cache.get(key)
    if not hit:
        return None
    if time.monotonic() - hit[0] >= _CACHE_TTL_SECONDS:
        _cache.pop(key, None)
        return None
    try:
        return Digest(**hit[1])
    except (TypeError, ValueError):
        _cache.pop(key, None)
        return None


async def generate_digest(
    commits: list[Any],
    *,
    repo_id: str,
    provider: Any,
    use_cache: bool = True,
    allow_llm: bool = True,
    branch: str | None = None,
) -> Digest:
    """Summarise the supplied recorded commits without implying they are recent."""
    facts = await asyncio.to_thread(collect_facts, commits)
    explained = sum(
        1
        for commit in commits
        if is_current_stamp(getattr(commit, "explanation_model", None))
    )
    key = _digest_cache_key(repo_id, commits, explained, branch)
    if use_cache:
        hit = _cached_digest(key)
        if hit is not None:
            return hit

    dates = sorted(_as_utc(facts.committed_at) for facts in facts if facts.committed_at)
    since = dates[0] if dates else None
    until = dates[-1] if dates else None
    structure = await asyncio.to_thread(build_structure, facts)
    overview = await asyncio.to_thread(
        deterministic_overview, facts, structure, since, until
    )
    polished, used_llm = (
        await polish(overview, provider) if facts and allow_llm else (overview, False)
    )
    digest = await asyncio.to_thread(
        assemble, facts, structure, polished, since, until, used_llm
    )

    if use_cache:
        _cache[key] = (time.monotonic(), digest.to_dict())
    return digest
