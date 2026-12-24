"""Independently sourced public instructional material (English, review version 1).

The SHA-256 values identify the official HTML in the CPython 3.12.10 Windows
documentation. URLs and file digests are provenance, never network requests.
The definitions are paraphrases. Neither model can add a reference or recipe.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Reference:
    url: str
    file_sha256: str


@dataclass(frozen=True)
class Instruction:
    concept: str
    definition_id: str
    definition: str
    definition_source: Reference
    relation_id: str
    relation_source: Reference
    example_name: str
    minimum_inputs: int
    maximum_inputs: int
    minimum_value: int
    maximum_value: int
    # Row zero is the proposed input vector. Later rows can depend only on
    # earlier ones. The result is an exact integer ratio of indicated values.
    work: tuple
    numerator_row: int
    denominator_row: int | None


_FUNCTIONS = Reference(
    "https://docs.python.org/release/3.12.10/tutorial/controlflow.html#defining-functions",
    "e262d80962c681cd281d2b45dfdeea11dcd0f2087271ce56db1fe7fefe20d0c3",
)
_CACHE = Reference(
    "https://docs.python.org/release/3.12.10/library/functools.html#functools.cache",
    "d72e84602513d02068acbbd0d69d2af9ae2c8a225714cf52e66f413a9037dea1",
)
_MEAN = Reference(
    "https://docs.python.org/release/3.12.10/library/statistics.html#statistics.mean",
    "498badab1dec43a85f923d725b40dd7c83215576d8267518358108e04cda8397",
)

INSTRUCTIONS = (
    Instruction(
        "recursion", "d1",
        "In programming, direct recursion occurs when a function calls itself.",
        _FUNCTIONS, "r1", _CACHE, "factorial", 1, 1, 2, 7,
        (("recursive_predecessors", 0), ("return_products", 1)), 2, None,
    ),
    Instruction(
        "arithmetic mean", "d2",
        "The arithmetic mean gives each observation equal weight. "
        "Add the values and divide their total by the number of observations.",
        _MEAN, "r2", _MEAN, "observations", 2, 6, 1, 20,
        (("total", 0), ("count", 0)), 1, 2,
    ),
)
