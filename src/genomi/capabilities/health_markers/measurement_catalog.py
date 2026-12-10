"""Lab measurements a person can set beside their curated marker genotypes.

A genotype states a predisposition; a measurement states what was observed in
the body on one date. This catalogue declares which measurements Genomi
accepts, the units each is reported in, and the cited thresholds or reference
intervals a supplied value is placed against.

Rules for every row, changed by curation commit only:

- A threshold or reference interval carries the public guideline or source
  record it was read from. A pair with no cited threshold linking the genotype
  to the measurement declares none, and both sides are returned uncompared.
- A threshold is stored once per unit exactly as its source states it. Values
  are converted only between spellings of the same quantity (µg/L and ng/mL,
  g/L and mg/dL). Lipoprotein(a) mass and molar concentrations are separate
  analytes because the cited consensus statement advises against a standard
  conversion factor.
- ``accepted_range`` is an input bound wide enough to hold any value a
  laboratory reports for a living person, so a value typed in the wrong unit
  is refused. It is not a reference range.
"""
from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]

RAISED = "raised_threshold_met"
INTERMEDIATE = "intermediate_threshold_met"
NO_THRESHOLD_MET = "no_cited_threshold_met"

PREDISPOSITION_PRESENT = "present"
PREDISPOSITION_LOW_PENETRANCE = "low_penetrance"
PREDISPOSITION_NOT_OBSERVED = "not_observed_at_screened_markers"

MAX_MEASUREMENTS = 50

SOURCES: dict[str, JsonObject] = {
    "easl_haemochromatosis_2022": {
        "source": "EASL Clinical Practice Guidelines on haemochromatosis, J Hepatol 2022",
        "evidence_type": "clinical_practice_guideline",
        "identifier": "PMID:35662478",
        "url": "https://pubmed.ncbi.nlm.nih.gov/35662478/",
    },
    "genereviews_hfe": {
        "source": "GeneReviews: HFE-Related Hemochromatosis",
        "evidence_type": "expert_curation",
        "identifier": "NBK1440",
        "url": "https://www.ncbi.nlm.nih.gov/books/NBK1440/",
    },
    "aha_acc_cholesterol_2018": {
        "source": "Grundy et al. Circulation 2019, 2018 AHA/ACC guideline on the management of blood cholesterol",
        "evidence_type": "clinical_practice_guideline",
        "identifier": "PMID:30586774",
        "url": "https://pubmed.ncbi.nlm.nih.gov/30586774/",
    },
    "eas_lipoprotein_a_2022": {
        "source": "Kronenberg et al. Eur Heart J 2022, European Atherosclerosis Society lipoprotein(a) consensus statement",
        "evidence_type": "consensus_statement",
        "identifier": "PMID:36036785",
        "url": "https://pubmed.ncbi.nlm.nih.gov/36036785/",
    },
    "ada_diagnosis_2024": {
        "source": (
            "American Diabetes Association, Diagnosis and Classification of Diabetes: "
            "Standards of Care in Diabetes 2024, Diabetes Care 2024"
        ),
        "evidence_type": "clinical_practice_guideline",
        "identifier": "PMID:38078589",
        "url": "https://pubmed.ncbi.nlm.nih.gov/38078589/",
    },
    "genereviews_aatd": {
        "source": "GeneReviews: Alpha-1 Antitrypsin Deficiency, Table 4 (serum AAT level by protein variant)",
        "evidence_type": "expert_curation",
        "identifier": "NBK1519",
        "url": "https://www.ncbi.nlm.nih.gov/books/NBK1519/",
    },
    "bennet_apoe_lipids_2007": {
        "source": "Bennet et al. JAMA 2007, APOE genotypes, lipid levels, and coronary risk meta-analysis",
        "evidence_type": "primary_literature",
        "identifier": "PMID:17878422",
        "url": "https://pubmed.ncbi.nlm.nih.gov/17878422/",
    },
    "clarke_lpa_2009": {
        "source": "Clarke et al. N Engl J Med 2009, LPA variants, Lp(a) level, and coronary disease",
        "evidence_type": "primary_literature",
        "identifier": "PMID:20032323",
        "url": "https://pubmed.ncbi.nlm.nih.gov/20032323/",
    },
    "grant_tcf7l2_2006": {
        "source": "Grant et al. Nat Genet 2006, TCF7L2 variant and type 2 diabetes",
        "evidence_type": "primary_literature",
        "identifier": "PMID:16415884",
        "url": "https://pubmed.ncbi.nlm.nih.gov/16415884/",
    },
}

# Every spelling a unit is accepted in, keyed by the spelling with spaces
# removed, letters lowered, and the Greek mu written as the micro sign.
UNIT_SPELLINGS: dict[str, str] = {
    "%": "%",
    "percent": "%",
    "mg/dl": "mg/dL",
    "g/l": "g/L",
    "µg/l": "µg/L",
    "ug/l": "µg/L",
    "mcg/l": "µg/L",
    "ng/ml": "ng/mL",
    "µmol/l": "µmol/L",
    "umol/l": "µmol/L",
    "µm": "µmol/L",
    "um": "µmol/L",
    "nmol/l": "nmol/L",
    "mmol/l": "mmol/L",
    "mmol/mol": "mmol/mol",
}

# ``units`` are the units thresholds are stored in, each with its accepted
# value range. ``same_quantity_units`` are other spellings of one of those
# quantities with the exact factor to it. Analytes sharing a ``measurand``
# report one substance in units that are not converted into each other.
ANALYTES: dict[str, JsonObject] = {
    "serum_ferritin": {
        "label": "Serum ferritin",
        "loinc": "2276-4",
        "units": {"µg/L": (1, 100000)},
        "same_quantity_units": {"ng/mL": ("µg/L", 1)},
    },
    "transferrin_saturation": {
        "label": "Transferrin (iron) saturation",
        "loinc": "2502-3",
        "units": {"%": (1, 150)},
    },
    "serum_alpha_1_antitrypsin": {
        "label": "Serum alpha-1 antitrypsin level",
        "loinc": "1825-9",
        "units": {"mg/dL": (0, 1000), "µmol/L": (0, 200)},
        "same_quantity_units": {"g/L": ("mg/dL", 100)},
    },
    "lipoprotein_a_mass": {
        "label": "Lipoprotein(a), mass concentration",
        "measurand": "lipoprotein_a",
        "loinc": "10835-7",
        "units": {"mg/dL": (0, 1000)},
    },
    "lipoprotein_a_molar": {
        "label": "Lipoprotein(a), molar concentration",
        "measurand": "lipoprotein_a",
        "loinc": "43583-4",
        "units": {"nmol/L": (0, 2500)},
    },
    "hemoglobin_a1c": {
        "label": "Hemoglobin A1c",
        "loinc": "4548-4",
        "units": {"%": (3, 20), "mmol/mol": (9, 195)},
    },
    "fasting_glucose": {
        "label": "Fasting plasma glucose",
        "loinc": "1558-6",
        "units": {"mg/dL": (20, 1000), "mmol/L": (1.1, 55.5)},
    },
    "ldl_cholesterol": {
        "label": "LDL cholesterol",
        "loinc": "2089-1",
        "units": {"mg/dL": (5, 1000), "mmol/L": (0.1, 26)},
    },
}


def _threshold(
    threshold_id: str,
    criterion: str,
    unit: str,
    comparator: str,
    value: float,
    level: str,
    source_id: str,
    *,
    applies_to: str | None = None,
) -> JsonObject:
    threshold: JsonObject = {
        "threshold_id": threshold_id,
        "criterion": criterion,
        "unit": unit,
        "comparator": comparator,
        "value": value,
        "level_when_met": level,
        "source_id": source_id,
    }
    if applies_to:
        threshold["applies_to"] = applies_to
    return threshold


_EASL = "easl_haemochromatosis_2022"
_AHA = "aha_acc_cholesterol_2018"
_EAS = "eas_lipoprotein_a_2022"
_ADA = "ada_diagnosis_2024"
_EASL_CRITERION = "Serum component of provisional iron overload in p.Cys282Tyr homozygotes"
_EASL_FEMALES = "females"
_EASL_MALES = "males_and_postmenopausal_women"
_ADA_DIABETES = "Diabetes criterion (a diagnosis needs a second confirming test)"
_ADA_PREDIABETES = "Prediabetes criterion"
_EAS_GREY_ZONE = "Lower bound of the grey zone between ruling risk out and ruling it in"
_AHA_RISK_ENHANCING = "Risk-enhancing factor"
_AHA_LDL_RISK_ENHANCING = "Risk-enhancing factor when persistently at or above this level"
_AHA_LDL_SEVERE = "Severe hypercholesterolemia"
_LPA_RELATION = "The screened LPA alleles are associated with a higher lipoprotein(a) concentration."

# One row per measurement and the marker domain whose genotype bears on it.
#
# ``shows_marker_effect`` is true when the measurement shows whether the
# marker's own curated effect is being expressed, false when the genotype has
# a cited association with the measurement outside that curated effect.
# ``thresholds`` place the measurement whatever the genotype. With
# ``compares_genotype`` the level they give is related to the genotype's
# predisposition. ``genotype_intervals`` instead relate the measurement to the
# interval cited for the observed genotype class.
MEASUREMENT_PAIRS: list[JsonObject] = [
    {
        "analyte": "serum_ferritin",
        "domain": "hfe_hemochromatosis",
        "shows_marker_effect": True,
        "relation": (
            "In people with two copies of HFE p.Cys282Tyr, serum ferritin above the cited threshold together "
            "with transferrin saturation above its threshold is the serum evidence of iron overload. Ferritin "
            "is an acute-phase reactant and also rises with inflammation and liver disease without iron overload."
        ),
        "relation_source_ids": [_EASL, "genereviews_hfe"],
        "compares_genotype": True,
        "thresholds": [
            _threshold("ferritin_females", _EASL_CRITERION, "µg/L", ">", 200, RAISED, _EASL, applies_to=_EASL_FEMALES),
            _threshold("ferritin_males", _EASL_CRITERION, "µg/L", ">", 300, RAISED, _EASL, applies_to=_EASL_MALES),
        ],
    },
    {
        "analyte": "transferrin_saturation",
        "domain": "hfe_hemochromatosis",
        "shows_marker_effect": True,
        "relation": (
            "In people with two copies of HFE p.Cys282Tyr, transferrin saturation above the cited threshold "
            "together with serum ferritin above its threshold is the serum evidence of iron overload."
        ),
        "relation_source_ids": [_EASL],
        "compares_genotype": True,
        "thresholds": [
            _threshold(
                "transferrin_saturation_females", _EASL_CRITERION, "%", ">", 45, RAISED, _EASL, applies_to=_EASL_FEMALES
            ),
            _threshold(
                "transferrin_saturation_males", _EASL_CRITERION, "%", ">", 50, RAISED, _EASL, applies_to=_EASL_MALES
            ),
        ],
    },
    {
        "analyte": "serum_alpha_1_antitrypsin",
        "domain": "alpha_1_antitrypsin_deficiency",
        "shows_marker_effect": True,
        "relation": (
            "Serum alpha-1 antitrypsin is lower with each Pi*S and Pi*Z allele. Each genotype has a cited 5th "
            "to 95th percentile interval; the intervals of neighbouring genotypes overlap, and the level rises "
            "during acute inflammation."
        ),
        "relation_source_ids": ["genereviews_aatd"],
        "interval_source_id": "genereviews_aatd",
        "genotype_intervals": {
            "pi_mm": {"µmol/L": (20, 53), "mg/dL": (102, 254)},
            "pi_ms": {"µmol/L": (18, 52), "mg/dL": (86, 218)},
            "pi_mz": {"µmol/L": (15, 42), "mg/dL": (62, 151)},
            "pi_ss": {"µmol/L": (20, 48), "mg/dL": (43, 154)},
            "pi_sz": {"µmol/L": (10, 23), "mg/dL": (33, 108)},
            "pi_zz": {"µmol/L": (3.4, 7), "mg/dL": (None, 52)},
        },
    },
    {
        "analyte": "lipoprotein_a_mass",
        "domain": "lipoprotein_a",
        "shows_marker_effect": True,
        "relation": _LPA_RELATION,
        "relation_source_ids": ["clarke_lpa_2009"],
        "compares_genotype": True,
        "thresholds": [
            _threshold("lipoprotein_a_mass_grey_zone", _EAS_GREY_ZONE, "mg/dL", ">=", 30, INTERMEDIATE, _EAS),
            _threshold("lipoprotein_a_mass_risk_enhancing", _AHA_RISK_ENHANCING, "mg/dL", ">=", 50, RAISED, _AHA),
        ],
    },
    {
        "analyte": "lipoprotein_a_molar",
        "domain": "lipoprotein_a",
        "shows_marker_effect": True,
        "relation": _LPA_RELATION,
        "relation_source_ids": ["clarke_lpa_2009"],
        "compares_genotype": True,
        "thresholds": [
            _threshold("lipoprotein_a_molar_grey_zone", _EAS_GREY_ZONE, "nmol/L", ">=", 75, INTERMEDIATE, _EAS),
            _threshold("lipoprotein_a_molar_risk_enhancing", _AHA_RISK_ENHANCING, "nmol/L", ">=", 125, RAISED, _AHA),
        ],
    },
    {
        "analyte": "hemoglobin_a1c",
        "domain": "type_2_diabetes_tcf7l2",
        "shows_marker_effect": True,
        "relation": (
            "Each TCF7L2 rs7903146 T allele is associated with a higher risk of type 2 diabetes; hemoglobin "
            "A1c shows whether blood glucose has been in the prediabetes or diabetes range."
        ),
        "relation_source_ids": ["grant_tcf7l2_2006", _ADA],
        "compares_genotype": True,
        "thresholds": [
            _threshold("hemoglobin_a1c_prediabetes_percent", _ADA_PREDIABETES, "%", ">=", 5.7, INTERMEDIATE, _ADA),
            _threshold("hemoglobin_a1c_diabetes_percent", _ADA_DIABETES, "%", ">=", 6.5, RAISED, _ADA),
            _threshold("hemoglobin_a1c_prediabetes_mmol_mol", _ADA_PREDIABETES, "mmol/mol", ">=", 39, INTERMEDIATE, _ADA),
            _threshold("hemoglobin_a1c_diabetes_mmol_mol", _ADA_DIABETES, "mmol/mol", ">=", 48, RAISED, _ADA),
        ],
    },
    {
        "analyte": "fasting_glucose",
        "domain": "type_2_diabetes_tcf7l2",
        "shows_marker_effect": True,
        "relation": (
            "Each TCF7L2 rs7903146 T allele is associated with a higher risk of type 2 diabetes; fasting "
            "plasma glucose shows whether blood glucose is in the prediabetes or diabetes range."
        ),
        "relation_source_ids": ["grant_tcf7l2_2006", _ADA],
        "compares_genotype": True,
        "thresholds": [
            _threshold("fasting_glucose_prediabetes_mg_dl", _ADA_PREDIABETES, "mg/dL", ">=", 100, INTERMEDIATE, _ADA),
            _threshold("fasting_glucose_diabetes_mg_dl", _ADA_DIABETES, "mg/dL", ">=", 126, RAISED, _ADA),
            _threshold("fasting_glucose_prediabetes_mmol_l", _ADA_PREDIABETES, "mmol/L", ">=", 5.6, INTERMEDIATE, _ADA),
            _threshold("fasting_glucose_diabetes_mmol_l", _ADA_DIABETES, "mmol/L", ">=", 7.0, RAISED, _ADA),
        ],
    },
    {
        "analyte": "ldl_cholesterol",
        "domain": "alzheimer_disease_apoe",
        "shows_marker_effect": False,
        "relation": (
            "Mean LDL cholesterol rises approximately linearly across APOE genotypes ordered ε2/ε2, ε2/ε3, "
            "ε2/ε4, ε3/ε3, ε3/ε4, ε4/ε4. This is a difference between group averages; no cited threshold says "
            "what LDL cholesterol a genotype should show."
        ),
        "relation_source_ids": ["bennet_apoe_lipids_2007"],
        "thresholds": [
            _threshold("ldl_cholesterol_risk_enhancing_mg_dl", _AHA_LDL_RISK_ENHANCING, "mg/dL", ">=", 160, RAISED, _AHA),
            _threshold("ldl_cholesterol_severe_mg_dl", _AHA_LDL_SEVERE, "mg/dL", ">=", 190, RAISED, _AHA),
            _threshold("ldl_cholesterol_risk_enhancing_mmol_l", _AHA_LDL_RISK_ENHANCING, "mmol/L", ">=", 4.1, RAISED, _AHA),
            _threshold("ldl_cholesterol_severe_mmol_l", _AHA_LDL_SEVERE, "mmol/L", ">=", 4.9, RAISED, _AHA),
        ],
    },
]

# How confidently read effect-allele copies at a domain's markers name a
# genotype class. ``when`` lists alternative copy patterns; a class holds when
# every marker of one pattern was read with a listed copy count (``None`` in a
# list also accepts a marker that was not read). Classes of one domain do not
# overlap. A domain with a haplotype system (APOE) takes its class from that
# haplotype call instead.
GENOTYPE_CLASSES: dict[str, JsonObject] = {
    "hfe_hemochromatosis": {
        "assumptions": ["p_cys282tyr_and_p_his63asp_on_opposite_chromosomes"],
        "classes": [
            {
                "genotype_class": "c282y_homozygous",
                "label": "Two copies of HFE p.Cys282Tyr",
                "when": [{"rs1800562": [2], "rs1799945": [0, None]}],
                "predisposition": PREDISPOSITION_PRESENT,
            },
            {
                "genotype_class": "c282y_h63d_compound_heterozygous",
                "label": "One copy of HFE p.Cys282Tyr and one of p.His63Asp",
                "when": [{"rs1800562": [1], "rs1799945": [1]}],
                "predisposition": PREDISPOSITION_LOW_PENETRANCE,
            },
            {
                "genotype_class": "h63d_homozygous",
                "label": "Two copies of HFE p.His63Asp",
                "when": [{"rs1800562": [0], "rs1799945": [2]}],
                "predisposition": PREDISPOSITION_LOW_PENETRANCE,
            },
            {
                "genotype_class": "c282y_heterozygous",
                "label": "One copy of HFE p.Cys282Tyr (carrier)",
                "when": [{"rs1800562": [1], "rs1799945": [0]}],
                "predisposition": PREDISPOSITION_NOT_OBSERVED,
            },
            {
                "genotype_class": "h63d_heterozygous",
                "label": "One copy of HFE p.His63Asp",
                "when": [{"rs1800562": [0], "rs1799945": [1]}],
                "predisposition": PREDISPOSITION_NOT_OBSERVED,
            },
            {
                "genotype_class": "no_hfe_marker_allele",
                "label": "Neither HFE p.Cys282Tyr nor p.His63Asp",
                "when": [{"rs1800562": [0], "rs1799945": [0]}],
                "predisposition": PREDISPOSITION_NOT_OBSERVED,
            },
        ],
    },
    "alpha_1_antitrypsin_deficiency": {
        "assumptions": ["pi_s_and_pi_z_on_opposite_chromosomes", "no_other_serpina1_deficiency_allele"],
        "classes": [
            {"genotype_class": "pi_zz", "label": "PI*ZZ", "when": [{"rs28929474": [2], "rs17580": [0, None]}]},
            {"genotype_class": "pi_sz", "label": "PI*SZ", "when": [{"rs28929474": [1], "rs17580": [1]}]},
            {"genotype_class": "pi_mz", "label": "PI*MZ", "when": [{"rs28929474": [1], "rs17580": [0]}]},
            {"genotype_class": "pi_ss", "label": "PI*SS", "when": [{"rs28929474": [0, None], "rs17580": [2]}]},
            {"genotype_class": "pi_ms", "label": "PI*MS", "when": [{"rs28929474": [0], "rs17580": [1]}]},
            {
                "genotype_class": "pi_mm",
                "label": "PI*MM at the two screened alleles",
                "when": [{"rs28929474": [0], "rs17580": [0]}],
            },
        ],
    },
    "lipoprotein_a": {
        "classes": [
            {
                "genotype_class": "lpa_marker_allele_carrier",
                "label": "Carries a screened LPA allele associated with higher lipoprotein(a)",
                "when": [{"rs10455872": [1, 2]}, {"rs3798220": [1, 2]}],
                "predisposition": PREDISPOSITION_PRESENT,
            },
            {
                "genotype_class": "no_lpa_marker_allele",
                "label": "Neither screened LPA allele",
                "when": [{"rs10455872": [0], "rs3798220": [0]}],
                "predisposition": PREDISPOSITION_NOT_OBSERVED,
            },
        ],
    },
    "type_2_diabetes_tcf7l2": {
        "classes": [
            {
                "genotype_class": "tcf7l2_t_carrier",
                "label": "Carries TCF7L2 rs7903146 T",
                "when": [{"rs7903146": [1, 2]}],
                "predisposition": PREDISPOSITION_PRESENT,
            },
            {
                "genotype_class": "no_tcf7l2_t_allele",
                "label": "No TCF7L2 rs7903146 T allele",
                "when": [{"rs7903146": [0]}],
                "predisposition": PREDISPOSITION_NOT_OBSERVED,
            },
        ],
    },
}


def pairs_for_analyte(analyte: str) -> list[JsonObject]:
    return [pair for pair in MEASUREMENT_PAIRS if pair["analyte"] == analyte]


def clinical_measurements(domain_id: str) -> list[JsonObject]:
    """The measurements that show whether a domain's marker effect is being expressed."""

    return [
        {
            "measurement": pair["analyte"],
            "label": ANALYTES[pair["analyte"]]["label"],
            "loinc": ANALYTES[pair["analyte"]]["loinc"],
        }
        for pair in MEASUREMENT_PAIRS
        if pair["domain"] == domain_id and pair["shows_marker_effect"]
    ]


def accepted_units(analyte: str) -> list[str]:
    definition = ANALYTES[analyte]
    return [*definition["units"], *definition.get("same_quantity_units", {})]


def accepted_range(analyte: str, unit: str) -> list[float]:
    """The accepted value range of an analyte in one of its accepted units."""

    definition = ANALYTES[analyte]
    target, factor = definition.get("same_quantity_units", {}).get(unit, (unit, 1))
    low, high = definition["units"][target]
    return [low, high] if factor == 1 else [low / factor, high / factor]


def analyte_scope() -> list[JsonObject]:
    """The declared input scope: every analyte with its accepted units and value range in each."""

    return [
        {
            "analyte": analyte,
            "label": definition["label"],
            "units": [
                {"unit": unit, "accepted_range": accepted_range(analyte, unit)} for unit in accepted_units(analyte)
            ],
        }
        for analyte, definition in ANALYTES.items()
    ]


def analyte_summary() -> list[JsonObject]:
    """The declared scope of every analyte with the marker domain and cited thresholds it is placed against."""

    summary = []
    for scope in analyte_scope():
        pairs = pairs_for_analyte(scope["analyte"])
        row: JsonObject = {
            **scope,
            "loinc": ANALYTES[scope["analyte"]]["loinc"],
            "domain_ids": [pair["domain"] for pair in pairs],
        }
        thresholds = [threshold for pair in pairs for threshold in pair.get("thresholds", [])]
        if thresholds:
            row["thresholds"] = thresholds
        intervals = [
            {
                "genotype_class": genotype_class,
                **genotype_interval(pair, genotype_class, unit),
            }
            for pair in pairs
            for genotype_class, by_unit in pair.get("genotype_intervals", {}).items()
            for unit in by_unit
        ]
        if intervals:
            row["genotype_intervals"] = intervals
        summary.append(row)
    return summary


def genotype_interval(pair: JsonObject, genotype_class: str, unit: str) -> JsonObject:
    """The cited 5th to 95th percentile interval of a measurement for one genotype class."""

    low, high = pair["genotype_intervals"][genotype_class][unit]
    return {
        "low": low,
        "high": high,
        "unit": unit,
        "percentiles": "5th_to_95th",
        "source_id": pair["interval_source_id"],
    }


def alternative_analytes(analyte: str) -> list[str]:
    """Other analytes that report the same substance in a unit that is not converted."""

    measurand = ANALYTES[analyte].get("measurand")
    return [
        other
        for other, definition in ANALYTES.items()
        if measurand and other != analyte and definition.get("measurand") == measurand
    ]


def cited_sources(source_ids: list[str]) -> list[JsonObject]:
    """The source records for these ids, each once, in first-use order."""

    return [{"source_id": source_id, **SOURCES[source_id]} for source_id in dict.fromkeys(source_ids)]
