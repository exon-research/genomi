"""Read citation identities and evidence from user-supplied bibliographic exports."""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Any
from xml.etree import ElementTree as ET

Record = dict[str, Any]


def _fields(**values: Any) -> Record:
    return {k: v for k, v in values.items() if v not in (None, "", [])}


def _text(value: object, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError("invalid_text")
    value.encode("utf-8")
    return value.strip()


def _pmid(value: object) -> str:
    token = _text(value)
    if not re.fullmatch(r"[1-9][0-9]{0,9}", token):
        raise ValueError("invalid_pmid")
    return token


def _content(node: ET.Element | None) -> str:
    if node is None:
        return ""
    # Keep scientific notation distinct from adjacent digits in mixed text.
    parts = [node.text or ""]
    for child in node:
        value = _content(child)
        if child.tag in ("sup", "sub"):
            value = f"<{child.tag}>{value}</{child.tag}>"
        parts.extend((value, child.tail or ""))
    return "".join(parts)


def _single(parent: ET.Element, name: str) -> ET.Element:
    children = parent.findall(name)
    if len(children) != 1:
        raise ValueError("ambiguous_field")
    return children[0]


def _identifier(node: ET.Element) -> str:
    if len(node):
        raise ValueError("invalid_identifier")
    return _text(node.text, required=True)


def _identifier_value(nodes: list[ET.Element]) -> str | None:
    values = [_identifier(n) for n in nodes]
    if len({v.casefold() for v in values}) > 1:
        raise ValueError("conflicting_identifiers")
    return values[0] if values else None


def _pubmed(record: ET.Element) -> Record:
    if record.tag != "PubmedArticle":
        raise ValueError("unsupported_pubmed_record")
    citation = _single(record, "MedlineCitation")
    pmid = _pmid(_identifier(_single(citation, "PMID")))
    article = _single(citation, "Article")
    identifiers = record.findall("PubmedData/ArticleIdList/ArticleId")
    if any(
        _pmid(_identifier(i)) != pmid
        for i in identifiers
        if i.get("IdType") == "pubmed"
    ):
        raise ValueError("identity_mismatch")
    dois = [i for i in identifiers if i.get("IdType") == "doi"]
    dois.extend(
        i
        for i in article.findall("ELocationID[@EIdType='doi']")
        if i.get("ValidYN", "Y") == "Y"
    )
    date = "Journal/JournalIssue/PubDate/"
    sections = [
        _fields(
            label=s.get("Label"),
            category=s.get("NlmCategory"),
            text=_content(s).strip(),
        )
        for s in article.findall("Abstract/AbstractText")
    ]
    links = [
        _fields(
            relation=_text(link.get("RefType"), required=True),
            pmid=_pmid(_identifier(_single(link, "PMID")))
            if link.find("PMID") is not None
            else None,
            reference=link.findtext("RefSource"),
            note=link.findtext("Note"),
        )
        for link in citation.findall("CommentsCorrectionsList/CommentsCorrections")
    ]
    return _fields(
        pmid=pmid,
        title=_text(_content(_single(article, "ArticleTitle")), required=True),
        doi=_identifier_value(dois),
        pmcid=_identifier_value([i for i in identifiers if i.get("IdType") == "pmc"]),
        journal=article.findtext("Journal/Title"),
        publication_year=article.findtext(date + "Year")
        or article.findtext("ArticleDate/Year"),
        medline_date=article.findtext(date + "MedlineDate"),
        publication_types=[
            _text(item.text, required=True)
            for item in article.findall("PublicationTypeList/PublicationType")
        ],
        linked_records=links,
        abstract_sections=[s for s in sections if s.get("text")],
    )


# Limit formatting to literal publisher tags. General HTML parsing can eat
# comparisons such as "0.1<p<0.2 and p>0.02" as a single start tag.
_HEADING = re.compile(r"<(h[1-6])>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_FORMATTING = re.compile(r"</?(b|i|em|strong|u|p|li)>", re.IGNORECASE)
_ENTITY = re.compile(r"&(?:#[0-9]+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);")


def _inline(text: str) -> str:
    # Strip matched formatting only. A standalone <B> or <p> may be data.
    text = _BREAK.sub("\n", text)
    opened: dict[str, list[int]] = {}
    paired: set[int] = set()
    for token in _FORMATTING.finditer(text):
        stack = opened.setdefault(token[1].lower(), [])
        if token[0].startswith("</"):
            if stack:
                paired.update((stack.pop(), token.start()))
        else:
            stack.append(token.start())

    def render(match: re.Match) -> str:
        if match.start() not in paired:
            return match[0]
        return "\n" if match[1].lower() in ("p", "li") else ""

    text = _FORMATTING.sub(render, text)
    return _ENTITY.sub(lambda match: unescape(match[0]), text).strip()


def _abstract(text: str) -> list[Record]:
    sections = []
    start, label = 0, ""
    for heading in _HEADING.finditer(text):
        body = _inline(text[start : heading.start()])
        if body:
            sections.append(_fields(label=label, text=body))
        label = _inline(heading[2])
        start = heading.end()
    body = _inline(text[start:])
    if body:
        sections.append(_fields(label=label, text=body))
    return sections


def _array(parent: Record, key: str) -> list:
    values = parent.get(key, [])
    if not isinstance(values, list):
        raise ValueError("invalid_list")
    return values


def _europe_pmc(record: Record) -> Record:
    source = _text(record["source"], required=True)
    identifier = _text(record["id"], required=True)
    identity = {"source": source, "id": identifier}
    if source == "MED":
        if _pmid(identifier) != _pmid(record.get("pmid", identifier)):
            raise ValueError("identity_mismatch")
        identity = {"pmid": identifier}
    links = []
    for entry in _array(record.get("commentCorrectionList", {}), "commentCorrection"):
        link_id = _text(entry.get("id"))
        link_source = _text(entry.get("source"))
        related = _fields(source=link_source, id=link_id)
        if link_source == "MED" and (link_id or "pmid" in entry):
            pmid = _pmid(entry.get("pmid", link_id))
            if link_id and pmid != _pmid(link_id):
                raise ValueError("identity_mismatch")
            related = {"pmid": pmid}
        links.append(
            _fields(
                relation=_text(entry["type"], required=True),
                reference=_text(entry.get("reference")),
                note=_text(entry.get("note")),
                **related,
            )
        )
    return _fields(
        **identity,
        title=_text(record.get("title"), required=True),
        doi=_text(record.get("doi")),
        pmcid=_text(record.get("pmcid")),
        journal=_text(record.get("journalInfo", {}).get("journal", {}).get("title"))
        or _text(record.get("journalTitle")),
        publication_year=_text(record.get("pubYear")),
        publication_types=[
            _text(t, required=True)
            for t in _array(record.get("pubTypeList", {}), "pubType")
        ]
        or [t.strip() for t in _text(record.get("pubType")).split(";") if t.strip()],
        linked_records=links,
        abstract_sections=_abstract(_text(record.get("abstractText"))),
    )


def _unique(entries: list[tuple[str, Any]]) -> Record:
    result = dict(entries)
    if len(result) != len(entries):
        raise ValueError("duplicate_property")
    return result


def parse_export(data: bytes) -> tuple[Record, list[Record]]:
    text = data.decode("utf-8-sig").strip()
    if text.startswith("{"):
        response = json.loads(text, object_pairs_hook=_unique)
        total = response["hitCount"]
        records = response["resultList"]["result"]
        if (
            "error" in response
            or type(total) is not int
            or not isinstance(records, list)
            or total < len(records)
        ):
            raise ValueError("invalid_search_response")
        return _fields(
            format="europe_pmc_json",
            result_type=_text(response.get("request", {}).get("resultType")),
            reported_hits=total,
        ), [_europe_pmc(r) for r in records]
    if not text.startswith("<") or "<!ENTITY" in text or "\x00" in text:
        raise ValueError("unsupported_export")
    root = ET.fromstring(text)
    if (
        root.tag != "PubmedArticleSet"
        or (root.text or "").strip()
        or any((n.tail or "").strip() for n in root)
    ):
        raise ValueError("unsupported_xml")
    return {"format": "pubmed_xml"}, [_pubmed(record) for record in root]
