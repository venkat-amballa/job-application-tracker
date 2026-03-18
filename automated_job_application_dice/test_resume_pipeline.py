from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from apply_dice import evaluate_job_fit
from apply_dice import detect_submission_outcome
from apply_dice import resume_appears_selected
from resume_matching import ResumeMatcher
from resume_tailoring import extract_top_experience_text, tailor_resume_for_job

RESUME_DIR = BASE_DIR / "Resumes-Flavoured"


class ResumePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.matcher = ResumeMatcher(RESUME_DIR)
        self.temp_dir = Path(tempfile.mkdtemp(prefix="tailored-resume-test-", dir=BASE_DIR))

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_phase1_selects_azure_angular_variant(self) -> None:
        job_title = "Senior Java Full Stack Developer"
        job_text = """
        Looking for a senior full stack Java engineer with Spring Boot microservices, Angular 16,
        TypeScript, NgRx, Azure, AKS, Azure DevOps, REST APIs, Docker, and Kubernetes.
        """

        match = self.matcher.choose_resume(job_title, job_text)

        self.assertIsNotNone(match)
        self.assertEqual("Snr Java Full Stack Developer - Azure - Angular.docx", match.resume_path.name)
        self.assertIn("angular", match.matched_keywords)
        self.assertIn("azure", match.matched_keywords)

    def test_phase1_selects_backend_resume_for_backend_job(self) -> None:
        job_title = "Senior Java Backend Developer"
        job_text = """
        Need a backend-focused Java engineer with Spring Boot, Spring Cloud, Kafka, REST API,
        JPA, Oracle, AWS, Docker, Kubernetes, Jenkins, and JUnit. No frontend framework work.
        """

        match = self.matcher.choose_resume(job_title, job_text)

        self.assertIsNotNone(match)
        self.assertEqual("Senior Java Backend Developer.docx", match.resume_path.name)
        self.assertIn("spring boot", match.matched_keywords)
        self.assertIn("kafka", match.matched_keywords)

    def test_phase2_generates_tailored_copy_and_surfaces_existing_keywords(self) -> None:
        source_resume = RESUME_DIR / "Senior Java Full Stack Developer.docx"
        before_text = extract_top_experience_text(source_resume)
        self.assertNotIn("circleci", before_text.lower())

        result = tailor_resume_for_job(
            source_resume,
            "Senior Java Full Stack Developer",
            """
            Looking for a senior full stack Java engineer with Spring RSocket, CircleCI, SBT,
            Angular, AWS, and Kafka. Resume should show these in recent experience.
            """,
            self.temp_dir,
        )

        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.tailored_path.exists())
        self.assertIn("circleci", [keyword.lower() for keyword in result.inserted_keywords])
        self.assertIn("spring rsocket", [keyword.lower() for keyword in result.inserted_keywords])
        self.assertGreaterEqual(len(set(result.modified_paragraph_indexes)), 2)

        after_text = extract_top_experience_text(result.tailored_path).lower()
        self.assertIn("circleci", after_text)
        self.assertIn("spring rsocket", after_text)

    def test_phase2_backend_resume_adds_multiple_bullets_to_top_three_clients(self) -> None:
        source_resume = RESUME_DIR / "Senior Java Backend Developer.docx"
        original_doc = Document(source_resume)
        original_non_empty = [p.text.strip() for p in original_doc.paragraphs if p.text.strip()]

        result = tailor_resume_for_job(
            source_resume,
            "Senior Java Backend Developer",
            """
            Senior Java backend contract role requiring GCP, CircleCI, GraphQL, Spring RSocket,
            Azure DevOps, Kafka, Docker, and Kubernetes in recent project experience.
            """,
            self.temp_dir,
        )

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(3, len(set(result.modified_paragraph_indexes)))

        tailored_doc = Document(result.tailored_path)
        tailored_non_empty = [p.text.strip() for p in tailored_doc.paragraphs if p.text.strip()]
        original_bullet_count = sum(1 for line in original_non_empty if line.startswith("- "))
        tailored_bullets = [line for line in tailored_non_empty if line.startswith("- ")]
        added_bullets = tailored_bullets[original_bullet_count:]

        self.assertGreaterEqual(len(added_bullets), 9)
        self.assertTrue(any("barclays" in line.lower() for line in added_bullets))
        self.assertTrue(any("cardinal" in line.lower() for line in added_bullets))
        self.assertTrue(any("truist" in line.lower() for line in added_bullets))

    def test_job_filter_rejects_lead_role(self) -> None:
        ok, reason = evaluate_job_fit(
            "Lead Java Architect",
            "Lead architecture role for enterprise modernization with Java and cloud.",
        )
        self.assertFalse(ok)
        self.assertIn("lead/architect/irrelevant", reason)

    def test_job_filter_accepts_c2c_language(self) -> None:
        ok, reason = evaluate_job_fit(
            "Java Developer",
            "Strong Java and Spring Boot role. C2C contract opening with 1099 option.",
        )
        self.assertTrue(ok)
        self.assertEqual("good fit", reason)

    def test_job_filter_rejects_w2_only_language(self) -> None:
        ok, reason = evaluate_job_fit(
            "Java Developer",
            "Strong Java and Spring Boot role. W2 contract only. No C2C or 1099.",
        )
        self.assertFalse(ok)
        self.assertIn("w2-only", reason)

    def test_job_filter_rejects_employee_only_role(self) -> None:
        ok, reason = evaluate_job_fit(
            "Java Full Stack Developer",
            "W2 full time employee role for Java, Spring Boot, REST APIs, Angular, and SQL.",
        )
        self.assertFalse(ok)
        self.assertIn("employee-style role", reason)

    def test_job_filter_accepts_java_contract_role(self) -> None:
        ok, reason = evaluate_job_fit(
            "Java Full Stack Developer",
            "Contract role for Java, Spring Boot, REST APIs, Angular, SQL, and AWS.",
        )
        self.assertTrue(ok)
        self.assertEqual("good fit", reason)

    def test_resume_selection_detects_tailored_resume_by_base_name_tokens(self) -> None:
        tailored_resume = Path(
            "Tailored-Resumes/Snr Java Full Stack Developer - AWS - Angular - tailored - sr-java-developer - 5e8f5e253b.docx"
        )
        page_text = "Selected resume: Snr Java Full Stack Developer AWS Angular"

        self.assertTrue(resume_appears_selected(page_text, tailored_resume))

    def test_resume_selection_does_not_match_generic_resume_language(self) -> None:
        resume_path = RESUME_DIR / "Senior Java Backend Developer.docx"
        page_text = "Resume uploaded successfully. You can replace your existing file."

        self.assertFalse(resume_appears_selected(page_text, resume_path))

    def test_submit_outcome_detects_success_banner(self) -> None:
        outcome = detect_submission_outcome(
            "Thanks for applying. Your application submitted successfully.",
            "https://www.dice.com/jobs",
        )

        self.assertEqual("submitted", outcome)

    def test_submit_outcome_detects_validation_error(self) -> None:
        outcome = detect_submission_outcome(
            "Please complete the required field and upload your resume before continuing.",
            "https://www.dice.com/jobs",
        )

        self.assertEqual("validation-error", outcome)


if __name__ == "__main__":
    unittest.main()
