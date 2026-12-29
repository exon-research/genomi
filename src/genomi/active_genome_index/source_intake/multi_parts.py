"""Build or reuse complete member partitions without publishing intermediate genomes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import os
import shutil

from .._agi_build import create_active_genome_index
from .._agi_readiness import active_genome_index_readiness
from ..alignment import materialize_bam_variant_vcf
from ..import_space import check_workspace, require_capacity
from ..identity import source_content_sha256
from ..reader import ActiveGenomeIndexNeed, ActiveGenomeIndexReader, open_reader
from .arrays import _CONSUMER_ARRAY_SPECS, _build_consumer_array_active_genome_index
from .bundle_files import BundleFiles
from .genome_bundle import _build_genome_bundle_active_genome_index, _read_manifest
from .multi_plan import Member
from ..text_io import open_genomic_binary
from .sample_identity import SampleEvidence, fingerprint_from_agi, validate_samples
from .vcf_stream import VcfStream
from ..vcf import read_stream_header


@dataclass(repr=False)
class Partition:
    member: Member
    reader: ActiveGenomeIndexReader
    alignment: Path | None = None
    reference: Path | None = None


def _approved_member(item, build):
    """Reuse only a fully pinned and currently granted revision of these exact bytes."""
    from ...runtime import context
    selected = context.describe_context()
    if not (selected.get("active_genome_index_access") or {}).get("approved"):
        return None
    key = selected.get("active_agi_id")
    run = context.find_agi(key) if key else None
    if (not run or run.get("source_content_sha256") != item.digest or run.get("genome_build") != build
            or run.get("agi_snapshot_id") != selected.get("active_agi_snapshot_id")
            or run.get("agi_source_format") not in {"vcf", "gvcf"}
            or run.get("agi_source_member") != item.detection.member_name):
        return None
    pin = context.require_registered_agi_revision(run)
    reader = open_reader(pin["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE, genome_build=build,
                         expected_snapshot_id=pin["agi_snapshot_id"], expected_artifact_sha256=pin["agi_artifact_sha256"])
    return reader if reader.complete and reader.readiness.get("agi_record_limit") is None else None


def _build_partition(item, items, folder, build, reference, workers, force, evidence=()):
    if item.role == "small_calls" and not item.mixed and not force:
        approved = _approved_member(item, build)
        if approved:
            return Partition(item, approved)
    folder.mkdir(exist_ok=True, parents=True, mode=0o700)
    target = folder / "partition.sqlite"
    fmt = item.detection.source_format
    bam = fasta = None
    ready = folder / "verified.json"
    if not force and item.role not in {"alignment", "reads_1"} and ready.is_file() and target.is_file():
        from ...runtime.external import read_manifest

        attestation = read_manifest(ready)
        if (isinstance(attestation, dict) and attestation.get("digest") == source_content_sha256(target)
                and active_genome_index_readiness(target)["complete"]):
            reader = open_reader(target, need=ActiveGenomeIndexNeed.REFERENCE, genome_build=build)
            return Partition(item, reader)
    if item.role == "array":
        _build_consumer_array_active_genome_index(
            item.path, target, source_format=fmt, spec=_CONSUMER_ARRAY_SPECS[fmt], detection=item.detection,
            genome_build=build, max_records=None, force=True,
        )
    elif item.role == "genome":
        bundle = BundleFiles(item.path, item.detection.member_name)
        _build_genome_bundle_active_genome_index(
            item.path, bundle, target, detection=item.detection, genome_build=build,
            manifest=_read_manifest(bundle), max_records=None, force=True,
        )
    else:
        if item.role in {"alignment", "reads_1"}:
            from .multi_alignment import prepare_alignment, AlignmentDependencyError
            mate = next((m.path for m in items if m.role == "reads_2" and m.pair == item.pair), None)
            expected = {}
            bam, fasta, item.sample = prepare_alignment(
                item.path, mate=mate if item.role == "reads_1" else None,
                work=folder, genome_build=build, reference_fasta=reference, evidence=evidence, expected_reads=expected,
            )
            from ..alignment_reference import alignment_header, is_cram
            for contig in alignment_header(bam, cram=is_cram(bam)).get("SQ", ()):
                name = contig["SN"].removeprefix("chr")
                signature = (contig["LN"], contig.get("M5", "").lower())
                for other in items:
                    length, md5 = other.contigs.get(name, signature)
                    if length != signature[0] or (md5 and signature[1] and md5 != signature[1]):
                        raise ValueError("contig_dictionary_mismatch")
                item.contigs[name] = signature
            if expected:
                from .read_identity import checked_signature
                item.read_signature = checked_signature(bam, fasta, expected)
            check_workspace()
            vcf = folder / "derived.vcf.gz"
            result = materialize_bam_variant_vcf(bam, fasta, vcf, force=force)
            if result["status"] == "requires_library_install":
                raise AlignmentDependencyError(result)
            if result["status"] not in {"completed", "cached"}:
                raise ValueError("alignment_calling_failed")
        else:
            vcf = item.path
        member = item.detection.member_name if vcf == item.path else None
        with open_genomic_binary(vcf, member_name=member) as handle:
            stream = VcfStream(handle, read_stream_header(handle), mixed=item.mixed)
            create_active_genome_index(
                vcf, target, include_reference=True, defer_reference=False, reuse_existing=False,
                source_format=fmt, provider=item.detection.provider, genome_build=build,
                source_content_sha256=item.digest, parallel_workers=workers, stream=stream,
            )
    reader = open_reader(target, need=ActiveGenomeIndexNeed.REFERENCE, genome_build=build)
    reader.for_personal_evidence()
    if not reader.complete:
        raise ValueError("member_index_incomplete")
    temp = ready.with_suffix(".tmp")
    temp.write_text(json.dumps({"digest": source_content_sha256(target)}))
    os.replace(temp, ready)
    return Partition(item, reader, bam, fasta)


def _compare_reads(m, items, folder, signatures, parts=()):
    from .read_identity import same_reads, validate_fastq_pair, verify_read_origin
    from .sequencing import _resolve_fastq_pair

    if m.detection.member_name:
        pair = _resolve_fastq_pair(m.path, detection=m.detection, work_dir=folder / m.digest, force=True)
    else:
        pair = m.path, next(r.path for r in items if r.role == "reads_2" and r.pair == m.pair)
    reads = validate_fastq_pair(*pair)
    m.read_signature = reads.signature()
    for i, signature in signatures.items():
        if same_reads(m.read_signature, signature):
            m.read_comparison = {"relationship": "same_reads", "member": int(i),
                                 "compared_read_count": reads.count}
            return
    if parts:
        m.read_comparison = verify_read_origin(pair, reads, parts, folder)


def needs_reference(items, base):
    if any(m.role == "alignment" for m in items):
        return True
    pairs = [m for m in items if m.role == "reads_1"]
    if pairs and base and base.read_signatures:
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            for m in pairs:
                _compare_reads(m, items, Path(temp), base.read_signatures)
    return any(not m.read_comparison for m in pairs)


def _can_anchor(fingerprint):
    from .sample_identity import _compare
    # Even perfect coverage must be able to meet the identity requirements.
    return len(fingerprint) >= 100 and _compare(fingerprint, fingerprint)[2]


def partitions(items: list[Member], folder, build, reference, workers, confirmed, force, *, base=None):
    from .read_identity import alignment_signature

    # Reject contradictory labels before e.g. aligning an entire lane.
    prior = base.evidence() if base else []
    labels = prior + [SampleEvidence(m.sample, m.role) for m in items if m.sample]
    if len(labels) > len(prior) and len(labels) > 1 and any(m.role == "small_calls" for m in labels):
        validate_samples(labels, confirmed=True, prior_count=len(prior))
    parts = []
    evidence = list(prior)
    aligned = any(m.role == "alignment" for m in items)
    signatures = dict(base.read_signatures) if base else {}
    for m in sorted(items, key=lambda item: item.role.startswith("reads_")):
        if m.role in {"structural", "copy_number"}:
            evidence.append(SampleEvidence(m.sample, m.role))
        elif m.role == "reads_2":
            continue
        elif m.role == "reads_1" and (aligned or signatures):
            if not m.read_signature:
                _compare_reads(m, items, folder, signatures, parts if aligned else ())
            if m.read_comparison:
                if reference:
                    from .targeted import partition
                    owner = base.reader if base else parts[0].reader
                    partition(m, items, folder / m.digest, owner, reference, verified_alignment=True)
                evidence.append(SampleEvidence(None, m.role))
                continue
        if m.role in {"structural", "copy_number"}:
            continue
        if m.role == "reads_1":
            # Sparse VCFs cannot anchor an independent identity check. They
            # still need the ordinary alignment and variant discovery path.
            primary = next((p.reader for p in parts if p.member.role == "small_calls"
                            and _can_anchor(p.member.fingerprint)), None)
            # A grouped primary can have millions of calls without a
            # member fingerprint. The independent controls are selected
            # from the reader, never assigned back to the primary member.
            if base and any(x.primary and x.role == "small_calls" and x.count >= 100 and
                            (not x.fingerprint or _can_anchor(x.fingerprint)) for x in base.members):
                primary = base.reader
            if primary is not None:
                # A comparison attempt alone cannot attest to aligned read content.
                m.read_signature = {}
                from .targeted import partition
                evidence.append(partition(m, items, folder / m.digest, primary, reference))
                continue
        part = _build_partition(m, items, folder / m.digest, build, reference, workers, force, evidence)
        check_workspace()
        if part.alignment:
            if "alignment" not in m.read_signature:
                m.read_signature = alignment_signature(part.alignment, part.reference)
            for prior_id, signature in signatures.items():
                if signature.get("alignment") == m.read_signature["alignment"]:
                    m.shared_depth_member = int(prior_id)
                    break
            signatures[str(m.ordinal)] = m.read_signature
        if m.role == "reads_1":
            from .targeted import partition
            partition(m, items, folder / m.digest, part.reader, reference, verified_alignment=True)
        m.fingerprint = fingerprint_from_agi(part.reader)
        evidence.append(SampleEvidence(m.sample, m.role, m.fingerprint))
        parts.append(part)
    if not parts and not base:
        raise ValueError("a_genotype_source_is_required")
    if base:
        base.validate(items)
    if len(evidence) == 1:
        checks = {"sample_count": 1}
        if evidence[0].role == "reads_1":
            checks["paired_reads_validated"] = True
    else:
        checks = validate_samples(evidence, confirmed=confirmed, prior_count=len(prior))
    priority = {"small_calls": 0, "genome": 1, "alignment": 2, "reads_1": 2, "array": 3}
    parts.sort(key=lambda p: (priority[p.member.role], p.reader.callset_scope() != "variant_sites_and_reference_blocks",
                              -p.reader.agi_path.stat().st_size))
    return parts, checks


def copy_partition(reader, destination):
    # A registered AGI is an immutable standalone database. Copy on write
    # where supported. Mutable staged partitions may have a WAL.
    if reader.verified_artifact_sha256:
        reader.ensure_ready()
        require_capacity(reader.agi_path.stat().st_size)
        shutil.copyfile(reader.agi_path, destination)
        os.chmod(destination, 0o600)
        if source_content_sha256(destination) != reader.verified_artifact_sha256:
            raise ValueError("parent_revision_changed")
    else:
        import sqlite3
        from contextlib import closing
        with reader.connect() as db, closing(sqlite3.connect(destination)) as target:
            pages = db.execute("pragma page_count").fetchone()[0]
            require_capacity(pages * db.execute("pragma page_size").fetchone()[0])
            db.backup(target)
