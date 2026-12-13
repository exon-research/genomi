# Tool discovery and evidence evaluations

Run from the checkout with the project dependencies and pytest installed.

```sh
PYTHONPATH=src:. python -m pytest -q -s -W error tests/test_tooling_evals.py tests/test_personal_research.py
```

The tests create temporary homes and synthetic inputs. They call the MCP
request handler and inspect the JSON the host receives. The invalid-call and pending-job tests intercept worker startup. The
measurements below use in-process calls. Medication sources are mocked.

## Results on December 13, 2026

The baseline is the local checkout after the first
[personal research pass](personal_research.md), before the catalog-wide
changes. Both runs used the same fixture generators and operation parameters.

| Scenario | Earlier bytes | Current bytes | What the host can still inspect |
| --- | ---: | ---: | --- |
| Default discovery | 65,534 | 63,632 | All default definitions |
| One focused discovery per capability, summed over 20 capabilities | 1,790,328 | 469,329 | Full definitions and focused documents for each category |
| Target packet for an uncatalogued synthetic gene | 25,839 | 11,705 | Stored result count and source options, with full details available through research.list_sources |
| Import of 100 matching table rows | 1,123,793 | 243,682 | Each record, original row number, supporting spans and verification group membership |
| Region with 150 sample calls | 126,032 | 88,486 | Every call, genotype, depth and index identity |

Discovery sizes use compact JSON with UTF-8 characters. Operation sizes use
the UTF-8 length of MCP `content[0].text`. The target-packet comparison
uses compact UTF-8 JSON of the presented object. Summing focused requests
measures duplication across categories. A typical host reads a subset.

| Synthetic operation | Readiness checks before → after | Full artifact hashes before → after |
| --- | ---: | ---: |
| Broad genome review | 42 → 2 | 1 → 1 |
| Marker scan | 39 → 2 | 1 → 1 |
| Dashboard evidence for four panels | 11 → 4 | 4 → 1 |
| Medication review | 26 → 1 | 6 → 1 |
| Refused measurement after access revocation | 1 → 0 | 0 → 0 |

The tests instrument readiness queries and artifact digests. Each new call
must reverify its selected revision. A different digest, snapshot or
changed file invalidates reuse within a call. Public medication review
after revocation must use public defaults and read no index.

## Background jobs

A dispatched call queues the validated capability with its own arguments.
The pending response names the operation, reports its contextual defaults
and supplies the poll parameters. The tests check polling with a different
session and after approval is revoked.

A separate smoke run used real local workers on the synthetic genome.
Parsing, checking context and running the broad review succeeded. A poll
returned the same evidence envelope. After revocation, polling that review
returned `background_job_context_changed`.

## Coverage and limits

* Discovery and invalid-argument checks cover all 125 registered operations.
  The tests verify the category membership, full tool definitions, focused
  documents and corrective errors before worker startup.
* The 23 deterministic public cases exercise the presented MCP contract.
  A separate [publication check](publication_exports.md) compares source
  records across two indexes of the same papers.
  Additional cases cover mismatched genome builds, planning without evidence,
  incomplete reads, refused inputs, mixed measurement batches, filtering
  before limiting and source fields absent from a table.
* An option in a catalog does not establish that its source was consulted.
  A ranking of unsupported review targets cannot establish a finding.
  An empty result is scoped to the records actually checked.
* The byte budgets guard against duplicated context. These checks do not
  measure model accuracy, clinical validity, latency or live provider
  availability. The [paired host evaluation](personal_research.md#paired-host-evaluation)
  describes how to assess answers and call efficiency independently.

## Inspecting one operation

The default listing now leads with a 3,616-byte directory. A tool-only
client can retrieve it with `genomi.list_resources({"tools": {}})` and
request a full definition and its focused document with
`{"tools":{"operation":"region.retrieve_features"}}`. Static discovery
needs neither a genome nor a running worker. The full default listing
costs 67,626 bytes including the directory. Use category expansion when
comparing operations. An exact lookup assumes a known name.

| Known operation | Category bytes | Exact bytes |
| --- | ---: | ---: |
| region.retrieve_features | 13,324 | 8,117 |
| phenotype.compare_drug_target_evidence | 46,717 | 8,684 |
| variant.resolve | 27,034 | 18,269 |

Measurements at `52cb36c` count UTF-8 bytes of `operation_discovery_payload` serialized with
compact JSON and literal Unicode. For each row, compare the parent
`capability` selector with the `operation` selector. The discovery tests
check definition identity and document contents across 124 operations.
An independent stdio check used the directory to retrieve overlapping
features from synthetic GTF and BED files and distinguish empty coverage
from unavailable libraries. Longer documents may still require log
access. These are transport measurements. Actual context costs depend
on host caching, tokenization and whether the agent uses the directory.


## Region contract

Supply an assembly and either a region string or separate chromosome,
start and end fields. Tests exercise the same one-base feature at
`chr3:1,250` and `chrom=3, start=1250, end=1250` against a synthetic
BED file. A mixed representation fails validation before a worker starts.
A malformed interval cannot establish a clean empty search.
