import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from evidence_ai.answering import generate_answer
from evidence_ai.config import Settings
from evidence_ai.evidence import citation_indexes, validate_answer_citations
from evidence_ai.retrieval import RetrievedChunk


def evidence(page_from: int = 3, page_to: int = 3) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id="0f55cf56-09ff-4727-9209-77be7cd2a01d",
        document_id="62ad4516-f499-4802-a2e3-2bacc7f7aa11",
        document="Depth Paper",
        section="Method",
        page_from=page_from,
        page_to=page_to,
        text="The scale invariant loss improves monocular depth estimation.",
        score=0.9,
        document_page_count=10,
    )


class EvidenceTests(unittest.TestCase):
    def test_extracts_unique_citation_numbers(self):
        self.assertEqual(
            citation_indexes("Claim [S2] and [s1], repeated [S2]."), [1, 2]
        )

    def test_rejects_missing_citation(self):
        check = validate_answer_citations("Unsupported answer", [evidence()])
        self.assertFalse(check.accepted)
        self.assertIn("引用", check.reason or "")

    def test_rejects_unknown_source_number(self):
        check = validate_answer_citations("Claim [S2]", [evidence()])
        self.assertFalse(check.accepted)
        self.assertIn("不存在", check.reason or "")

    def test_accepts_valid_page_backed_source(self):
        check = validate_answer_citations("The loss improves depth [S1]", [evidence()])
        self.assertTrue(check.accepted)
        self.assertEqual(check.cited_indexes, [1])

    def test_warns_when_source_crosses_pages(self):
        check = validate_answer_citations("Claim [S1]", [evidence(3, 4)])
        self.assertTrue(check.accepted)
        self.assertTrue(check.warnings)

    def test_rejects_source_beyond_document_page_count(self):
        check = validate_answer_citations("Claim [S1]", [evidence(11, 11)])
        self.assertFalse(check.accepted)
        self.assertIn("文档页数", check.reason or "")

    def test_llm_cannot_reference_an_unknown_source(self):
        def respond(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": '{"answer":"Invented [S2]",'
                                '"cited_indexes":[2]}'
                            }
                        }
                    ]
                },
            )

        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch("evidence_ai.answering.httpx.Client", return_value=client):
            with self.assertRaisesRegex(RuntimeError, "不存在"):
                generate_answer(
                    "What is the method?",
                    [evidence()],
                    Settings(llm_base_url="http://example.test/v1", llm_model="test"),
                )

    def test_citation_checks_saved_markdown_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "paper.md"
            text = "The method predicts depth."
            path.write_text(f"<!-- pdf-page: 3 -->\n{text}\n", encoding="utf-8")
            item = evidence()
            item.text = text
            item.content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            item.markdown_path = str(path)
            item.markdown_line_from = 2
            item.markdown_line_to = 2
            self.assertTrue(validate_answer_citations("Claim [S1]", [item]).accepted)
            path.write_text("<!-- pdf-page: 3 -->\nDifferent text.\n", encoding="utf-8")
            check = validate_answer_citations("Claim [S1]", [item])
            self.assertFalse(check.accepted)
            self.assertIn("Markdown", check.reason or "")


if __name__ == "__main__":
    unittest.main()
