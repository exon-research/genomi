"""The Genomi data-source catalog — one ``LibrarySpec`` per source.

This is the single source of truth that replaces the catalogs previously
duplicated across ``scripts/_install_for_agents_lib.py`` (descriptions, sizes,
purposes, URLs, sha256/versions), ``runtime/library_status.py`` (titles, helps,
required paths), ``runtime/static_dependencies.py`` / ``runtime/liftover.py`` /
``analytical_grounding`` / ``phenotype`` / ``ancestry`` (per-source URLs +
paths). Every id is declared exactly once, here. Paths are RELATIVE to
GENOMI_HOME; the manager resolves them against the live data root.
"""

from __future__ import annotations

from pathlib import Path

from .spec import Freshness, Kind, LibrarySpec, Source, Transform

USER_AGENT = "Genomi installer/0.1 (+https://www.genomiagent.com/)"

CELLMARKER_HUMAN_HOME = "https://bio-bigdata.hrbmu.edu.cn/CellMarker2.0/"

# Pinned binary/panel releases. Bump version+sha256 here to ship a newer build.
_MINIMAP2_VERSION = "2.31"
_BWA_MEM2_VERSION = "2.3"
_ANCESTRY_PANEL_VERSION = "1.0.0"
_IGSR_30X_PHASED_BASE = (
    "https://ftp.1000genomes.ebi.ac.uk/vol1/ftp/data_collections/1000G_2504_high_coverage/working/"
    "20220422_3202_phased_SNV_INDEL_SV"
)
_ANCESTRY_PANEL_FILES = (
    "manifest.json",
    "samples.tsv",
    "markers.tsv",
    "pca_loadings.tsv",
    "reference_scores.tsv",
    "panel_stats.json",
)


AVI_ID = "alphagenome-avi-grch38"
ATLAS_API_ID = "alphagenome-atlas-api"
_AVI_MIRROR = (
    "https://huggingface.co/datasets/luoyiming1991/alphagenome-avi-grch38/resolve/"
    "9181540cd4eaa5c37704aa619f6cd5f7f42903e2/avi.grch38.vcf.gz"
)
AVI_MIRROR_RELEASE = "atlas-2026-09-08-vcf-v1"
AVI_MIRROR_FILES = (
    ("", 75764802676, "a34a9b48b6dbb3c769d86014e7f28062ef65420c5add7e88f30dfa50d5756b75"),
    (".tbi", 2798486, "26d20b2855a478ec5b44bba8969a893453292bd432e6f969b01dd7a82334bbae"),
)


def _p(*parts: str) -> Path:
    return Path(*parts)


def _ancestry_required(panel_id: str) -> tuple[Path, ...]:
    return tuple(_p("reference", "ancestry", panel_id, name) for name in _ANCESTRY_PANEL_FILES)


_SPECS: tuple[LibrarySpec, ...] = (
    # ---- OFFLINE: rolling HTTP files (freshness via ETag/Last-Modified) ----
    LibrarySpec(
        id="clinvar-grch38",
        title="ClinVar VCF cache for GRCh38",
        helps="enables exact ClinVar allele matching and candidate variant triage against the Active Genome Index",
        kind=Kind.OFFLINE,
        size_class="~180 MB",
        purposes=("common-questions", "medication-response", "sequence-and-regions"),
        source=Source(urls=("https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/clinvar.vcf.gz",)),
        transform=Transform.NONE,
        targets=(_p("resources", "clinvar", "GRCh38", "clinvar.vcf.gz"),),
        required_paths=(_p("resources", "clinvar", "GRCh38", "clinvar.vcf.gz"),),
        release_header="fileDate",
    ),
    LibrarySpec(
        id="clinvar-grch37",
        title="ClinVar VCF cache for GRCh37",
        helps="enables exact ClinVar allele matching and candidate variant triage against the Active Genome Index",
        kind=Kind.OFFLINE,
        size_class="~180 MB",
        source=Source(urls=("https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh37/clinvar.vcf.gz",)),
        targets=(_p("resources", "clinvar", "GRCh37", "clinvar.vcf.gz"),),
        required_paths=(_p("resources", "clinvar", "GRCh37", "clinvar.vcf.gz"),),
        release_header="fileDate",
    ),
    LibrarySpec(
        id="hpo",
        title="HPO phenotype annotation files",
        helps="maps HPO phenotype terms to genes and diseases for phenotype-driven interpretation",
        kind=Kind.OFFLINE,
        size_class="~100 MB",
        purposes=("common-questions", "medication-response"),
        source=Source(
            urls=(
                "https://purl.obolibrary.org/obo/hp/hpoa/phenotype_to_genes.txt",
                "https://purl.obolibrary.org/obo/hp/hpoa/phenotype.hpoa",
            ),
            user_agent="genomi/0.1",
        ),
        targets=(_p("resources", "hpo", "phenotype_to_genes.txt"), _p("resources", "hpo", "phenotype.hpoa")),
        required_paths=(_p("resources", "hpo", "phenotype_to_genes.txt"), _p("resources", "hpo", "phenotype.hpoa")),
    ),
    LibrarySpec(
        id="gencc",
        title="GenCC gene-disease validity TSV",
        helps="checks curated gene-disease validity when a question asks which genes plausibly explain a disease or phenotype",
        kind=Kind.OFFLINE,
        size_class="~25 MB",
        purposes=("common-questions", "medication-response"),
        source=Source(
            urls=("https://thegencc.org/download/action/submissions-export-tsv?format=new",),
            user_agent="genomi/0.1",
        ),
        targets=(_p("resources", "gencc", "gencc-submissions.tsv"),),
        required_paths=(_p("resources", "gencc", "gencc-submissions.tsv"),),
    ),
    LibrarySpec(
        id="gnomad-gene-constraint",
        title="gnomAD v4.1 gene constraint metrics TSV",
        helps="shows how strongly each gene is depleted of loss-of-function and missense variation in the general population, which is evidence for whether a rare variant in that gene is likely to matter",
        kind=Kind.OFFLINE,
        size_class="~95 MB",
        source=Source(
            urls=(
                "https://storage.googleapis.com/gcp-public-data--gnomad/release/4.1/constraint/gnomad.v4.1.constraint_metrics.tsv",
            ),
            version="4.1",
            user_agent="genomi/0.1",
        ),
        targets=(_p("resources", "gnomad", "gnomad.v4.1.constraint_metrics.tsv"),),
        required_paths=(_p("resources", "gnomad", "gnomad.v4.1.constraint_metrics.tsv"),),
    ),
    LibrarySpec(
        id="pgs-catalog-score-metadata",
        title="PGS Catalog bulk score metadata CSV",
        helps="supports polygenic score search over published PGS Catalog score metadata without hidden capability-local downloads",
        kind=Kind.OFFLINE,
        size_class="~25 MB",
        purposes=("common-questions",),
        source=Source(urls=("https://ftp.ebi.ac.uk/pub/databases/spot/pgs/metadata/pgs_all_metadata_scores.csv",)),
        targets=(_p("resources", "prs", "pgs_all_metadata_scores.csv"),),
        required_paths=(_p("resources", "prs", "pgs_all_metadata_scores.csv"),),
    ),
    LibrarySpec(
        id="gencode-grch38",
        title="GENCODE transcript annotation GTF for GRCh38",
        helps="annotates genomic regions with transcript and gene features on GRCh38",
        kind=Kind.OFFLINE,
        size_class="~100 MB",
        purposes=("sequence-and-regions",),
        source=Source(urls=("https://ftp.ebi.ac.uk/pub/databases/gencode/Gencode_human/release_49/gencode.v49.annotation.gtf.gz",)),
        targets=(_p("reference", "gencode", "gencode.v49.GRCh38.annotation.gtf.gz"),),
        required_paths=(_p("reference", "gencode", "gencode.v49.GRCh38.annotation.gtf.gz"),),
    ),
    LibrarySpec(
        id="gencode-grch37",
        title="GENCODE transcript annotation GTF for GRCh37",
        helps="annotates genomic regions with transcript and gene features on GRCh37",
        kind=Kind.OFFLINE,
        size_class="~100 MB",
        source=Source(urls=("https://ftp.ebi.ac.uk/pub/databases/gencode/Gencode_human/release_49/GRCh37_mapping/gencode.v49lift37.annotation.gtf.gz",)),
        targets=(_p("reference", "gencode", "gencode.v49lift37.GRCh37.annotation.gtf.gz"),),
        required_paths=(_p("reference", "gencode", "gencode.v49lift37.GRCh37.annotation.gtf.gz"),),
    ),
    LibrarySpec(
        id="encode-ccre-grch38",
        title="ENCODE cCRE BED for GRCh38",
        helps="annotates GRCh38 regions with candidate regulatory elements",
        kind=Kind.OFFLINE,
        size_class="~30 MB",
        purposes=("sequence-and-regions",),
        source=Source(urls=("https://users.moore-lab.org/ENCODE-cCREs/Supplementary-Data/Supplementary-Data-1.GRCh38-cCREs-V4.bed.gz",)),
        targets=(_p("reference", "encode", "encode-cCREs.V4.GRCh38.bed.gz"),),
        required_paths=(_p("reference", "encode", "encode-cCREs.V4.GRCh38.bed.gz"),),
    ),
    LibrarySpec(
        id="panglaodb-markers",
        title="PanglaoDB cell-type marker table",
        helps="retrieves canonical cell-type marker genes from PanglaoDB",
        kind=Kind.OFFLINE,
        size_class="~5 MB",
        purposes=("cell-and-tissue",),
        source=Source(urls=("https://panglaodb.se/markers/PanglaoDB_markers_27_Mar_2020.tsv.gz",)),
        targets=(_p("reference", "cell-markers", "PanglaoDB_markers_27_Mar_2020.tsv.gz"),),
        required_paths=(_p("reference", "cell-markers", "PanglaoDB_markers_27_Mar_2020.tsv.gz"),),
    ),
    LibrarySpec(
        id="liftover-chains",
        title="UCSC liftOver chain files for GRCh37 <-> GRCh38",
        helps="translates coordinates between GRCh37 and GRCh38 for any capability that has to align personal-genome and public-resource positions across builds",
        kind=Kind.OFFLINE,
        size_class="~3 MB",
        source=Source(
            urls=(
                "https://hgdownload.soe.ucsc.edu/goldenPath/hg19/liftOver/hg19ToHg38.over.chain.gz",
                "https://hgdownload.soe.ucsc.edu/goldenPath/hg38/liftOver/hg38ToHg19.over.chain.gz",
            ),
        ),
        targets=(
            _p("resources", "liftover", "hg19ToHg38.over.chain.gz"),
            _p("resources", "liftover", "hg38ToHg19.over.chain.gz"),
        ),
        required_paths=(
            _p("resources", "liftover", "hg19ToHg38.over.chain.gz"),
            _p("resources", "liftover", "hg38ToHg19.over.chain.gz"),
        ),
    ),
    # ---- OFFLINE: reference FASTA (download .gz, gunzip, build .fai) ----
    LibrarySpec(
        id="reference-grch38",
        title="Reference FASTA for GRCh38",
        helps="supports normalization, genotype support checks, BAM-derived calls, and callability review",
        kind=Kind.OFFLINE,
        size_class="~3.2 GB",
        purposes=("sequence-and-regions", "wgs-alignment"),
        source=Source(urls=("https://hgdownload.soe.ucsc.edu/goldenPath/hg38/bigZips/latest/hg38.fa.gz",)),
        transform=Transform.GUNZIP_FAIDX,
        targets=(_p("reference", "GRCh38", "hg38.fa"),),
        required_paths=(_p("reference", "GRCh38", "hg38.fa"), _p("reference", "GRCh38", "hg38.fa.fai")),
    ),
    LibrarySpec(
        id="reference-grch37",
        title="Reference FASTA for GRCh37",
        helps="supports normalization, genotype support checks, BAM-derived calls, and callability review",
        kind=Kind.OFFLINE,
        size_class="~3.1 GB",
        source=Source(urls=("https://hgdownload.soe.ucsc.edu/goldenPath/hg19/bigZips/latest/hg19.fa.gz",)),
        transform=Transform.GUNZIP_FAIDX,
        targets=(_p("reference", "GRCh37", "hg19.fa"),),
        required_paths=(_p("reference", "GRCh37", "hg19.fa"), _p("reference", "GRCh37", "hg19.fa.fai")),
    ),
    # ---- OFFLINE: XLSX normalized to a Genomi marker TSV ----
    LibrarySpec(
        id="cellmarker-human",
        title="CellMarker 2.0 human marker table",
        helps="retrieves human cell-type marker genes from CellMarker",
        kind=Kind.OFFLINE,
        size_class="~10 MB",
        purposes=("cell-and-tissue",),
        source=Source(urls=(CELLMARKER_HUMAN_HOME + "CellMarker_download_files/file/Cell_marker_Human.xlsx",)),
        transform=Transform.XLSX_TO_TSV,
        targets=(_p("reference", "cell-markers", "CellMarker2_human_markers.normalized.tsv"),),
        required_paths=(_p("reference", "cell-markers", "CellMarker2_human_markers.normalized.tsv"),),
    ),
    # ---- OFFLINE: GitHub release-tag freshness ----
    LibrarySpec(
        id="pharmcat",
        title="PharmCAT all-in-one JAR for broad pharmacogenomic calling",
        helps="enables broad PGx star-allele calling, diplotype phenotype assignment, and CPIC/DPWG recommendation export against the Active Genome Index",
        kind=Kind.OFFLINE,
        size_class="~30 MB",
        purposes=("medication-response",),
        source=Source(
            urls=(
                "https://pharmcat.clinpgx.org/",
                "https://pharmcat.clinpgx.org/Genes-Drugs/",
                "https://pharmcat.clinpgx.org/using/Calling-CYP2D6/",
                "https://pharmcat.clinpgx.org/using/Outside-Call-Format/",
                "https://pharmcat.clinpgx.org/using/Calling-HLA/",
                "https://pharmcat.clinpgx.org/faqs/",
                "https://pharmcat.clinpgx.org/using/Running-PharmCAT-Pipeline/",
                "https://pharmcat.clinpgx.org/using/VCF-Requirements/",
            ),
            github_releases="https://github.com/PharmGKB/PharmCAT/releases",
            user_agent=USER_AGENT,
        ),
        freshness=Freshness.GITHUB_RELEASE_TAG,
        targets=(_p("tools", "pharmcat", "pharmcat.jar"),),
        required_paths=(_p("tools", "pharmcat", "pharmcat.jar"),),
    ),
    # ---- OFFLINE: pinned sha256 tarballs (Linux x86_64 only) ----
    LibrarySpec(
        id="minimap2-binary",
        title="minimap2 read aligner (long-read FASTQ → BAM)",
        helps="aligns long-read FASTQ to BAM so a personal genome can be derived from raw reads",
        kind=Kind.OFFLINE,
        size_class="~5 MB",
        purposes=("wgs-alignment",),
        source=Source(
            urls=(f"https://github.com/lh3/minimap2/releases/download/v{_MINIMAP2_VERSION}/minimap2-{_MINIMAP2_VERSION}_x64-linux.tar.bz2",),
            sha256="300bc287f05eb890c6211fa7db043ce98320a401621fadd1cfdbeabd1a6e4ab5",
            version=_MINIMAP2_VERSION,
        ),
        freshness=Freshness.PINNED_SHA,
        transform=Transform.TAR_EXTRACT,
        targets=(_p("tools", "aligners", "minimap2", "minimap2"),),
        required_paths=(_p("tools", "aligners", "minimap2", "minimap2"),),
        platform_linux_x64_only=True,
    ),
    LibrarySpec(
        id="bwa-mem2-binary",
        title="bwa-mem2 read aligner (short-read FASTQ → BAM)",
        helps="aligns short-read FASTQ to BAM so a personal genome can be derived from raw reads",
        kind=Kind.OFFLINE,
        size_class="~50 MB",
        purposes=("wgs-alignment",),
        source=Source(
            urls=(f"https://github.com/bwa-mem2/bwa-mem2/releases/download/v{_BWA_MEM2_VERSION}/bwa-mem2-{_BWA_MEM2_VERSION}_x64-linux.tar.bz2",),
            sha256="112f3a3ebf3f8c2377f52d61446ead392c4a98ecf89e7629617d3ed16f4e73cb",
            version=_BWA_MEM2_VERSION,
        ),
        freshness=Freshness.PINNED_SHA,
        transform=Transform.TAR_EXTRACT,
        targets=(_p("tools", "aligners", "bwa-mem2", "bwa-mem2"),),
        required_paths=tuple(
            _p("tools", "aligners", "bwa-mem2", f"bwa-mem2{suffix}")
            for suffix in ("", ".avx", ".avx2", ".avx512bw", ".sse41", ".sse42")
        ),
        platform_linux_x64_only=True,
    ),
    LibrarySpec(
        id="ancestry-1000g-30x-grch38",
        title="1000 Genomes 30x GRCh38 ancestry PCA panel",
        helps="enables local PCA projection and reference-neighbor context against public 1000 Genomes GRCh38 reference samples without external genotype upload",
        kind=Kind.OFFLINE,
        size_class="~3 MB",
        purposes=("ancestry-context",),
        source=Source(
            urls=(f"https://github.com/exon-research/genomi-ancestry-panel/releases/download/v{_ANCESTRY_PANEL_VERSION}/panel-1000g-30x-grch38-{_ANCESTRY_PANEL_VERSION}.tar.gz",),
            sha256="6ee6a021ec0bfe66c1808b077e423837c48a8962d09433a2bb4b4c0b5a230cf5",
            version=_ANCESTRY_PANEL_VERSION,
        ),
        freshness=Freshness.PINNED_SHA,
        transform=Transform.TAR_EXTRACT,
        targets=(_p("reference", "ancestry", "1000g_30x_grch38"),),
        required_paths=_ancestry_required("1000g_30x_grch38"),
    ),
    # ---- DERIVED: built locally from other libraries ----
    LibrarySpec(
        id="ancestry-1000g-30x-grch37",
        title="1000 Genomes ancestry PCA panel lifted to GRCh37",
        helps="enables local PCA projection and reference-neighbor context for samples on the GRCh37/hg19 build; produced locally by lifting the GRCh38 panel via UCSC chain files",
        kind=Kind.DERIVED,
        size_class="~3 MB",
        source=Source(derived_from=("ancestry-1000g-30x-grch38", "liftover-chains")),
        freshness=Freshness.DERIVED,
        targets=(_p("reference", "ancestry", "1000g_30x_grch37"),),
        required_paths=_ancestry_required("1000g_30x_grch37"),
    ),
    # ---- MANUAL: user supplies the source file ----
    LibrarySpec(
        id="msigdb-hallmark",
        title="MSigDB Hallmark GMT",
        helps="retrieves Hallmark pathway member genes from a user-supplied official MSigDB export",
        kind=Kind.MANUAL,
        size_class="user-supplied",
        freshness=Freshness.MANUAL,
        targets=(_p("reference", "msigdb", "hallmark.symbols.gmt"),),
        required_paths=(_p("reference", "msigdb", "hallmark.symbols.gmt"),),
        manual_source_required=True,
    ),
    LibrarySpec(
        id=AVI_ID,
        title="AlphaGenome Variant Impact (AVI) genome-wide scores for GRCh38",
        helps="enables local, offline matching of personal GRCh38 single-nucleotide variants against Google DeepMind's precomputed AlphaGenome Variant Impact (AVI) scores",
        kind=Kind.MANUAL,
        size_class="88.5 GB official ZIP or 75.8 GB third-party VCF",
        source=Source(urls=(
            "https://deepmind.google.com/science/alphagenome/_/download/atlas/avi_scores_snvs_tabix.zip",
            _AVI_MIRROR,
            _AVI_MIRROR + ".tbi",
        )),
        freshness=Freshness.MANUAL,
        targets=(_p("resources", "alphagenome", "GRCh38", "avi_scores.tsv.gz"),),
        required_paths=(_p("resources", "alphagenome", "GRCh38", "avi_scores.tsv.gz"),),
        manual_source_required=True,
    ),
    LibrarySpec(
        id=ATLAS_API_ID,
        title="AlphaGenome Atlas API",
        helps="retrieves AVI scores for explicitly selected public GRCh38 SNVs through the non-commercial Atlas API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(api_base="https://gdmscience.googleapis.com", urls=("https://alphagenome.google/terms",)),
        freshness=Freshness.LIVE,
    ),
    # ---- ONLINE: live public APIs (never cached offline) ----
    LibrarySpec(
        id="gnomad",
        title="gnomAD population allele frequencies and gene constraint (live API)",
        helps="fetches public population allele frequencies for a specific variant and loss-of-function constraint metrics for a gene from the gnomAD GraphQL API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://gnomad.broadinstitute.org/api",
            urls=("https://gnomad.broadinstitute.org/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="ensembl-variation",
        title="Ensembl Variation, GRCh38 (live REST API)",
        helps="resolves an rsID to its GRCh38 chromosome, position, and alleles from the Ensembl REST API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://rest.ensembl.org",
            urls=("https://rest.ensembl.org/documentation/info/variation_id",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="ensembl-variation-grch37",
        title="Ensembl Variation, GRCh37 (live REST API)",
        helps="resolves an rsID to its GRCh37 chromosome, position, and alleles from the Ensembl GRCh37 REST API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://grch37.rest.ensembl.org",
            urls=("https://grch37.rest.ensembl.org/documentation/info/variation_id",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="ensembl-vep",
        title="Ensembl Variant Effect Predictor, GRCh38 (live REST API)",
        helps="annotates a variant with its transcript consequence, AlphaMissense missense score, and LOFTEE loss-of-function call on GRCh38",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://rest.ensembl.org",
            urls=(
                "https://rest.ensembl.org/documentation/info/vep_region_post",
                "https://www.ensembl.org/info/about/legal/disclaimer.html",
            ),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="pubmed-eutils",
        title="PubMed (live NCBI E-utilities)",
        helps="finds publication records in PubMed for a query, with journal, date, authors and DOI",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://eutils.ncbi.nlm.nih.gov/entrez/eutils",
            urls=("https://www.ncbi.nlm.nih.gov/books/NBK25501/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="clinicaltrials-gov",
        title="ClinicalTrials.gov (live API)",
        helps="finds registered clinical studies for a query, with status, phase, conditions and interventions",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://clinicaltrials.gov/api/v2",
            urls=("https://clinicaltrials.gov/data-api/api",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="openfda-drug-label",
        title="openFDA drug labels (live API)",
        helps="finds FDA drug labels for a query, with product names, manufacturer, date and the sections each label holds",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://api.fda.gov",
            urls=("https://open.fda.gov/apis/drug/label/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="ensembl-vep-grch37",
        title="Ensembl Variant Effect Predictor, GRCh37 (live REST API)",
        helps="annotates a variant with its transcript consequence, AlphaMissense missense score, and LOFTEE loss-of-function call on GRCh37",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://grch37.rest.ensembl.org",
            urls=(
                "https://grch37.rest.ensembl.org/documentation/info/vep_region_post",
                "https://www.ensembl.org/info/about/legal/disclaimer.html",
            ),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="pgs-catalog",
        title="PGS Catalog (live REST API)",
        helps="fetches polygenic score metadata and scoring-file references from the PGS Catalog REST API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://www.pgscatalog.org/rest",
            urls=(
                "https://www.pgscatalog.org/",
                "https://www.pgscatalog.org/downloads/",
                "https://www.pgscatalog.org/docs/ancestry/",
                "https://www.pgscatalog.org/docs/faq/",
            ),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="gwas-catalog",
        title="GWAS Catalog (live REST API)",
        helps="fetches GWAS Catalog trait association records and source gene fields for public variant and gene evidence",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://www.ebi.ac.uk/gwas/rest/api/v2",
            urls=("https://www.ebi.ac.uk/gwas/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="opentargets",
        title="Open Targets Platform GraphQL API",
        helps="fetches Open Targets trait-gene and disease drug-target records for public candidate-gene evidence",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://api.platform.opentargets.org/api/v4/graphql",
            urls=("https://platform.opentargets.org/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="ncbi-geo",
        title="NCBI GEO DataSets E-Utilities and FTP",
        helps="discovers public GEO perturbation studies and bounded table downloads for functional genomics grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://eutils.ncbi.nlm.nih.gov/entrez/eutils",
            urls=(
                "https://ftp.ncbi.nlm.nih.gov/geo",
                "https://www.ncbi.nlm.nih.gov/geo/",
            ),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="quickgo",
        title="QuickGO Gene Ontology Annotation (live REST API)",
        helps="fetches GO term metadata and gene annotations for controlled analytical grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://www.ebi.ac.uk/QuickGO/services",
            urls=("https://www.ebi.ac.uk/QuickGO/api/index.html",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="reactome",
        title="Reactome ContentService (live REST API)",
        helps="fetches Reactome pathway records and participant genes for analytical grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://reactome.org/ContentService",
            urls=("https://reactome.org/ContentService/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="kegg",
        title="KEGG REST API",
        helps="fetches KEGG pathway, compound, enzyme, and human gene links for analytical grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://rest.kegg.jp",
            urls=("https://www.kegg.jp/kegg/rest/keggapi.html",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="hpa",
        title="Human Protein Atlas API and TSV downloads",
        helps="fetches HPA tissue and single-cell RNA specificity records for analytical grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://www.proteinatlas.org/api",
            urls=("https://www.proteinatlas.org/download/tsv",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="chembl",
        title="ChEMBL API",
        helps="fetches molecule, mechanism, and target records for analytical drug-target grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://www.ebi.ac.uk/chembl/api/data",
            urls=("https://www.ebi.ac.uk/chembl/api/data/docs",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="biogrid-orcs",
        title="BioGRID ORCS (live REST API)",
        helps="fetches public BioGRID ORCS perturbation screen and score records for functional genomics grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://orcsws.thebiogrid.org",
            urls=("https://orcs.thebiogrid.org/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="depmap",
        title="DepMap public screen downloads",
        helps="describes public DepMap CRISPR gene effect release tables used for functional genomics grounding",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://depmap.org/portal/download/all/",
            urls=("https://depmap.org/portal/download/all/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="prs-scoring-file",
        title="PRS scoring file cache",
        helps="imports one PGS Catalog or user-supplied scoring file into a local per-score cache for approved Active Genome Index scoring",
        kind=Kind.PARAMETERIZED,
        size_class="per score",
        source=Source(derived_from=("pgs-catalog",)),
        freshness=Freshness.MANUAL,
        targets=(_p("reference", "prs"),),
        required_paths=(),
    ),
    LibrarySpec(
        id="1000g-30x-phased-genotypes",
        title="1000 Genomes 30x GRCh38 phased genotype panel (IGSR, range requests)",
        helps="serves reference-sample genotypes at chosen GRCh38 positions by byte range, so a polygenic score can be compared with reference samples scored on the same variants",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base=_IGSR_30X_PHASED_BASE,
            urls=(
                f"{_IGSR_30X_PHASED_BASE}/1kGP_high_coverage_Illumina.chr{{chrom}}.filtered.SNV_INDEL_SV_phased_panel.vcf.gz",
                "https://www.internationalgenome.org/data-portal/data-collections/30x-grch38",
                "https://doi.org/10.1016/j.cell.2022.08.004",
                "https://www.internationalgenome.org/IGSR_disclaimer",
            ),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="prs-reference-genotypes",
        title="PRS reference genotype cache",
        helps="keeps 1000 Genomes reference genotypes at one imported score's variants, so that score gets an ancestry-adjusted z-score and percentile instead of a raw number",
        kind=Kind.PARAMETERIZED,
        size_class="per score",
        source=Source(derived_from=("1000g-30x-phased-genotypes", "prs-scoring-file")),
        freshness=Freshness.MANUAL,
        targets=(_p("reference", "prs-reference-genotypes"),),
        required_paths=(),
    ),
    LibrarySpec(
        id="clinpgx",
        title="ClinPGx / PharmGKB pharmacogenomics (live REST API)",
        helps="fetches public guideline, clinical annotation, and label pharmacogenomic records from the ClinPGx REST API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://api.clinpgx.org/v1",
            urls=(
                "https://api.clinpgx.org/swagger/",
                "https://www.clinpgx.org/page/policies",
            ),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="pgxdb",
        title="PGxDB pharmacogenomics (live REST API)",
        helps="fetches gene-drug and variant pharmacogenomic records from the PGxDB REST API",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://pgx-db.org/rest-api",
            urls=("https://pgx-db.org/swagger/",),
        ),
        freshness=Freshness.LIVE,
    ),
    LibrarySpec(
        id="fda-pgx",
        title="FDA pharmacogenomic biomarker tables (live)",
        helps="reads the FDA pharmacogenomic biomarker and pharmacogenetic-association tables from fda.gov",
        kind=Kind.ONLINE,
        size_class="online",
        source=Source(
            api_base="https://www.fda.gov/drugs/science-and-research-drugs/table-pharmacogenomic-biomarkers-drug-labeling",
            urls=("https://www.fda.gov/medical-devices/precision-medicine/table-pharmacogenetic-associations",),
        ),
        freshness=Freshness.LIVE,
    ),
)

_REGISTRY: dict[str, LibrarySpec] = {spec.id: spec for spec in _SPECS}

# Install purposes (absorbs LIBRARY_PURPOSES). "everything" resolves lazily to
# all installable offline ids except manual-source ones — see purposes().
_PURPOSES: dict[str, tuple[str, ...]] = {
    "setup-only": (),
    "common-questions": ("clinvar-grch38", "hpo", "gencc", "pgs-catalog-score-metadata"),
    "medication-response": ("clinvar-grch38", "hpo", "gencc", "pharmcat"),
    "ancestry-context": ("ancestry-1000g-30x-grch38", "ancestry-1000g-30x-grch37"),
    "sequence-and-regions": ("clinvar-grch38", "reference-grch38", "gencode-grch38", "encode-ccre-grch38"),
    "cell-and-tissue": ("panglaodb-markers", "cellmarker-human"),
    "wgs-alignment": ("minimap2-binary", "bwa-mem2-binary", "reference-grch38"),
}


def get(library_id: str) -> LibrarySpec:
    try:
        return _REGISTRY[library_id.strip()]
    except KeyError as exc:
        raise ValueError(f"unknown Genomi library: {library_id}") from exc


def has(library_id: str) -> bool:
    return library_id.strip() in _REGISTRY


def all_specs() -> tuple[LibrarySpec, ...]:
    return _SPECS


def all_ids() -> list[str]:
    return [spec.id for spec in _SPECS]


def installable_ids() -> list[str]:
    """Offline-family ids that `genomi install` materializes."""
    return [spec.id for spec in _SPECS if spec.is_offline and spec.kind.value != "parameterized"]


def default_everything() -> tuple[str, ...]:
    """All installable libraries except manual-source ones (= old DEFAULT_LIBRARIES)."""
    return tuple(i for i in installable_ids() if not get(i).manual_source_required)


def purposes() -> dict[str, tuple[str, ...]]:
    return {**_PURPOSES, "everything": default_everything()}


def resolve_selection(selection: str) -> list[str]:
    """A purpose name, or comma-separated exact library ids → ordered id list.

    Absorbs parse_library_selection / resolve_library_selection.
    """
    value = (selection or "").strip()
    if not value:
        return []
    purpose_map = purposes()
    if value in purpose_map:
        return list(purpose_map[value])
    ids: list[str] = []
    for token in value.split(","):
        token = token.strip()
        if not token:
            continue
        if not has(token):
            raise ValueError(
                f"unknown Genomi library or purpose: {token}. "
                f"Purposes: {', '.join(sorted(purpose_map))}. Libraries: {', '.join(all_ids())}."
            )
        ids.append(token)
    return ids
