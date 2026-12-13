# Inspecting supplied publication exports

`research.inspect_publications` reads one supplied PubMed article set or
Europe PMC JSON search response. It works locally in an empty Genomi
home without fetching the papers or adding reviewed findings to storage.
A record is evidence of what the supplied file says. The SHA-256 digest
identifies the bytes. Authenticity, currency, applicability and the effect
of any notices still need review.

The public examples span an [assessment of polygenic scores](https://pubmed.ncbi.nlm.nih.gov/30926966/),
[repeat variation](https://pubmed.ncbi.nlm.nih.gov/37450567/),
[a clinical series](https://pubmed.ncbi.nlm.nih.gov/32873692/),
[a case report](https://pubmed.ncbi.nlm.nih.gov/32066831/) and a
[publication with an expression of concern](https://pubmed.ncbi.nlm.nih.gov/24040121/).
The [NLM relationship specification](https://dtd.nlm.nih.gov/ncbi/pubmed/doc/out/250101/el-CommentsCorrections.html)
distinguishes an original article from a notice about it. Direction and
linked identifiers are kept as supplied. A second index of the same article
adds no independent study.

## Reproduce

From the repository root with Genomi dependencies installed, run the
offline tests. They include mixed formatting, mathematical comparisons,
directional notices, citation-only IDs, duplicate records, conflicting
identifiers, metadata-only results, missing files and paged responses.

```sh
PYTHONPATH=src:. python -m pytest -q -W error tests/test_publication_inspection.py
```

For a separate live check, download just the public citations to temporary
storage. Only the two curl commands access external services.
The comparison checks up to five distinct articles with DOIs in each export.

```sh
set -eu
d=$(mktemp -d)
curl -fsSG https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi \
  --data-urlencode 'id=30926966,37450567,24040121,32873692,32066831' \
  --data-urlencode db=pubmed --data-urlencode retmode=xml -o "$d/pubmed.xml"
curl -fsSG https://www.ebi.ac.uk/europepmc/webservices/rest/search \
  --data-urlencode 'query=(EXT_ID:30926966 OR EXT_ID:37450567 OR EXT_ID:24040121 OR EXT_ID:32873692 OR EXT_ID:32066831) AND SRC:MED' \
  --data-urlencode resultType=core --data-urlencode format=json -o "$d/core.json"
GENOMI_HOME="$d/home" GENOMI_MCP_BACKGROUND=0 PYTHONPATH=src:. \
  python evals/publication_exports.py "$d/pubmed.xml" "$d/core.json"
```

## Observations on 2026-12-13

| Export | Raw bytes | Citation view | Including abstracts | Linked records |
| --- | ---: | ---: | ---: | ---: |
| PubMed XML | 145,396 | 3,311 | 11,678 | 4 |
| Europe PMC core JSON | 80,724 | 3,515 | 11,768 | 5 |

All five primary identifiers and DOIs matched, as did the 12 abstract
sections after whitespace normalization. Comparing relation names without
case or spaces yielded the same links to PMIDs. Europe PMC also returned
a preprint link outside the MED namespace. The reader preserved it.
A separate metadata-only response for PMID 30926966 supplied four publication
types and no abstract sections. These comparisons do not verify the studies'
claims or establish that all relevant literature was found.

Bytes count the UTF-8 text returned by MCP. An independent stdio review
also checked reciprocal notices and linked-only citations. A simple
projection of the same JSON with jq was faster and shorter than the
Genomi response. The additional checks here cover identifier consistency,
source coverage, structure and reproducibility. No paid agent score,
token savings or voluntary tool usage follows from this offline test.

| Source | SHA-256 |
| --- | --- |
| PubMed XML | `e554ae26182017a812dcc6de9cb21784f88e977b466374b7386cd6b8a656d3ce` |
| Europe PMC core | `397a6a71a674cc7c41b725e245e7a6420d99707c44a8737aaac9cc987719c34a` |
| Europe PMC lite | `355690e7639425394e1058c53f75a48595379e10c63c6c883090ed6013615659` |

Live responses can change. Inspect the new digests, coverage and individual
differences before interpreting a new comparison.
