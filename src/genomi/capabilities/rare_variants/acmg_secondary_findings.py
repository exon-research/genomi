"""The ACMG secondary-findings gene list, version 3.3, as a declared screen scope."""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]

LIST_VERSION = "ACMG SF v3.3"
LIST_SOURCE = {
    "list_version": LIST_VERSION,
    "publisher": "American College of Medical Genetics and Genomics",
    "citation": (
        "Lee K, Abul-Husn NS, et al. ACMG SF v3.3 list for reporting of secondary findings in "
        "clinical exome and genome sequencing: A policy statement of the American College of Medical Genetics "
        "and Genomics (ACMG). Genet Med. 2025;27(8):101454."
    ),
    "doi": "10.1016/j.gim.2025.101454",
    "pmid": "40568962",
    "url": "https://doi.org/10.1016/j.gim.2025.101454",
}

# Which ClinVar variants of a gene the list reports, and in how many copies.
ONE_COPY = "pathogenic_or_likely_pathogenic_in_one_copy"
TWO_COPIES = "pathogenic_or_likely_pathogenic_in_two_copies"
TRUNCATING_ONE_COPY = "truncating_pathogenic_or_likely_pathogenic_in_one_copy"
HFE_C282Y_TWO_COPIES = "hfe_c282y_in_two_copies"
REPORTING_RULES = (ONE_COPY, TWO_COPIES, TRUNCATING_ONE_COPY, HFE_C282Y_TWO_COPIES)
HFE_C282Y_RSID = "rs1800562"

_AD = "autosomal_dominant"
_AR = "autosomal_recessive"
_XL = "x_linked"
_SD = "semidominant"

# (phenotype category, condition, inheritance, reporting rule, genes)
_ENTRIES: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("cancer", "Familial adenomatous polyposis", _AD, ONE_COPY, ("APC",)),
    ("cancer", "Familial medullary thyroid cancer / multiple endocrine neoplasia type 2", _AD, ONE_COPY, ("RET",)),
    ("cancer", "Hereditary breast and/or ovarian cancer", _AD, ONE_COPY, ("BRCA1", "BRCA2", "PALB2")),
    (
        "cancer",
        "Hereditary paraganglioma-pheochromocytoma syndrome",
        _AD,
        ONE_COPY,
        ("SDHD", "SDHAF2", "SDHC", "SDHB", "MAX", "TMEM127"),
    ),
    ("cancer", "Juvenile polyposis syndrome", _AD, ONE_COPY, ("BMPR1A", "SMAD4")),
    ("cancer", "Li-Fraumeni syndrome", _AD, ONE_COPY, ("TP53",)),
    ("cancer", "Lynch syndrome", _AD, ONE_COPY, ("MLH1", "MSH2", "MSH6", "PMS2")),
    ("cancer", "Multiple endocrine neoplasia type 1", _AD, ONE_COPY, ("MEN1",)),
    ("cancer", "MUTYH-associated polyposis", _AR, TWO_COPIES, ("MUTYH",)),
    ("cancer", "NF2-related schwannomatosis", _AD, ONE_COPY, ("NF2",)),
    ("cancer", "Peutz-Jeghers syndrome", _AD, ONE_COPY, ("STK11",)),
    ("cancer", "PTEN hamartoma tumor syndrome", _AD, ONE_COPY, ("PTEN",)),
    ("cancer", "Retinoblastoma", _AD, ONE_COPY, ("RB1",)),
    ("cancer", "Tuberous sclerosis complex", _AD, ONE_COPY, ("TSC1", "TSC2")),
    ("cancer", "von Hippel-Lindau syndrome", _AD, ONE_COPY, ("VHL",)),
    ("cancer", "WT1-related Wilms tumor", _AD, ONE_COPY, ("WT1",)),
    (
        "cardiovascular",
        "Heritable thoracic aortic disease",
        _AD,
        ONE_COPY,
        ("FBN1", "TGFBR1", "TGFBR2", "SMAD3", "ACTA2", "MYH11"),
    ),
    (
        "cardiovascular",
        "Arrhythmogenic right ventricular cardiomyopathy",
        _AD,
        ONE_COPY,
        ("PKP2", "DSP", "DSC2", "TMEM43", "DSG2"),
    ),
    ("cardiovascular", "Catecholaminergic polymorphic ventricular tachycardia", _AD, ONE_COPY, ("RYR2",)),
    ("cardiovascular", "Catecholaminergic polymorphic ventricular tachycardia", _AR, TWO_COPIES, ("CASQ2", "TRDN")),
    (
        "cardiovascular",
        "Dilated cardiomyopathy",
        _AD,
        ONE_COPY,
        ("TNNT2", "LMNA", "FLNC", "BAG3", "DES", "RBM20", "TNNC1", "PLN"),
    ),
    ("cardiovascular", "Dilated cardiomyopathy", _AD, TRUNCATING_ONE_COPY, ("TTN",)),
    ("cardiovascular", "Ehlers-Danlos syndrome, vascular type", _AD, ONE_COPY, ("COL3A1",)),
    ("cardiovascular", "Familial hypercholesterolemia", _SD, ONE_COPY, ("LDLR",)),
    ("cardiovascular", "Familial hypercholesterolemia", _AD, ONE_COPY, ("APOB", "PCSK9")),
    (
        "cardiovascular",
        "Hypertrophic cardiomyopathy",
        _AD,
        ONE_COPY,
        ("MYH7", "MYBPC3", "TNNI3", "TPM1", "MYL3", "ACTC1", "PRKAG2", "MYL2"),
    ),
    ("cardiovascular", "Long QT syndrome", _AD, ONE_COPY, ("KCNQ1", "KCNH2", "CALM1", "CALM2", "CALM3")),
    ("cardiovascular", "Long QT syndrome type 3 / Brugada syndrome", _AD, ONE_COPY, ("SCN5A",)),
    ("inborn_errors_of_metabolism", "Biotinidase deficiency", _AR, TWO_COPIES, ("BTD",)),
    ("inborn_errors_of_metabolism", "Cerebrotendinous xanthomatosis", _AR, TWO_COPIES, ("CYP27A1",)),
    ("inborn_errors_of_metabolism", "Fabry disease", _XL, ONE_COPY, ("GLA",)),
    ("inborn_errors_of_metabolism", "Ornithine transcarbamylase deficiency", _XL, ONE_COPY, ("OTC",)),
    ("inborn_errors_of_metabolism", "Pompe disease", _AR, TWO_COPIES, ("GAA",)),
    ("inborn_errors_of_metabolism", "X-linked adrenoleukodystrophy", _XL, ONE_COPY, ("ABCD1",)),
    ("miscellaneous", "Hereditary hemochromatosis", _AR, HFE_C282Y_TWO_COPIES, ("HFE",)),
    ("miscellaneous", "Hereditary hemorrhagic telangiectasia", _AD, ONE_COPY, ("ACVRL1", "ENG")),
    ("miscellaneous", "Malignant hyperthermia", _AD, ONE_COPY, ("RYR1", "CACNA1S")),
    ("miscellaneous", "Maturity-onset diabetes of the young", _AD, ONE_COPY, ("HNF1A",)),
    ("miscellaneous", "RPE65-related retinopathy", _AR, TWO_COPIES, ("RPE65",)),
    ("miscellaneous", "Wilson disease", _AR, TWO_COPIES, ("ATP7B",)),
    ("miscellaneous", "Hereditary transthyretin amyloidosis", _AD, ONE_COPY, ("TTR",)),
)

GENES: dict[str, JsonObject] = {
    gene: {
        "gene": gene,
        "condition": condition,
        "phenotype_category": category,
        "inheritance": inheritance,
        "reporting_rule": rule,
    }
    for category, condition, inheritance, rule, genes in _ENTRIES
    for gene in genes
}

# What a screen of ClinVar records at listed genes cannot show.
NOT_COVERED_BY_SCREEN = (
    "variants_without_a_clinvar_pathogenic_or_likely_pathogenic_classification",
    "variants_absent_from_the_installed_clinvar_release",
    "copy_number_and_structural_variants",
    "ambiguous_gene_and_consequence_assignments",
    "condition_specific_classification_and_transcript_relevance",
    "genes_outside_the_acmg_secondary_findings_list",
)


def gene_list() -> list[JsonObject]:
    return [dict(GENES[gene]) for gene in sorted(GENES)]
