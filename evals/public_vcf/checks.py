"""Independent genotype and evidence oracles for the public VCF benchmark."""

from __future__ import annotations

import math
import re

from sources import query


def allele(row):
    return row["chrom"].removeprefix("chr"), int(row["pos"]), row["ref"], row["alt"]


def sample_truth(path):
    truth = {}
    for chrom, pos, ref, alt, gt, bases in query(
        path, "%CHROM\t%POS\t%REF\t%ALT[\t%GT\t%TGT]"
    ):
        locus = chrom.removeprefix("chr"), int(pos)
        if locus in truth:
            raise ValueError("The single-anchor benchmark requires unique positions")
        truth[locus] = (ref, alt.split(","), gt, re.split("[|/]", bases))
    return truth


def clinvar_truth(path, truth):
    records = {}
    for chrom, pos, ref, alt, vid, label, review in query(
        path, "%CHROM\t%POS\t%REF\t%ALT\t%ID\t%INFO/CLNSIG\t%INFO/CLNREVSTAT"
    ):
        key = chrom.removeprefix("chr"), int(pos)
        if key in truth and truth[key][0] == ref and alt in truth[key][3]:
            records[vid] = (*key, ref, alt, label, review)
    return records


def check_change_support(run, source, result, current):
    """Decode quality independently at the unique VCF anchors of current matches."""
    quality = {}
    for chrom, pos, filt, dp, gq in query(source, "%CHROM\t%POS\t%FILTER[\t%DP\t%GQ]"):
        depth = None if dp == "." else int(dp)
        confidence = None if gq == "." else int(gq)
        weak = (
            filt not in {"PASS", "."}
            or (depth is not None and depth < 10)
            or (confidence is not None and confidence < 20)
        )
        status = "weak" if weak else "unknown" if None in (depth, confidence) else "supported"
        quality[chrom.removeprefix("chr"), int(pos)] = (status, filt, depth, confidence)
    for kind in ("reclassified", "newly_matched", "context_changed", "review_status_changed"):
        rows = result.get(kind, [])
        run.check("complete_change_list", len(rows) == result["change_counts"][kind])
        for row in rows:
            expected = current[row["clinvar_id"]][:4]
            observed = tuple(row.get(k) for k in ("support_status", "filter", "depth", "genotype_quality"))
            run.check("change_support", allele(row) == expected and observed == quality[expected[:2]])


def check_alleles(run, reader, truth, home, build):
    variants, expected, shifted = [], [], []
    probes = {}
    for (chrom, pos), (ref, alts, gt, bases) in truth.items():
        for alt in alts:
            variants.append(
                dict(
                    variant_index=len(variants),
                    chrom=chrom,
                    pos=pos,
                    effect_allele=alt,
                    effect_weight=1,
                )
            )
            expected.append(bases.count(alt))
            if len(alts) > 1:
                records = reader.query_variant(chrom, pos, ref, alt)
                run.check(
                    "individual_alt", len(records) == 1 and records[0]["genotype"] == gt
                )
            kind = (
                "multi"
                if len(alts) > 1
                else "deletion"
                if len(ref) > 1
                else "insertion"
                if len(alt) > 1
                else "snv"
            )
            probes.setdefault((chrom, kind), (pos, ref, alt, bases))
        if (
            len(ref) > 1
            and len(alts) == 1
            and len(alts[0]) == 1
            and gt == "1/1"
            and (chrom, pos + 1) not in truth
        ):
            shifted.append(
                dict(
                    variant_index=len(shifted),
                    chrom=chrom,
                    pos=pos + 1,
                    effect_allele=alts[0],
                    effect_weight=1,
                )
            )
    for result, dosage in zip(
        reader.dosage_for_variants(variants), expected, strict=True
    ):
        run.check("exact_dosage", result.get("effect_allele_dosage") == dosage)
    for result in reader.dosage_for_variants(shifted):
        run.check("deleted_base_unmatched", result["status"] == "missing")
    calls = reader.classify_site_calls([(row["chrom"], row["pos"]) for row in shifted])
    for call in calls:
        run.check("deleted_base_unassessed", call["state"] != "called")
    decoy_path = home / "shifted.txt"
    decoy_path.write_text(
        f"#genome_build={build}\nchr_name\tchr_position\teffect_allele\teffect_weight\n"
        + "".join(
            f"{v['chrom']}\t{v['pos']}\t{v['effect_allele']}\t1\n" for v in shifted
        )
    )
    decoy_id = "PGS000000"
    run.tool(
        "prs.import_scoring_file",
        pgs_id=decoy_id,
        genome_build=build,
        scoring_file=str(decoy_path),
    )
    qc = run.tool("prs.check_score_overlap", pgs_id=decoy_id, genome_build=build)[
        "sample_qc"
    ]
    run.check(
        "decoy_score_blocked",
        qc["matched_variant_count"] == 0 and not qc["calculation_allowed"],
    )
    for (chrom, kind), (pos, ref, alt, bases) in probes.items():
        if kind == "multi":
            result = run.tool("variant.resolve", chrom=chrom, pos=pos, ref=ref, alt=alt)
            run.check("resolved_multi", result["sample_context"]["count"] == 1)
        obs = reader.resolve_locus_genotype(chrom, pos, ref, alt)["sample_observation"]
        run.check("copy_count", obs["alt_allele_count"] == bases.count(alt))
        bad = next(base for base in "ACTG" if base != ref[0] and base != alt)
        if kind == "snv" and chrom in {"1", "10", "19", "22"}:
            rejected = run.tool(
                "variant.resolve", chrom=chrom, pos=pos, ref=bad, alt=alt
            )
            run.check(
                "wrong_ref_envelope",
                rejected["evidence_envelope"]["finding_state"] == "not_assessed",
            )
        support = reader.resolve_locus_genotype(chrom, pos, bad, alt)
        run.check(
            "wrong_ref_unknown",
            support["support_status"] == "unknown"
            and support["sample_observation"]["alt_allele_count"] is None,
        )


def check_marker_panel(run, reader, build, truth):
    from genomi.capabilities.ancestry.overlap import collect_sample_genotypes

    # A controlled marker panel tests overlap, never ancestry inference.
    markers, expected = [], {}
    for (chrom, pos), (ref, alts, _, bases) in truth.items():
        if len(alts) != 1 or len(ref) != 1 or len(alts[0]) != 1:
            continue
        for label, a, b in (("actual", ref, alts[0]), ("reversed", alts[0], ref)):
            key = f"{label}-{chrom}-{pos}"
            markers.append(dict(marker_id=key, chrom=chrom, pos=pos, ref=a, alt=b))
            if label == "actual":
                expected[key] = bases.count(b)
    result = collect_sample_genotypes(
        reader, genome_build=build, panel={"markers": markers}
    )
    missing = set(result["missing_marker_ids"])
    for marker in markers:
        key = marker["marker_id"]
        if key in expected:
            run.check("panel_dosage", result["dosages"].get(key) == expected[key])
        else:
            run.check("panel_ref_guard", key in missing)
    run.check(
        "panel_totals", result["sample_qc"]["usable_marker_count"] == len(expected)
    )


def check_score(run, build, path, score, truth):
    terms, known_weights, unknown_weights, expected = [], [], [], []
    for row in score:
        locus = row["hm_chr"], int(row["hm_pos"])
        record = truth.get(locus)
        pair = {row["effect_allele"], row["other_allele"]}
        weight = float(row["effect_weight"])
        copies = None
        if record and {record[0], *record[1]} == pair:
            copies = record[3].count(row["effect_allele"])
            terms.append(copies * weight)
            known_weights.append(weight)
        else:
            unknown_weights.append(weight)
        expected.append((locus, row["effect_allele"], row["other_allele"], copies, weight))
    params = dict(genome_build=build, pgs_id="PGS000001")
    run.tool("prs.import_scoring_file", scoring_file=str(path), **params)
    audit = run.tool("prs.check_score_overlap", limit=25, **params)
    page = audit["score_terms"]
    rows = list(page["rows"])
    while "next_offset" in page:
        if not page["rows"] or page["next_offset"] != len(rows) or len(rows) >= len(score):
            raise ValueError("Invalid continuation for score terms")
        page = run.tool("prs.check_score_overlap", limit=25, offset=len(rows), **params)["score_terms"]
        rows.extend(page["rows"])
    for term, (locus, effect, other, copies, weight) in zip(rows, expected, strict=True):
        if copies is None:
            valid = term["status"] in {"missing", "excluded"} and bool(term.get("reason"))
        else:
            valid = term["status"] == "matched" and term["contribution"] == copies * weight
        run.check(
            "score_term",
            (term["chrom"], term["pos"]) == locus
            and (term["effect_allele"], term["other_allele"]) == (effect, other)
            and term["effect_weight"] == weight
            and term.get("effect_allele_dosage") == copies
            and valid,
        )
    result = run.tool("prs.calculate_score", **params)
    for record in (audit, result):
        qc = record["sample_qc"]
        run.check(
            "score_overlap",
            qc["matched_variant_count"] == len(terms)
            and qc["accounted_variant_count"] == len(score),
        )
        coverage = qc["absolute_weight_coverage"]
        run.check(
            "score_weight_coverage",
            math.isclose(
                coverage["fraction"],
                math.fsum(map(abs, known_weights)) / math.fsum(map(abs, known_weights + unknown_weights)),
            ),
        )
    bounds = result["score_result"]["unresolved_contribution_bounds"]
    run.check(
        "unresolved_weight_bounds",
        math.isclose(bounds["minimum"], math.fsum(min(0, 2 * w) for w in unknown_weights))
        and math.isclose(bounds["maximum"], math.fsum(max(0, 2 * w) for w in unknown_weights)),
    )
    weighted = result.get("score_result", {}).get("raw_weighted_score")
    run.check(
        "raw_partial_score",
        weighted is not None
        and math.isclose(weighted, math.fsum(terms), abs_tol=1e-10),
    )
    run.check(
        "percentile_withheld",
        result["score_result"]["reference_distribution"]["status"]
        == "not_comparable_genotype_source_omits_reference_calls",
    )
    return len(terms)


def check_followups(run, current):
    # Different chromosome spellings at write and read, with a real ClinVar allele.
    selected = {}
    for chrom, pos, ref, alt, *_ in current.values():
        selected.setdefault(chrom, dict(chrom=chrom, pos=pos, ref=ref, alt=alt))
    for key in list(selected.values())[:6]:
        prefix = "chr" + key["chrom"]
        run.tool(
            "active_genome_index.classify_genotype_support", **{**key, "chrom": prefix}
        )
        pos = key["pos"]
        region = run.tool(
            "active_genome_index.classify_region_callability",
            region=f"{prefix}:{pos}-{pos}",
        )
        run.check(
            "negative_guard", region["can_support_negative_or_reference_claim"] is False
        )
        result = run.tool("variant.gather_allele_context", **key)
        private = result["private_sample_context"]
        run.check("support_linked", private["genotype_support"]["count"] == 1)
        run.check("region_linked", private["region_callability"]["count"] == 1)
        run.check(
            "allele_followup",
            result["sample_observation"]["total_records"] == 1
            and result["curated_evidence"]["clinvar"]["count"] >= 1,
        )
