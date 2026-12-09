"""Curated, well-established single-marker health records.

These are the markers a reviewer checks by name before any open-ended scan:
common risk alleles and low-penetrance monogenic alleles whose effect is
documented by expert curation or the original replicated study.

Each record names one marker by rsID, its forward-strand coordinate and
reference base on GRCh37 and GRCh38 (verified against Ensembl), and the
``effect_allele`` the claim is about. The effect allele is counted directly
from the observed genotype, so a record stays correct where a reference
assembly itself carries the effect allele (F5 rs6025 on GRCh37).

Add rows by curation commit only. Every row must cite an expert-curation
source or the original replicated study, keep effect language qualitative
unless a cited source supplies the number, and list ``out_of_scope_claims``.
"""
from __future__ import annotations

from typing import Any

CAPABILITY_ID = "health-markers"

SUPPORTED_GENOME_BUILDS = ("GRCh37", "GRCh38")

# What a marker screen does not look at, and the operation that does.
NOT_COVERED_BY_MARKER_SCREEN: list[dict[str, str]] = [
    {"scope": "rare_and_clinvar_classified_variants", "operation": "clinvar.scan_candidates"},
    {"scope": "pharmacogenomic_diplotypes", "operation": "pharmacogenomics.run_pharmcat"},
    {"scope": "polygenic_scores", "operation": "prs.search_scores"},
    {"scope": "nutrition_related_markers", "operation": "nutrigenomics.list_domains"},
    {"scope": "structural_and_copy_number_variants"},
]

_GENEREVIEWS_ALZHEIMER = {
    "source": "GeneReviews: Alzheimer Disease Overview",
    "evidence_type": "expert_curation",
    "identifier": "NBK1161",
    "url": "https://www.ncbi.nlm.nih.gov/books/NBK1161/",
}
_FARRER_1997 = {
    "source": "Farrer et al. JAMA 1997, APOE genotype and Alzheimer disease meta-analysis",
    "evidence_type": "primary_literature",
    "identifier": "PMID:9343467",
    "url": "https://pubmed.ncbi.nlm.nih.gov/9343467/",
}
_GENEREVIEWS_AATD = {
    "source": "GeneReviews: Alpha-1 Antitrypsin Deficiency",
    "evidence_type": "expert_curation",
    "identifier": "NBK1519",
    "url": "https://www.ncbi.nlm.nih.gov/books/NBK1519/",
}
_GENEREVIEWS_HFE = {
    "source": "GeneReviews: HFE-Related Hemochromatosis",
    "evidence_type": "expert_curation",
    "identifier": "NBK1440",
    "url": "https://www.ncbi.nlm.nih.gov/books/NBK1440/",
}
_FEDER_1996 = {
    "source": "Feder et al. Nat Genet 1996, HFE variants in hereditary haemochromatosis",
    "evidence_type": "primary_literature",
    "identifier": "PMID:8696333",
    "url": "https://pubmed.ncbi.nlm.nih.gov/8696333/",
}
_CLARKE_2009 = {
    "source": "Clarke et al. N Engl J Med 2009, LPA variants, Lp(a) level, and coronary disease",
    "evidence_type": "primary_literature",
    "identifier": "PMID:20032323",
    "url": "https://pubmed.ncbi.nlm.nih.gov/20032323/",
}

DOMAIN_DEFINITIONS: dict[str, dict[str, Any]] = {
    "alzheimer_disease_apoe": {
        "label": "Late-onset Alzheimer disease risk (APOE)",
        "scope": "APOE ε2/ε3/ε4 haplotype from rs429358 and rs7412, for Alzheimer disease risk only.",
        "haplotype_system": "apoe_epsilon",
    },
    "venous_thrombosis": {
        "label": "Inherited venous thrombosis risk",
        "scope": "Factor V Leiden (F5) and prothrombin G20210A (F2).",
    },
    "hfe_hemochromatosis": {
        "label": "HFE-related hemochromatosis",
        "scope": "HFE p.Cys282Tyr (C282Y) and p.His63Asp (H63D).",
        "clinical_measurements": [
            {"measurement": "serum_ferritin", "label": "Serum ferritin", "loinc": "2276-4"},
            {"measurement": "transferrin_saturation", "label": "Transferrin (iron) saturation", "loinc": "2502-3"},
        ],
    },
    "alpha_1_antitrypsin_deficiency": {
        "label": "Alpha-1 antitrypsin deficiency",
        "scope": "SERPINA1 Pi*Z and Pi*S deficiency alleles.",
        "clinical_measurements": [
            {"measurement": "serum_alpha_1_antitrypsin", "label": "Serum alpha-1 antitrypsin level", "loinc": "1825-9"},
        ],
    },
    "lipoprotein_a": {
        "label": "Lipoprotein(a) and coronary disease risk",
        "scope": "Two LPA markers associated with raised lipoprotein(a).",
        "clinical_measurements": [
            {"measurement": "lipoprotein_a_mass", "label": "Lipoprotein(a), mass concentration", "loinc": "10835-7"},
            {"measurement": "lipoprotein_a_molar", "label": "Lipoprotein(a), molar concentration", "loinc": "43583-4"},
        ],
    },
    "coronary_artery_disease_9p21": {
        "label": "Coronary artery disease risk (9p21)",
        "scope": "The 9p21.3 common coronary artery disease association.",
    },
    "type_2_diabetes_tcf7l2": {
        "label": "Type 2 diabetes risk (TCF7L2)",
        "scope": "The TCF7L2 common type 2 diabetes association.",
        "clinical_measurements": [
            {"measurement": "hemoglobin_a1c", "label": "Hemoglobin A1c", "loinc": "4548-4"},
            {"measurement": "fasting_glucose", "label": "Fasting plasma glucose", "loinc": "1558-6"},
        ],
    },
}

MARKER_RECORDS: list[dict[str, Any]] = [
    {
        "record_id": "apoe_rs429358_e4",
        "domain": "alzheimer_disease_apoe",
        "gene": "APOE",
        "rsid": "rs429358",
        "allele_name": "APOE ε4-defining allele (p.Cys130Arg)",
        "effect_allele": "C",
        "other_allele": "T",
        "locus": {
            "GRCh37": {"chrom": "19", "pos": 45411941, "ref": "T"},
            "GRCh38": {"chrom": "19", "pos": 44908684, "ref": "T"},
        },
        "marker_class": "common_risk_allele",
        "evidence_tier": "established",
        "established_effect": (
            "C at rs429358 marks the APOE ε4 haplotype, the strongest common genetic risk factor for "
            "late-onset Alzheimer disease. Risk rises with each ε4 copy and differs by age, sex, and "
            "ancestry."
        ),
        "sources": [_GENEREVIEWS_ALZHEIMER, _FARRER_1997],
        "established_caveats": [
            "ε4 is neither necessary nor sufficient: many carriers never develop Alzheimer disease and many patients carry no ε4",
            "Effect size is best characterised in European-ancestry cohorts and differs in other ancestries",
            "Learning APOE status can be consequential; genetic counselling is commonly recommended",
        ],
        "out_of_scope_claims": [
            "Predicting whether or when a person will develop Alzheimer disease",
            "Diagnosing Alzheimer disease or explaining current memory symptoms",
            "Treatment eligibility or treatment-risk decisions",
        ],
    },
    {
        "record_id": "apoe_rs7412_e2",
        "domain": "alzheimer_disease_apoe",
        "gene": "APOE",
        "rsid": "rs7412",
        "allele_name": "APOE ε2-defining allele (p.Arg176Cys)",
        "effect_allele": "T",
        "other_allele": "C",
        "locus": {
            "GRCh37": {"chrom": "19", "pos": 45412079, "ref": "C"},
            "GRCh38": {"chrom": "19", "pos": 44908822, "ref": "C"},
        },
        "marker_class": "common_risk_allele",
        "evidence_tier": "established",
        "established_effect": (
            "T at rs7412 marks the APOE ε2 haplotype, associated with lower late-onset Alzheimer disease "
            "risk than the common ε3 haplotype."
        ),
        "sources": [_GENEREVIEWS_ALZHEIMER, _FARRER_1997],
        "established_caveats": [
            "A lower-risk genotype does not rule out Alzheimer disease",
            "Effect size is best characterised in European-ancestry cohorts and differs in other ancestries",
        ],
        "out_of_scope_claims": [
            "Ruling out future Alzheimer disease",
            "Lipid or cardiovascular conclusions",
        ],
    },
    {
        "record_id": "f5_rs6025_leiden",
        "domain": "venous_thrombosis",
        "gene": "F5",
        "rsid": "rs6025",
        "allele_name": "Factor V Leiden (p.Arg534Gln, legacy R506Q)",
        "effect_allele": "T",
        "other_allele": "C",
        "locus": {
            "GRCh37": {"chrom": "1", "pos": 169519049, "ref": "T"},
            "GRCh38": {"chrom": "1", "pos": 169549811, "ref": "C"},
        },
        "marker_class": "low_penetrance_monogenic_allele",
        "evidence_tier": "established",
        "established_effect": (
            "Factor V Leiden makes factor V resistant to inactivation by activated protein C and increases "
            "the risk of venous thromboembolism. Risk is higher with two copies and is amplified by "
            "oestrogen-containing contraception or hormone therapy, pregnancy, surgery, and immobility."
        ),
        "sources": [
            {
                "source": "GeneReviews: Factor V Leiden Thrombophilia",
                "evidence_type": "expert_curation",
                "identifier": "NBK1368",
                "url": "https://www.ncbi.nlm.nih.gov/books/NBK1368/",
            },
            {
                "source": "Bertina et al. Nature 1994, factor V mutation and activated protein C resistance",
                "evidence_type": "primary_literature",
                "identifier": "PMID:8164741",
                "url": "https://pubmed.ncbi.nlm.nih.gov/8164741/",
            },
        ],
        "established_caveats": [
            "Most people with one copy never have a venous clot",
            "Reports built on the GRCh37 (hg19) reference genome can label a person with no Leiden allele "
            "as 'alternate', '1/1', or 'homozygous variant' here, because the GRCh37 reference letter at "
            "this position is the Leiden allele itself; the effect-allele copy count is not affected",
        ],
        "out_of_scope_claims": [
            "Decisions to start, stop, or dose anticoagulation",
            "Predicting heart attack or stroke risk",
        ],
    },
    {
        "record_id": "f2_rs1799963_g20210a",
        "domain": "venous_thrombosis",
        "gene": "F2",
        "rsid": "rs1799963",
        "allele_name": "Prothrombin c.*97G>A (legacy G20210A)",
        "effect_allele": "A",
        "other_allele": "G",
        "locus": {
            "GRCh37": {"chrom": "11", "pos": 46761055, "ref": "G"},
            "GRCh38": {"chrom": "11", "pos": 46739505, "ref": "G"},
        },
        "marker_class": "low_penetrance_monogenic_allele",
        "evidence_tier": "established",
        "established_effect": (
            "The prothrombin 20210A allele raises plasma prothrombin and increases the risk of venous "
            "thromboembolism. Risk is further increased by the same circumstantial factors as Factor V "
            "Leiden and when both variants are present."
        ),
        "sources": [
            {
                "source": "GeneReviews: Prothrombin Thrombophilia",
                "evidence_type": "expert_curation",
                "identifier": "NBK1148",
                "url": "https://www.ncbi.nlm.nih.gov/books/NBK1148/",
            },
            {
                "source": "Poort et al. Blood 1996, prothrombin 3'-untranslated region variant and venous thrombosis",
                "evidence_type": "primary_literature",
                "identifier": "PMID:8916933",
                "url": "https://pubmed.ncbi.nlm.nih.gov/8916933/",
            },
        ],
        "established_caveats": ["Most people with one copy never have a venous clot"],
        "out_of_scope_claims": ["Decisions to start, stop, or dose anticoagulation"],
    },
    {
        "record_id": "hfe_rs1800562_c282y",
        "domain": "hfe_hemochromatosis",
        "gene": "HFE",
        "rsid": "rs1800562",
        "allele_name": "HFE p.Cys282Tyr (C282Y)",
        "effect_allele": "A",
        "other_allele": "G",
        "locus": {
            "GRCh37": {"chrom": "6", "pos": 26093141, "ref": "G"},
            "GRCh38": {"chrom": "6", "pos": 26092913, "ref": "G"},
        },
        "marker_class": "low_penetrance_monogenic_allele",
        "evidence_tier": "established",
        "established_effect": (
            "Two C282Y copies are the genotype behind most HFE-related hemochromatosis. Many homozygotes "
            "develop raised iron measures, but clinically significant iron overload is less common and is "
            "more frequent in men. One copy alone is a carrier state that does not usually cause iron overload."
        ),
        "sources": [_GENEREVIEWS_HFE, _FEDER_1996],
        "established_caveats": [
            "Iron status is assessed with transferrin saturation and serum ferritin, not genotype",
            "Penetrance of organ damage in homozygotes is incomplete",
        ],
        "out_of_scope_claims": [
            "Diagnosing iron overload without iron studies",
            "Phlebotomy or other treatment decisions",
        ],
    },
    {
        "record_id": "hfe_rs1799945_h63d",
        "domain": "hfe_hemochromatosis",
        "gene": "HFE",
        "rsid": "rs1799945",
        "allele_name": "HFE p.His63Asp (H63D)",
        "effect_allele": "G",
        "other_allele": "C",
        "locus": {
            "GRCh37": {"chrom": "6", "pos": 26091179, "ref": "C"},
            "GRCh38": {"chrom": "6", "pos": 26090951, "ref": "C"},
        },
        "marker_class": "low_penetrance_monogenic_allele",
        "evidence_tier": "established",
        "established_effect": (
            "H63D matters mainly together with C282Y: people with one copy of each have a low risk of iron "
            "overload, usually only with other contributing factors. H63D on its own, in one or two copies, "
            "is generally not associated with clinically significant iron overload."
        ),
        "sources": [_GENEREVIEWS_HFE, _FEDER_1996],
        "established_caveats": [
            "Iron status is assessed with transferrin saturation and serum ferritin, not genotype",
            "H63D is common; carrying it is typical rather than exceptional",
            "Unphased genotypes do not show whether C282Y and H63D sit on opposite chromosomes",
        ],
        "out_of_scope_claims": [
            "Diagnosing iron overload without iron studies",
            "Phlebotomy or other treatment decisions",
        ],
    },
    {
        "record_id": "serpina1_rs28929474_piz",
        "domain": "alpha_1_antitrypsin_deficiency",
        "gene": "SERPINA1",
        "rsid": "rs28929474",
        "allele_name": "SERPINA1 Pi*Z (p.Glu366Lys, legacy E342K)",
        "effect_allele": "T",
        "other_allele": "C",
        "locus": {
            "GRCh37": {"chrom": "14", "pos": 94844947, "ref": "C"},
            "GRCh38": {"chrom": "14", "pos": 94378610, "ref": "C"},
        },
        "marker_class": "low_penetrance_monogenic_allele",
        "evidence_tier": "established",
        "established_effect": (
            "Two Pi*Z copies cause severe alpha-1 antitrypsin deficiency, with increased risk of emphysema "
            "(strongly smoking-dependent) and liver disease. One copy lowers alpha-1 antitrypsin modestly "
            "and carries a smaller, mainly smoking-dependent increase in lung disease risk."
        ),
        "sources": [_GENEREVIEWS_AATD],
        "established_caveats": [
            "Deficiency is confirmed by serum alpha-1 antitrypsin level and protein phenotyping",
            "Other, rarer SERPINA1 deficiency alleles are not covered by this marker",
        ],
        "out_of_scope_claims": [
            "Diagnosing lung or liver disease",
            "Augmentation therapy decisions",
        ],
    },
    {
        "record_id": "serpina1_rs17580_pis",
        "domain": "alpha_1_antitrypsin_deficiency",
        "gene": "SERPINA1",
        "rsid": "rs17580",
        "allele_name": "SERPINA1 Pi*S (p.Glu288Val, legacy E264V)",
        "effect_allele": "A",
        "other_allele": "T",
        "locus": {
            "GRCh37": {"chrom": "14", "pos": 94847262, "ref": "T"},
            "GRCh38": {"chrom": "14", "pos": 94380925, "ref": "T"},
        },
        "marker_class": "low_penetrance_monogenic_allele",
        "evidence_tier": "established",
        "established_effect": (
            "Pi*S mildly lowers alpha-1 antitrypsin. Disease risk is mainly relevant when Pi*S is inherited "
            "together with Pi*Z, particularly in smokers; Pi*S alone is usually not associated with disease."
        ),
        "sources": [_GENEREVIEWS_AATD],
        "established_caveats": [
            "Deficiency is confirmed by serum alpha-1 antitrypsin level and protein phenotyping",
        ],
        "out_of_scope_claims": ["Diagnosing lung or liver disease"],
    },
    {
        "record_id": "lpa_rs10455872",
        "domain": "lipoprotein_a",
        "gene": "LPA",
        "rsid": "rs10455872",
        "allele_name": "LPA rs10455872 G",
        "effect_allele": "G",
        "other_allele": "A",
        "locus": {
            "GRCh37": {"chrom": "6", "pos": 161010118, "ref": "A"},
            "GRCh38": {"chrom": "6", "pos": 160589086, "ref": "A"},
        },
        "marker_class": "common_association_marker",
        "evidence_tier": "established",
        "established_effect": (
            "The G allele is associated with higher lipoprotein(a) concentration and with increased "
            "coronary disease risk."
        ),
        "sources": [_CLARKE_2009],
        "established_caveats": [
            "Lipoprotein(a) is measured directly with a blood test, which is more informative than this marker",
            "The marker captures only part of lipoprotein(a) variation and is less informative outside European ancestry",
        ],
        "out_of_scope_claims": ["Estimating a lipoprotein(a) level", "Lipid-lowering treatment decisions"],
    },
    {
        "record_id": "lpa_rs3798220",
        "domain": "lipoprotein_a",
        "gene": "LPA",
        "rsid": "rs3798220",
        "allele_name": "LPA rs3798220 C (p.Ile4399Met)",
        "effect_allele": "C",
        "other_allele": "T",
        "locus": {
            "GRCh37": {"chrom": "6", "pos": 160961137, "ref": "T"},
            "GRCh38": {"chrom": "6", "pos": 160540105, "ref": "T"},
        },
        "marker_class": "common_association_marker",
        "evidence_tier": "established",
        "established_effect": (
            "The C allele is associated with higher lipoprotein(a) concentration and with increased "
            "coronary disease risk."
        ),
        "sources": [_CLARKE_2009],
        "established_caveats": [
            "Lipoprotein(a) is measured directly with a blood test, which is more informative than this marker",
            "The marker captures only part of lipoprotein(a) variation and is less informative outside European ancestry",
        ],
        "out_of_scope_claims": ["Estimating a lipoprotein(a) level", "Lipid-lowering treatment decisions"],
    },
    {
        "record_id": "chr9p21_rs1333049",
        "domain": "coronary_artery_disease_9p21",
        "gene": "9p21.3 locus",
        "rsid": "rs1333049",
        "allele_name": "9p21.3 rs1333049 C",
        "effect_allele": "C",
        "other_allele": "G",
        "locus": {
            "GRCh37": {"chrom": "9", "pos": 22125503, "ref": "G"},
            "GRCh38": {"chrom": "9", "pos": 22125504, "ref": "G"},
        },
        "marker_class": "common_association_marker",
        "evidence_tier": "established",
        "established_effect": (
            "Each C allele at the 9p21.3 locus is associated with a modestly higher risk of coronary "
            "artery disease. It is the most widely replicated common coronary artery disease association."
        ),
        "sources": [
            {
                "source": "Wellcome Trust Case Control Consortium, Nature 2007",
                "evidence_type": "primary_literature",
                "identifier": "PMID:17554300",
                "url": "https://pubmed.ncbi.nlm.nih.gov/17554300/",
            },
            {
                "source": "Samani et al. N Engl J Med 2007, genomewide association analysis of coronary artery disease",
                "evidence_type": "primary_literature",
                "identifier": "PMID:17634449",
                "url": "https://pubmed.ncbi.nlm.nih.gov/17634449/",
            },
        ],
        "established_caveats": [
            "The allele is common; carrying it is typical rather than exceptional",
            "Its effect is small next to blood pressure, lipids, smoking, and diabetes",
            "One marker is not a polygenic score",
        ],
        "out_of_scope_claims": [
            "Predicting an individual's heart attack risk",
            "Replacing clinical cardiovascular risk assessment",
        ],
    },
    {
        "record_id": "tcf7l2_rs7903146",
        "domain": "type_2_diabetes_tcf7l2",
        "gene": "TCF7L2",
        "rsid": "rs7903146",
        "allele_name": "TCF7L2 rs7903146 T",
        "effect_allele": "T",
        "other_allele": "C",
        "locus": {
            "GRCh37": {"chrom": "10", "pos": 114758349, "ref": "C"},
            "GRCh38": {"chrom": "10", "pos": 112998590, "ref": "C"},
        },
        "marker_class": "common_association_marker",
        "evidence_tier": "established",
        "established_effect": (
            "Each T allele is associated with a higher risk of type 2 diabetes. It is one of the most "
            "widely replicated common type 2 diabetes associations."
        ),
        "sources": [
            {
                "source": "Grant et al. Nat Genet 2006, TCF7L2 variant and type 2 diabetes",
                "evidence_type": "primary_literature",
                "identifier": "PMID:16415884",
                "url": "https://pubmed.ncbi.nlm.nih.gov/16415884/",
            },
        ],
        "established_caveats": [
            "Weight, activity, diet, and family history outweigh this single marker",
            "Allele frequency differs widely by ancestry",
            "Glucose status is assessed with fasting glucose or HbA1c, not genotype",
        ],
        "out_of_scope_claims": [
            "Diagnosing diabetes or prediabetes",
            "Choosing diabetes medication",
        ],
    },
]


def marker_records(domain_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Curated records in catalog order, optionally limited to declared domains."""

    if not domain_ids:
        return list(MARKER_RECORDS)
    wanted = set(domain_ids)
    return [record for record in MARKER_RECORDS if record["domain"] in wanted]


def marker_domains_at(
    *, rsid: str | None = None, genome_build: str | None = None, chrom: str | None = None, pos: int | None = None
) -> list[str]:
    """Domains whose curated markers sit at this rsID or at this position."""

    domains: list[str] = []
    for record in MARKER_RECORDS:
        locus = record["locus"].get(genome_build or "") or {}
        at_position = chrom is not None and (locus.get("chrom"), locus.get("pos")) == (str(chrom), pos)
        if (rsid is not None and record["rsid"] == rsid) or at_position:
            if record["domain"] not in domains:
                domains.append(record["domain"])
    return domains


def domain_summary() -> list[dict[str, Any]]:
    summary = []
    for domain_id, definition in DOMAIN_DEFINITIONS.items():
        summary.append(
            {
                "domain_id": domain_id,
                "label": definition["label"],
                "scope": definition["scope"],
                "clinical_measurements": definition.get("clinical_measurements", []),
                "markers": [
                    {"rsid": record["rsid"], "gene": record["gene"], "allele_name": record["allele_name"]}
                    for record in MARKER_RECORDS
                    if record["domain"] == domain_id
                ],
            }
        )
    return summary
