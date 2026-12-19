"""Supplied citation files remain unreviewed evidence, independent of a genome."""

import hashlib
import json
from unittest.mock import patch

from genomi.interfaces import mcp
from tests.support.runtime.genomi import GenomiRuntimeTestCase

OPERATION = "research.inspect_publications"


def article(identity, title="Observation", *, body="", links="", data=""):
    return (
        f"<PubmedArticle><MedlineCitation><PMID>{identity}</PMID>"
        f"<Article><ArticleTitle>{title}</ArticleTitle>{body}</Article>"
        f"<CommentsCorrectionsList>{links}</CommentsCorrectionsList>"
        f"</MedlineCitation><PubmedData>{data}</PubmedData></PubmedArticle>"
    )


def xml(*articles):
    return "<PubmedArticleSet>" + "".join(articles) + "</PubmedArticleSet>"


def export(*results, total=None):
    return json.dumps(
        {
            "hitCount": len(results) if total is None else total,
            "resultList": {"result": list(results)},
        }
    )


class PublicationTests(GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.genomi_home.parent / "literature"

    def call(self, document=None, *, failed=False, operation=OPERATION, **params):
        if operation == OPERATION:
            params["export"] = str(self.path)
        if document is not None:
            self.path.write_bytes(document.encode())
        result = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {"name": operation, "arguments": params},
            }
        )["result"]
        self.assertEqual(bool(result.get("isError")), failed, result)
        value = json.loads(result["content"][0]["text"])
        if not failed and operation == OPERATION:
            env = value["evidence_envelope"]
            self.assertEqual(env["operation"], OPERATION)
            self.assertFalse(env["negative_inference"]["allowed"])
        return value

    def test_source_catalog_and_explicit_file_boundary(self):
        (source,) = self.call(
            operation="research.list_sources", source_id="pubmed_or_primary_literature"
        )["sources"]
        self.assertEqual(source["query_mode"], "implemented_operation")
        self.assertEqual(source["genomi_operations"][:2], ["research.fetch_source_records", OPERATION])
        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("unexpected network access"),
        ):
            result = self.call(xml(article(17)))
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(
            result["evidence_envelope"]["answer_readiness"], "scoped_answer_only"
        )
        self.assertEqual(
            {i["parameter"]: i["value"] for i in result["defaults_applied"]},
            {"offset": 0, "limit": 5, "include_abstracts": False},
        )

    def test_mixed_text_multiple_sections_and_directed_notices(self):
        original = article(
            9,
            "A <i>field</i> survey",
            body="""<PublicationTypeList><PublicationType>Journal Article</PublicationType>
                <PublicationType>Retracted Publication</PublicationType></PublicationTypeList>
                <Abstract><AbstractText Label="North">Water <i>and</i> soil.</AbstractText>
                <AbstractText Label="North">10<sup>3</sup> observations.</AbstractText></Abstract>""",
            links="""<CommentsCorrections RefType="RetractionIn"><PMID>10</PMID></CommentsCorrections>
                <CommentsCorrections RefType="ErratumIn"><RefSource>Corrections 2</RefSource></CommentsCorrections>""",
            data="""<ArticleIdList><ArticleId IdType="doi">10.123/example</ArticleId></ArticleIdList>
                <ReferenceList><Reference><ArticleIdList><ArticleId IdType="pubmed">20</ArticleId></ArticleIdList>
                </Reference></ReferenceList>""",
        )
        correction = article(
            10,
            "Notice",
            links='<CommentsCorrections RefType="RetractionOf"><PMID>9</PMID></CommentsCorrections>',
        )
        result = self.call(xml(original, correction), include_abstracts=True)
        old, notice = result["publications"]
        self.assertEqual(old["title"], "A field survey")
        self.assertEqual(old["doi"], "10.123/example")
        self.assertEqual(
            old["publication_types"], ["Journal Article", "Retracted Publication"]
        )
        self.assertEqual(
            old["abstract_sections"],
            [
                {"label": "North", "text": "Water and soil."},
                {"label": "North", "text": "10<sup>3</sup> observations."},
            ],
        )
        self.assertEqual(
            old["linked_records"],
            [
                {"relation": "RetractionIn", "pmid": "10"},
                {"relation": "ErratumIn", "reference": "Corrections 2"},
            ],
        )
        self.assertEqual(
            notice["linked_records"], [{"relation": "RetractionOf", "pmid": "9"}]
        )
        self.assertEqual(notice["abstract_section_count"], 0)
        empty = self.call(xml(original), pmids=["10", "20"])
        self.assertEqual(empty["coverage_state"], "in_scope_empty")
        self.assertEqual(
            empty["evidence_envelope"]["coverage"]["unmatched_pmids"], ["10", "20"]
        )

    def test_export_page_identity_and_repeated_records(self):
        document = export(
            {"source": "PPR", "id": "42", "title": "Unrelated"},
            {
                "source": "MED",
                "id": "42",
                "title": "First record",
                "abstractText": "<h4>Methods</h4>Long <i>reads</i><h4>Results</h4>p &lt; 0.04",
                "commentCorrectionList": {
                    "commentCorrection": [
                        {
                            "type": "Expression of concern in",
                            "source": "MED",
                            "id": "44",
                        }
                    ]
                },
            },
            {"source": "MED", "id": "42", "title": "Second record"},
            total=400,
        )
        params = {"pmids": ["42", "44"], "limit": 1}
        page = self.call(document, **params)
        coverage = page["evidence_envelope"]["coverage"]
        self.assertEqual(
            coverage["sha256"], hashlib.sha256(document.encode()).hexdigest()
        )
        self.assertEqual(coverage["reported_hits"], 400)
        self.assertEqual(coverage["export_records"], 3)
        self.assertEqual(coverage["matched_records"], 2)
        self.assertEqual(coverage["repeated_pmids"], ["42"])
        self.assertEqual(coverage["unmatched_pmids"], ["44"])
        (row,) = page["publications"]
        self.assertEqual(row["record_number"], 2)
        self.assertEqual(row["abstract_section_count"], 2)
        self.assertEqual(
            row["linked_records"],
            [{"relation": "Expression of concern in", "pmid": "44"}],
        )
        (second,) = self.call(offset=page["next_offset"], **params)["publications"]
        self.assertEqual(second["title"], "Second record")
        self.assertEqual(
            self.call(offset=2, **params)["coverage_state"], "out_of_scope_for_input"
        )
        detailed = self.call(include_abstracts=True, **params)
        self.assertEqual(
            detailed["publications"][0]["abstract_sections"],
            [
                {"label": "Methods", "text": "Long reads"},
                {"label": "Results", "text": "p < 0.04"},
            ],
        )

    def test_lite_metadata_and_integral_numeric_arguments(self):
        result = self.call(
            export(
                {
                    "source": "MED",
                    "id": "101",
                    "title": "Observational study",
                    "journalTitle": "Journal",
                    "pubType": "research-article; review; journal article",
                }
            ),
            limit=1.0,
            offset=0.0,
        )
        (row,) = result["publications"]
        self.assertEqual(row["journal"], "Journal")
        self.assertEqual(
            row["publication_types"], ["research-article", "review", "journal article"]
        )
        self.assertEqual(row["abstract_section_count"], 0)

    def test_last_notice_survives_presentation(self):
        links = [
            {"type": "Comment in", "source": "MED", "id": str(i)} for i in range(1, 31)
        ]
        links[-1]["type"] = "Retraction in"
        page = self.call(
            export(
                {
                    "source": "MED",
                    "id": "31",
                    "title": "Historical analysis",
                    "commentCorrectionList": {"commentCorrection": links},
                }
            )
        )
        shown = page["publications"][0]["linked_records"]
        self.assertEqual(len(shown), 30)
        self.assertEqual(shown[-1], {"relation": "Retraction in", "pmid": "30"})

    def test_bad_input_cannot_become_empty_evidence(self):
        self.assertEqual(self.call()["status"], "source_unavailable")
        for doc in (
            "plain text",
            export(
                {
                    "source": "MED",
                    "id": "42",
                    "title": "Analysis",
                    "commentCorrectionList": {
                        "commentCorrection": [
                            {
                                "source": "MED",
                                "id": "123",
                                "pmid": "456",
                                "type": "Retraction of",
                            }
                        ]
                    },
                }
            ),
            "<PubmedArticleSet>not an export</PubmedArticleSet>",
            "<PubmedArticleSet>",
            "<eFetchResult/>",
            xml("<ERROR/>"),
            xml(
                article(1),
                article(
                    2,
                    data='<ArticleIdList><ArticleId IdType="pubmed">3</ArticleId></ArticleIdList>',
                ),
            ),
            export(
                {"source": "MED", "id": "4", "pmid": "5", "title": "Conflicting IDs"}
            ),
            '{"error":"bad","resultList":{"result":[]},"hitCount":0}',
            '{"resultList":{"result":[]},"hitCount":0,"hitCount":0}',
            '{"hitCount":15}',
            export({"id": "12", "title": "unscoped"}),
            export({"source": "MED", "id": "1", "title": "X"}, total=0),
        ):
            with self.subTest(doc=doc):
                result = self.call(doc)
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
                self.assertEqual(
                    result["evidence_envelope"]["finding_state"], "not_assessed"
                )
        for doc in (xml(), export()):
            self.assertEqual(self.call(doc)["coverage_state"], "in_scope_empty")

    def test_inequalities_and_scientific_notation_are_source_evidence(self):
        text = "0.1<p<0.2 and p>0.02, A<B and C>D, A<B>C, n=10<sup>3</sup>"
        result = self.call(
            export(
                {
                    "source": "MED",
                    "id": "8",
                    "title": "Study",
                    "abstractText": "<h4>Results</h4>" + text + " <b>reported</b>",
                }
            ),
            include_abstracts=True,
        )
        self.assertEqual(
            result["publications"][0]["abstract_sections"],
            [{"label": "Results", "text": text + " reported"}],
        )

    def test_ambiguous_fields_do_not_select_the_first_value(self):
        for record in (
            article("1<sub>00</sub>"),
            article(1, body="<ArticleTitle>Second title</ArticleTitle>"),
            article(
                1,
                links='<CommentsCorrections RefType="ErratumIn"><PMID>3</PMID><PMID>4</PMID></CommentsCorrections>',
            ),
            article(
                1,
                data='<ArticleIdList><ArticleId IdType="doi">10.1/a</ArticleId><ArticleId IdType="doi">10.1/b</ArticleId></ArticleIdList>',
            ),
            article(1).replace("</Article>", "</Article><Article/>"),
        ):
            with self.subTest(record=record):
                result = self.call(xml(record))
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
                self.assertEqual(
                    result["evidence_envelope"]["answer_readiness"], "cannot_answer_yet"
                )

    def test_invalid_selections_rejected(self):
        for params in (
            {"limit": 0},
            {"offset": -1},
            {"pmids": ["0"]},
            {"pmids": ["101\n"]},
            {"pmids": ["1", "1"]},
            {"pmids": []},
        ):
            with self.subTest(params=params):
                self.assertEqual(
                    self.call(failed=True, **params)["error"], "invalid_params"
                )
