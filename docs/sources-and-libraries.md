# Sources, Libraries, Manual Setup, And Maintenance

This reference holds the complete catalog of Genomi's installed libraries,
live public adapters, manual installation steps, and local storage maintenance
commands. For the canonical agent-driven install flow, see
[`INSTALL_FOR_AGENTS.md`](../INSTALL_FOR_AGENTS.md).

## Installed Local Libraries

Genomi manages every reference asset through a single central registry
(`genomi.runtime.libraries`). Install-time downloads write source manifests
where possible.

### Default Offline Libraries (`genomi install --libraries everything`)

- [ClinVar](https://www.ncbi.nlm.nih.gov/clinvar/docs/downloads/) —
  `clinvar-grch38` and `clinvar-grch37` VCF caches for exact variant
  interpretation lookup and release-over-release tracking.
- [Human Phenotype Ontology](https://obophenotype.github.io/human-phenotype-ontology/annotations/) —
  `hpo` phenotype-to-gene and disease annotation files.
- [GenCC](https://search.thegencc.org/download) — `gencc` gene-disease
  validity submissions.
- [gnomAD constraint](https://gnomad.broadinstitute.org/downloads#v4-constraint) —
  `gnomad-gene-constraint` per-gene pLI, LOEUF, and missense Z metrics used by
  rare-variant triage and constrained-gene prediction queries.
- [PGS Catalog metadata](https://www.pgscatalog.org/downloads/) —
  `pgs-catalog-score-metadata` bulk score catalog CSV for local polygenic score search.
- [UCSC Genome Browser downloads](https://hgdownload.soe.ucsc.edu/downloads.html) —
  `reference-grch38` and `reference-grch37` hg38/hg19 FASTA files for
  sequence, normalization, and callability workflows.
- [UCSC liftOver chain files](https://hgdownload.soe.ucsc.edu/downloads.html#liftover) —
  `liftover-chains` for GRCh37/GRCh38 coordinate translation.
- [GENCODE](https://www.gencodegenes.org/human/) — `gencode-grch38` and
  `gencode-grch37` transcript annotation GTFs.
- [ENCODE SCREEN](https://www.encodeproject.org/software/screen/) —
  `encode-ccre-grch38` candidate cis-regulatory element (cCRE) annotations.
- [PanglaoDB](https://panglaodb.se/markers.html?cell_type=%27all_cells%27)
  and [CellMarker 2.0](http://bio-bigdata.hrbmu.edu.cn/CellMarker/) —
  `panglaodb-markers` and `cellmarker-human` cell-type marker tables.
- [PharmCAT](https://pharmcat.org/) and
  [PharmGKB](https://www.pharmgkb.org/) — `pharmcat` all-in-one JAR for
  pharmacogene diplotypes, phenotypes, and recommendation artifacts.
- [1000 Genomes 30x GRCh38](https://www.internationalgenome.org/data-portal/data-collections/30x-grch38.html) —
  `ancestry-1000g-30x-grch38` compact ancestry PCA panel from
  [genomi-ancestry-panel](https://github.com/exon-research/genomi-ancestry-panel);
  `ancestry-1000g-30x-grch37` is derived locally via UCSC liftOver chains.
- [minimap2](https://github.com/lh3/minimap2) and
  [bwa-mem2](https://github.com/bwa-mem2/bwa-mem2) —
  `minimap2-binary` and `bwa-mem2-binary` (`wgs-alignment` purpose, Linux x86_64
  binaries; on macOS/ARM install via your system package manager). BAM/FASTQ
  workflows also use [samtools and bcftools](https://www.htslib.org/) when needed.

### Opt-In Manual Libraries (Excluded From `everything`)

- [AlphaGenome AVI](https://deepmind.google.com/science/alphagenome/downloads)
  (`alphagenome-avi-grch38`) covers nuclear GRCh38 SNVs. Choose **one** source.
  Routine `everything` updates exclude AVI. The official ZIP and the
  [third-party VCF](https://huggingface.co/datasets/luoyiming1991/alphagenome-avi-grch38)
  are subject to [DeepMind's terms](https://deepmind.google.com/science/alphagenome/terms).

  ```bash
  genomi install --alphagenome-avi-source official
  genomi install --alphagenome-avi-source huggingface
  genomi install --alphagenome-avi /path/to/avi_scores_snvs_tabix.zip
  genomi install --alphagenome-avi /path/to/avi.grch38.vcf.gz
  ```

  The official installer reads ZIP64 ranges and stores the BGZF TSV and
  its index (~88.5 GB total). It checks each member's CRC. The mirror
  downloads a pinned VCF and Tabix index (~75.8 GB) and checks both SHA-256
  digests. Genomi reads the VCF's per-ALT `raw` and `phred` arrays in place.
  No automatic source switching occurs. Repeat the same named install after
  interruption to resume. Allow 4 GiB spare beyond the remaining files.
  A forced replacement needs space alongside the working copy.

  If the download requires sign-in, obtain the ZIP from the official page
  and pass its path. A ZIP already on disk needs room for its extracted
  files. For a local TSV or sites-only VCF, keep the file and its adjacent
  `.tbi` or `.csi` available. Genomi links these files where supported.
  Set `GENOMI_ALPHAGENOME_AVI_URL` for a private HTTPS download link and run
  `genomi install --libraries alphagenome-avi-grch38` to avoid shell history.
  Use `--alphagenome-avi-version` to identify a release.

  **To save disk space**, ask Genomi to release the shared download after
  matching the last intended genome. `variant.match_effect_predictions`
  keeps it by default and reports its size in `shared_download.bytes`.
  With explicit user approval, set `remove_shared_download` to `true` on a
  whole-genome match. Genomi can reuse an existing match for the same
  snapshot and release. It reopens the personal store and checks the saved
  scores before removing a managed official or Hugging Face download, its
  index and manifest. Local originals and custom downloads stay in place.
  Check `shared_download.status` for the outcome. Personal scores remain
  queryable offline. New matches and forced rebuilds need a public source.

  For a small internal disk, keep the indexed BGZF and its index on an
  external drive and install by local path on systems supporting symlinks.
  A local ZIP still needs extraction space. Repeating a covered match can
  compact a previously built personal store without the public download.
  Genomi compares every decoded row before committing the rewrite.

- [MSigDB Hallmark](https://www.gsea-msigdb.org/gsea/msigdb/human/collections.jsp#H) —
  `msigdb-hallmark`, installed only from a user-supplied official GMT export or URL:

  ```bash
  genomi install --libraries msigdb-hallmark --msigdb-gmt /path/to/h.all.symbols.gmt
  ```

## Live Public Adapters

Live adapters query public targets only (rsIDs, genes, drugs, conditions, or
guidelines) and record source URLs and access context in the result envelope:

- [AlphaGenome Atlas API](https://www.alphagenomedocs.com/api/atlas.html)
  is optional for non-commercial research on selected public GRCh38 SNVs.
  Install the official `alphagenome` SDK with Atlas support in the Genomi
  runtime and set `ALPHAGENOME_API_KEY` in the server environment. Set
  `source="public_atlas_api"` on `variant.fetch_effect_predictions` for up
  to 50 public alleles. The SDK can send concurrent requests. Genomi uses
  returned allele identities and converts the calibrated CDF to PHRED with
  the official example's tail floor of 1e-7. Personal matching stays offline.
- [Ensembl Variation & VEP](https://rest.ensembl.org/) — rsID coordinate lookup,
  AlphaMissense, and LOFTEE computational predictions (enriched with local
  AlphaGenome AVI on GRCh38 when installed).
- [gnomAD](https://gnomad.broadinstitute.org/) — population allele frequencies and gene constraint.
- [PubMed E-utilities](https://pubmed.ncbi.nlm.nih.gov/),
  [ClinicalTrials.gov](https://clinicaltrials.gov/), and
  [openFDA Drug Labels](https://open.fda.gov/) — native biomedical literature,
  clinical trial, and regulatory label search (`research.fetch_source_records`).
- [GWAS Catalog](https://www.ebi.ac.uk/gwas/) — variant and gene trait associations.
- [PGS Catalog](https://www.pgscatalog.org/) — polygenic score metadata and scoring files.
- [ClinPGx](https://www.clinpgx.org/), [PharmGKB](https://www.pharmgkb.org/),
  [PGxDB](https://pgx-db.org/), [CPIC](https://cpicpgx.org/guidelines/),
  and FDA [pharmacogenomic biomarker](https://www.fda.gov/drugs/science-and-research-drugs/table-pharmacogenomic-biomarkers-drug-labeling/)
  and [pharmacogenetic association](https://www.fda.gov/medical-devices/precision-medicine/table-pharmacogenetic-associations)
  tables — pharmacogenomic guidelines and drug labels.
- [KEGG](https://www.kegg.jp/kegg/pathway.html),
  [Reactome](https://reactome.org/),
  [QuickGO](https://www.ebi.ac.uk/QuickGO/),
  [Human Protein Atlas](https://www.proteinatlas.org/), and
  [ChEMBL](https://www.ebi.ac.uk/chembl/) — pathways, ontologies, cell/tissue
  markers, and compound-target relationships.
- [Open Targets Platform](https://platform.opentargets.org/) — disease and
  clinical drug-target context.
- [BioGRID ORCS](https://orcs.thebiogrid.org/),
  [DepMap](https://depmap.org/portal/download/), and
  [NCBI GEO](https://www.ncbi.nlm.nih.gov/geo/) — functional-genomics perturbation evidence.

### Reviewed Source Families

[ClinGen Gene-Disease Validity](https://search.clinicalgenome.org/kb/gene-validity),
[GeneReviews](https://www.ncbi.nlm.nih.gov/books/NBK1116/),
[MONDO](https://mondo.monarchinitiative.org/),
[Orphanet](https://www.orpha.net/), [OMIM](https://www.omim.org/),
[GeneCards](https://www.genecards.org/), [MalaCards](https://www.malacards.org/),
[NCI cancer genetics resources](https://www.cancer.gov/about-cancer/causes-prevention/genetics),
[COSMIC Cancer Gene Census](https://www.cosmickb.org/knowledgebase/cosmic-modules/),
[DrugBank](https://go.drugbank.com/),
[PharmaProjects](https://pharmaintelligence.informa.com/products-and-services/data-and-analysis/pharmaprojects),
and [PubMed](https://pubmed.ncbi.nlm.nih.gov/) are reviewed source families that
agents cite and record as specific source-backed findings rather than background
knowledge.

## Manual Installation & MCP Configuration

Requires **Python 3.11+**, Git, and `bgzip` (on Linux, install the `tabix` package).

1. **Clone the repository:**

   ```bash
   git clone git@github.com:exon-research/genomi.git ~/.genomi/genomi
   cd ~/.genomi/genomi
   ```

2. **Install the runtime and default public libraries:**

   Choose `everything` (recommended) or a smaller purpose (`common-questions`,
   `medication-response`, `ancestry-context`, `sequence-and-regions`,
   `cell-and-tissue`, `wgs-alignment`, or `setup-only`):

   ```bash
   export GENOMI_HOME=~/.genomi
   python3 scripts/install_for_agents.py --libraries everything
   export PATH="$GENOMI_HOME/bin:$PATH"
   ```

   To update an existing installation later:

   ```bash
   genomi install --libraries everything
   ```

3. **Register the MCP server in your host agent:**

   ```json
   {
     "mcpServers": {
       "genomi": {
         "command": "/absolute/path/to/GENOMI_HOME/bin/genomi",
         "args": ["serve"]
       }
     }
   }
   ```

   For a source checkout without the stable shim:

   ```json
   {
     "mcpServers": {
       "genomi": {
         "command": "bash",
         "args": ["-lc", "cd /path/to/genomi && PYTHONPATH=src python3 -m genomi serve"]
       }
     }
   }
   ```

   A stdio `genomi serve` process exits after one hour without requests (timed
   after the last response or local background worker finishes). HTTP servers
   run independently of this timeout.

## Local ClinVar Index Maintenance

When matching against an installed ClinVar library, Genomi shares one read-only
index per reference build and source file digest across genomes while keeping
each genome's matches, QC records, and notes separate.

During `clinvar.match_variants` or `clinvar.scan_candidates`, Genomi checks the
selected genome's existing import against the installed release. It verifies
every allele, INFO field, gene link and rsID link before reclaiming a duplicate.
Custom, partial and historical imports remain intact.

When storage changes, `clinvar_compaction` reports the bytes reclaimed from
the selected evidence database. If another reader holds a snapshot, matching
can continue with `status="pending"` in that field. The next match or candidate
scan retries reclamation automatically.
