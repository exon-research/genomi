"""Admit new members against evidence retained by an approved immutable index."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import zlib

from ..reader import ActiveGenomeIndexNeed, ActiveGenomeIndexReader, open_reader
from .sample_identity import SampleEvidence, fingerprint_from_agi


@dataclass(repr=False)
class PriorMember:
    ordinal: int
    role: str
    fmt: str
    digest: str
    count: int
    primary: bool
    sample: str | None = None
    pair: str = ""
    contigs: dict = field(default_factory=dict)
    fingerprint: dict = field(default_factory=dict)
    retained_events: bool = False


@dataclass(repr=False)
class Base:
    reader: ActiveGenomeIndexReader
    snapshot: str
    build: str
    members: list[PriorMember]
    reference_digest: str | None
    grouped: bool
    read_signatures: dict

    @property
    def digests(self):
        return [m.digest for m in self.members]

    def evidence(self):
        return [SampleEvidence(m.sample, m.role, m.fingerprint) for m in self.members if m.role != "reads_2"]

    def validate(self, items):
        signatures = {}
        for m in [*self.members, *items]:
            for name, (length, md5) in m.contigs.items():
                previous, digest = signatures.get(name, (length, ""))
                if length != previous or (digest and md5 and digest != md5):
                    raise ValueError("contig_dictionary_mismatch")
                signatures[name] = length, digest or md5


def store_identity(db, m):
    packed = None
    if m.fingerprint:
        rows = [[c, p, g] for (c, p), g in sorted(m.fingerprint.items())]
        packed = zlib.compress(json.dumps(rows, separators=(",", ":")).encode())
    db.execute("insert or replace into agi_member_identity values (?,?,?,?,?)",
               (m.ordinal, m.sample, m.pair, json.dumps(m.contigs, sort_keys=True), packed))


def _unpack_fingerprint(data):
    if data is None:
        return {}
    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(data, 256 * 1024 * 1024)
        if not decoder.eof or decoder.unused_data:
            raise ValueError
        rows = json.loads(decoded)
        if not isinstance(rows, list):
            raise ValueError
        fingerprint = {}
        for row in rows:
            if not isinstance(row, list):
                raise ValueError
            chrom, pos, genotype = row
            if (not isinstance(chrom, str) or not re.fullmatch("([1-9]|1[0-9]|2[012])", chrom)
                    or type(pos) is not int or pos < 1 or not isinstance(genotype, str)
                    or not re.fullmatch("[ACGT]{1,2}", genotype) or genotype != "".join(sorted(genotype))
                    or (chrom, pos) in fingerprint):
                raise ValueError
            fingerprint[chrom, pos] = genotype
        return fingerprint
    except (ValueError, TypeError, zlib.error, RecursionError):
        raise ValueError("invalid_member_fingerprint") from None


def _group(reader):
    with reader.connect() as db:
        members = [PriorMember(*row) for row in db.execute(
            "select member,role,format,digest,evidence_count,is_primary from agi_members order by member"
        )]
        if db.execute("select 1 from sqlite_master where type='table' and name='agi_member_identity'").fetchone():
            by_member = {m.ordinal: m for m in members}
            for key, label, pair, contigs, data in db.execute(
                "select member,sample_id,pair_key,contigs,fingerprint from agi_member_identity"
            ):
                m = by_member[key]
                m.sample, m.pair, m.contigs = label, pair, json.loads(contigs)
                m.fingerprint = _unpack_fingerprint(data)
    return members


def _single(run, stats):
    from ...runtime.context.agi_originals import original_digests

    fmt = run["agi_source_format"]
    role = {"bam": "alignment", "cram": "alignment", "fastq": "reads_1", "vcf": "small_calls",
            "gvcf": "small_calls", "genome": "genome"}.get(fmt, "array")
    digests = original_digests(run)
    mate = run.get("agi_mate_digest")
    if fmt == "fastq" and not (mate or run.get("agi_source_member") or run.get("agi_member_digests")):
        raise ValueError("unverified_read_pair")
    single = [d for d in digests if d != mate]
    if len(single) != 1:
        raise ValueError("unverified_original_digest")
    members = [PriorMember(0, role, fmt, single[0], stats["total_records"], True)]
    if mate:
        members.append(PriorMember(1, "reads_2", fmt, mate, 0, False))
    return members


def _primary_identity(reader, m, *, grouped):
    if m.fmt in {"vcf", "gvcf"} and not m.sample:
        header = reader.header()
        if len(header.samples) != 1:
            raise ValueError("single_sample_required")
        m.sample = header.samples[0]
        for line in header.meta:
            if line.startswith("##contig=<"):
                props = dict(re.findall(r"(\w+)=([^,>]+)", line[10:]))
                name = props.get("ID", "").removeprefix("chr")
                length = int(props.get("length", 0))
                if name and length:
                    m.contigs[name] = length, props.get("md5", props.get("M5", "")).lower()
    # The primary header retains its own sample and contigs. Merged records
    # include projected genotypes and cannot fill a missing member fingerprint.
    if not grouped and m.role not in {"structural", "copy_number"}:
        m.fingerprint = fingerprint_from_agi(reader)


def authorize_base(snapshot, *, nickname=None):
    from ...runtime.context.agi_access import active_accessible_agi_record
    from ...runtime.context.agi_registry import require_registered_agi_revision
    from ...runtime.context.storage import load_registry

    run = active_accessible_agi_record()
    if not run or not snapshot or snapshot != run.get("agi_snapshot_id"):
        raise ValueError("approved_active_snapshot_required")
    owners = [u for u in load_registry()["users"].values() if run["agi_id"] in u.get("agi_ids", ())]
    if len(owners) != 1 or (nickname and nickname.casefold() != owners[0]["nickname"].casefold()):
        raise ValueError("member_owner_mismatch")
    return {**require_registered_agi_revision(run), "owner_nickname": owners[0]["nickname"]}


def approved_base(snapshot):
    from ...runtime.context.agi_originals import original_digests

    pin = run = authorize_base(snapshot)
    reader = open_reader(
        pin["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE, genome_build=pin["genome_build"],
        expected_snapshot_id=snapshot, expected_artifact_sha256=pin["agi_artifact_sha256"],
    )
    if not reader.complete or reader.readiness.get("agi_record_limit") is not None:
        raise ValueError("complete_snapshot_required")
    reader.for_personal_evidence()
    summary = reader.summary()
    grouped = run["agi_source_format"] == "multi"
    members = _group(reader) if grouped else _single(run, summary["stats"])
    if (len([m for m in members if m.primary]) != 1
            or sorted(m.digest for m in members) != sorted(original_digests(run))):
        raise ValueError("base_membership_mismatch")
    primary = next(m for m in members if m.primary)
    if not grouped and primary.role == "small_calls":
        from .stored_events import retained_role
        primary.role, primary.retained_events = retained_role(reader)
    if not grouped and primary.role in {"alignment", "reads_1"}:
        primary.sample = summary["metadata"].get("agi_alignment_sample")
        primary.contigs = summary["metadata"].get("agi_alignment_contigs", {})
    _primary_identity(reader, primary, grouped=grouped)
    return Base(reader, snapshot, pin["genome_build"], members, summary["metadata"].get("reference_content_sha256"),
                grouped, summary["metadata"].get("agi_read_signatures", {}))
