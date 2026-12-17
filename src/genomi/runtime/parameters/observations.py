"""Quality of called genotypes and retained read evidence."""

from ..parameter_types import ChoiceParameter, IntegerParameter, NumberParameter

DEPTH = IntegerParameter("min_depth", 10, 1, 1_000_000)
GQ = IntegerParameter("min_genotype_quality", 20, 1, 999)
READ_DEPTH = IntegerParameter("min_read_depth", 10, 1, 255)
REFERENCE_PAIRS = IntegerParameter("min_reference_pairs", 5, 1, 128)
DIRECTION = IntegerParameter("min_reads_per_direction", 2, 1, 255)
TRACT_PAIRS = IntegerParameter("min_pairs_per_tract", 3, 1, 128)
TRACT_FRACTION = NumberParameter("min_fraction_per_tract", 0.25, 0, 0.5)
COMBINED_FRACTION = NumberParameter("min_combined_fraction", 0.75, 0, 1)
BLOCK_DEPTH = IntegerParameter("min_block_depth", 10, 1, 255)

COMPARE = ChoiceParameter("compare_thresholds", True)

GROUPS = {
    "threshold_comparison": (COMPARE,),
    "genotype_quality": (DEPTH, GQ),
    "retained_reads": (READ_DEPTH, REFERENCE_PAIRS, DIRECTION),
    "repeat_support": (TRACT_PAIRS, TRACT_FRACTION, COMBINED_FRACTION),
    "block_sensitivity": (BLOCK_DEPTH,),
}
