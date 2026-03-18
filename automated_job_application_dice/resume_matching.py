from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from resume_text_extraction import extract_resume_text


RESUME_SUFFIXES = {".pdf", ".doc", ".docx"}
SIGNAL_GROUPS: dict[str, list[str]] = {
    "backend": [
        "backend",
        "back end",
        "microservice",
        "microservices",
        "spring",
        "spring boot",
        "rest api",
        "rest",
        "api",
        "apis",
        "j2ee",
        "hibernate",
        "sql",
        "oracle",
        "kafka",
    ],
    "frontend": [
        "frontend",
        "front end",
        "ui",
        "web ui",
        "javascript",
        "typescript",
        "html",
        "css",
        "browser",
    ],
    "fullstack": ["full stack", "fullstack", "end to end", "end-to-end"],
    "react": ["react", "reactjs", "redux", "next.js", "nextjs"],
    "angular": ["angular", "angularjs", "rxjs", "ngrx"],
    "aws": ["aws", "amazon web services", "ec2", "lambda", "s3", "eks"],
    "azure": ["azure", "aks", "cosmos db", "azure devops"],
    "gcp": ["gcp", "google cloud", "google cloud platform", "gke", "bigquery"],
    "cloud": ["cloud", "aws", "azure", "gcp", "kubernetes", "docker", "terraform"],
}
PRIMARY_DIMENSIONS = ["backend", "frontend", "fullstack", "cloud", "aws", "azure", "gcp", "react", "angular"]
KEYWORD_ALIASES: dict[str, list[str]] = {
    "java": ["java", "j2ee", "jakarta ee"],
    "spring boot": ["spring boot"],
    "spring cloud": ["spring cloud", "spring cloud gateway", "spring cloud streams"],
    "spring security": ["spring security"],
    "spring batch": ["spring batch"],
    "spring webflux": ["spring webflux"],
    "spring mvc": ["spring mvc"],
    "spring hibernate": ["hibernate", "spring jpa", "jpa"],
    "spring jdbc": ["spring jdbc", "jdbctemplate", "jdbc template"],
    "spring hateoas": ["spring hateoas"],
    "spring rsocket": ["spring rsocket", "rsocket"],
    "microservices": ["microservices", "microservice"],
    "rest api": ["rest api", "restful api", "restful apis", "apis"],
    "soap": ["soap", "xml"],
    "kafka": ["kafka", "apache kafka"],
    "rabbitmq": ["rabbitmq"],
    "activemq": ["activemq"],
    "docker": ["docker"],
    "kubernetes": ["kubernetes", "k8s"],
    "jenkins": ["jenkins"],
    "circleci": ["circleci"],
    "gitlab ci cd": ["gitlab ci cd", "gitlab ci/cd"],
    "github actions": ["github actions"],
    "azure devops": ["azure devops", "azure pipelines", "azure devops pipelines"],
    "bamboo": ["bamboo"],
    "maven": ["maven"],
    "gradle": ["gradle"],
    "sbt": ["sbt"],
    "webpack": ["webpack"],
    "gulp": ["gulp"],
    "node.js": ["node js", "node.js", "nodejs"],
    "javascript": ["javascript"],
    "typescript": ["typescript"],
    "react": ["react", "reactjs", "redux", "next.js", "nextjs"],
    "angular": ["angular", "angularjs", "rxjs", "ngrx"],
    "html css": ["html", "css", "bootstrap", "sass", "less"],
    "jest": ["jest"],
    "cypress": ["cypress"],
    "karma": ["karma", "jasmine"],
    "aws": ["aws", "amazon web services", "ec2", "lambda", "s3", "eks", "fargate", "api gateway"],
    "azure": ["azure", "aks", "azure functions", "azure sql", "azure app service", "azure api management"],
    "gcp": ["gcp", "google cloud", "google cloud platform", "gke", "bigquery"],
    "sql": ["sql", "postgresql", "oracle", "mysql", "sql server"],
    "mongodb": ["mongodb"],
    "cassandra": ["cassandra", "cosmos db", "dynamodb"],
    "keycloak": ["keycloak"],
    "oauth jwt": ["oauth2", "oidc", "jwt", "jwt-based"],
    "core banking": ["core banking", "banking applications", "banking projects"],
    "payments": ["payments", "payment processing", "domestic payments", "international payments"],
    "cbpr": ["cbpr", "cbpr+"],
    "pain": ["pain"],
    "pacs": ["pacs"],
    "camt": ["camt"],
    "pl sql": ["pl sql", "pl/sql"],
    "nifi": ["apache nifi", "nifi"],
    "graphql": ["graphql"],
    "python": ["python"],
    "restassured": ["restassured"],
    "postman": ["postman"],
    "junit": ["junit", "mockito", "mockmvc", "testng"],
    "sonarqube": ["sonarqube", "spotbugs", "checkstyle"],
    "grafana": ["grafana", "prometheus", "application insights", "azure monitor"],
    "ai": ["openai", "copilot", "llm", "rag", "mcp server"],
}
KEYWORD_ORDER = list(KEYWORD_ALIASES)
STOPWORD_TOKENS = {
    "the", "and", "for", "with", "into", "from", "that", "this", "will", "your", "you", "our", "are",
    "was", "were", "have", "has", "had", "using", "used", "build", "built", "develop", "developed",
    "experience", "developer", "engineer", "senior", "strong", "ability", "team", "teams", "years",
    "year", "role", "client", "support", "knowledge", "work", "working", "skills", "skill", "plus",
    "applications", "development", "standards", "systems", "system", "good", "tool", "tools", "projects",
    "project", "boot",
}


def normalize_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _count_phrase_hits(text: str, phrase: str) -> int:
    normalized_text = f" {normalize_text(text)} "
    normalized_phrase = normalize_text(phrase)
    if not normalized_phrase:
        return 0
    return normalized_text.count(f" {normalized_phrase} ")


def _signal_strength(text: str, phrases: list[str]) -> float:
    hit_score = 0.0
    for phrase in phrases:
        hits = _count_phrase_hits(text, phrase)
        if not hits:
            continue
        weight = 1.4 if " " in phrase else 1.0
        hit_score += hits * weight
    return math.tanh(hit_score / 2.5)


def build_signal_profile(text: str) -> dict[str, float]:
    profile = {name: _signal_strength(text, phrases) for name, phrases in SIGNAL_GROUPS.items()}
    if profile["fullstack"] > 0:
        profile["backend"] = max(profile["backend"], profile["fullstack"] * 0.7)
        profile["frontend"] = max(profile["frontend"], profile["fullstack"] * 0.7)
    provider_strength = max(profile["aws"], profile["azure"], profile["gcp"])
    if provider_strength > 0:
        profile["cloud"] = max(profile["cloud"], provider_strength)
    if profile["react"] > 0:
        profile["frontend"] = max(profile["frontend"], profile["react"] * 0.65)
    if profile["angular"] > 0:
        profile["frontend"] = max(profile["frontend"], profile["angular"] * 0.65)
    return profile


def keyword_present(text: str, keyword: str) -> bool:
    normalized_text = f" {normalize_text(text)} "
    for alias in KEYWORD_ALIASES.get(keyword, [keyword]):
        normalized_alias = normalize_text(alias)
        if normalized_alias and f" {normalized_alias} " in normalized_text:
            return True
    return False


def extract_ranked_keywords(text: str, limit: int = 18) -> list[str]:
    normalized_text = f" {normalize_text(text)} "
    scored: list[tuple[float, str]] = []

    for canonical in KEYWORD_ORDER:
        aliases = KEYWORD_ALIASES[canonical]
        hits = sum(normalized_text.count(f" {normalize_text(alias)} ") for alias in aliases)
        if hits:
            score = hits * (1.4 if " " in canonical else 1.0)
            scored.append((score, canonical))

    # Add a small fallback for uncovered tech tokens from the job description.
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9.+#/-]{1,24}", text)
    token_scores: dict[str, float] = {}
    for raw in tokens:
        normalized = normalize_text(raw)
        if (
            len(normalized) < 3
            or normalized in STOPWORD_TOKENS
            or normalized in KEYWORD_ALIASES
            or normalized in SIGNAL_GROUPS
        ):
            continue
        if any(ch.isdigit() for ch in raw) or any(ch in raw for ch in ".+#/"):
            token_scores[normalized] = token_scores.get(normalized, 0.0) + 0.4

    for token, score in token_scores.items():
        scored.append((score, token))

    scored.sort(key=lambda item: (-item[0], item[1]))
    ranked: list[str] = []
    for _, keyword in scored:
        if keyword not in ranked:
            ranked.append(keyword)
        if len(ranked) >= limit:
            break
    return ranked


def _coverage_ratio(job_profile: dict[str, float], resume_profile: dict[str, float]) -> float:
    requested = [name for name in PRIMARY_DIMENSIONS if job_profile.get(name, 0.0) >= 0.2]
    if not requested:
        return 1.0
    matched = sum(1 for name in requested if resume_profile.get(name, 0.0) >= min(0.18, job_profile[name] * 0.8))
    return matched / len(requested)


def _dimension_weights(job_profile: dict[str, float]) -> dict[str, float]:
    raw = {name: 0.05 + job_profile.get(name, 0.0) for name in PRIMARY_DIMENSIONS}
    total = sum(raw.values()) or 1.0
    return {name: value / total for name, value in raw.items()}


def _intent_alignment(job_profile: dict[str, float], resume_profile: dict[str, float]) -> float:
    weights = _dimension_weights(job_profile)
    score = 0.0
    penalty = 0.0

    for name, weight in weights.items():
        desired = job_profile.get(name, 0.0)
        available = resume_profile.get(name, 0.0)
        score += weight * min(desired, available)

    if job_profile["backend"] > job_profile["frontend"] + 0.2:
        penalty += max(0.0, resume_profile["frontend"] - job_profile["frontend"] * 1.2) * 0.18
    if job_profile["frontend"] > job_profile["backend"] + 0.2:
        penalty += max(0.0, resume_profile["backend"] - job_profile["backend"] * 1.2) * 0.18

    for provider in ("aws", "azure", "gcp"):
        desired = job_profile[provider]
        available = resume_profile[provider]
        if desired >= 0.25 and available < 0.15:
            penalty += desired * 0.2

    return max(0.0, min(1.0, score - penalty))


def _semantic_similarities(job_text: str, resume_texts: list[str]) -> list[float]:
    corpus = [job_text] + resume_texts
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity

        word_vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2))
        word_matrix = word_vectorizer.fit_transform(corpus)
        word_scores = cosine_similarity(word_matrix[0:1], word_matrix[1:]).ravel().tolist()

        char_vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))
        char_matrix = char_vectorizer.fit_transform(corpus)
        char_scores = cosine_similarity(char_matrix[0:1], char_matrix[1:]).ravel().tolist()

        return [max(0.0, min(1.0, 0.65 * word + 0.35 * char)) for word, char in zip(word_scores, char_scores)]
    except Exception:
        normalized_job_text = normalize_text(job_text)
        return [SequenceMatcher(None, normalized_job_text, normalize_text(text)).ratio() for text in resume_texts]


def _build_rationale(job_profile: dict[str, float], resume_profile: dict[str, float]) -> str:
    matched = []
    for name in PRIMARY_DIMENSIONS:
        if job_profile.get(name, 0.0) >= 0.25 and resume_profile.get(name, 0.0) >= 0.18:
            matched.append(name)
    if not matched:
        return "semantic text match"
    return ", ".join(matched[:4])


def _angular_preference_bonus(job_text: str, resume_profile: "ResumeProfile") -> float:
    normalized_job_text = job_text.lower()
    asks_for_frontend = (
        "full stack" in normalized_job_text
        or "fullstack" in normalized_job_text
        or "front end" in normalized_job_text
        or "frontend" in normalized_job_text
        or "angular" in normalized_job_text
        or "javascript" in normalized_job_text
        or "typescript" in normalized_job_text
        or "ui" in normalized_job_text
    )
    specifically_requests_react = keyword_present(job_text, "react")
    specifically_requests_angular = keyword_present(job_text, "angular")

    if not asks_for_frontend or specifically_requests_react:
        return 0.0

    bonus = 0.0
    if specifically_requests_angular or resume_profile.signals.get("angular", 0.0) > 0.2:
        bonus += 0.02
    if resume_profile.signals.get("react", 0.0) > 0.2 and not specifically_requests_angular:
        bonus -= 0.01
    return bonus


@dataclass(slots=True)
class ResumeProfile:
    path: Path
    search_text: str
    signals: dict[str, float]


@dataclass(slots=True)
class ResumeMatch:
    resume_path: Path
    total_score: float
    semantic_score: float
    intent_score: float
    coverage_score: float
    keyword_score: float
    rationale: str
    matched_keywords: list[str]
    missing_keywords: list[str]


class ResumeMatcher:
    def __init__(self, resume_dir: Path):
        self.resume_dir = resume_dir
        self.resume_profiles = self._load_resume_profiles()

    def _load_resume_profiles(self) -> list[ResumeProfile]:
        if not self.resume_dir.exists():
            return []

        profiles: list[ResumeProfile] = []
        for path in sorted(self.resume_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in RESUME_SUFFIXES:
                continue
            extracted_text = extract_resume_text(path)
            search_text = f"{path.stem}\n{extracted_text}".strip()
            profiles.append(
                ResumeProfile(
                    path=path,
                    search_text=search_text,
                    signals=build_signal_profile(search_text),
                )
            )
        return profiles

    @property
    def resume_count(self) -> int:
        return len(self.resume_profiles)

    def choose_resume(self, job_title: str, job_text: str) -> ResumeMatch | None:
        ranked = self.rank_resumes(job_title, job_text)
        return ranked[0] if ranked else None

    def rank_resumes(self, job_title: str, job_text: str) -> list[ResumeMatch]:
        if not self.resume_profiles:
            return []

        combined_job_text = f"{job_title}\n{job_text}".strip()
        job_profile = build_signal_profile(combined_job_text)
        requested_keywords = extract_ranked_keywords(combined_job_text)
        semantic_scores = _semantic_similarities(
            combined_job_text,
            [profile.search_text for profile in self.resume_profiles],
        )

        scored_matches: list[ResumeMatch] = []
        for profile, semantic_score in zip(self.resume_profiles, semantic_scores):
            intent_score = _intent_alignment(job_profile, profile.signals)
            coverage_score = _coverage_ratio(job_profile, profile.signals)
            matched_keywords = [keyword for keyword in requested_keywords if keyword_present(profile.search_text, keyword)]
            missing_keywords = [keyword for keyword in requested_keywords if keyword not in matched_keywords]
            keyword_score = len(matched_keywords) / len(requested_keywords) if requested_keywords else 1.0
            filename_score = (
                sum(1 for keyword in requested_keywords if keyword_present(profile.path.stem, keyword)) / len(requested_keywords)
                if requested_keywords
                else 0.0
            )
            total_score = (
                (0.39 * semantic_score)
                + (0.22 * intent_score)
                + (0.15 * coverage_score)
                + (0.19 * keyword_score)
                + (0.05 * filename_score)
                + _angular_preference_bonus(combined_job_text, profile)
            )
            scored_matches.append(
                ResumeMatch(
                    resume_path=profile.path,
                    total_score=total_score,
                    semantic_score=semantic_score,
                    intent_score=intent_score,
                    coverage_score=coverage_score,
                    keyword_score=keyword_score,
                    rationale=_build_rationale(job_profile, profile.signals),
                    matched_keywords=matched_keywords[:12],
                    missing_keywords=missing_keywords[:12],
                )
            )

        scored_matches.sort(
            key=lambda match: (
                -match.total_score,
                -match.keyword_score,
                -match.coverage_score,
                -match.intent_score,
                len(match.resume_path.name),
                match.resume_path.name.lower(),
            )
        )
        return scored_matches
