"""How pytest reads its arguments: which item is a test path or node ID, and which is an option or its value
(docs/TESTKIT.md § ``atc test ID --mutants FILE``)."""

from __future__ import annotations

from collections.abc import Sequence

# The options of pytest 8.3 (its cacheprovider included) and of pytest-xdist 3.6 that take no value. pytest's parser
# matches no abbreviation, so every other option, a plugin's, a conftest's or one of a later pytest, counts as one
# that takes a value.
NO_VALUE_LONG_OPTIONS = frozenset({
    "--cache-clear", "--collect-in-virtualenv", "--collectonly", "--collect-only", "--co",
    "--continue-on-collection-errors", "--disable-warnings", "--disable-pytest-warnings",
    "--doctest-continue-on-failure", "--doctest-ignore-import-errors", "--doctest-modules", "--exitfirst",
    "--failed-first", "--ff", "--fixtures", "--funcargs", "--fixtures-per-test", "--fulltrace", "--full-trace",
    "--help", "--keepduplicates", "--keep-duplicates", "--last-failed", "--lf", "--looponfail", "--markers",
    "--new-first", "--nf", "--no-fold-skipped", "--no-header", "--no-showlocals", "--no-summary", "--noconftest",
    "--pdb", "--pyargs", "--quiet", "--runxfail", "--setuponly", "--setup-only", "--setupplan", "--setup-plan",
    "--setupshow", "--setup-show", "--showlocals", "--stepwise", "--sw", "--stepwise-skip", "--sw-skip", "--strict",
    "--strict-config", "--strict-markers", "--trace", "--traceconfig", "--trace-config", "--verbose", "--version",
    "--xfail-tb"})
NO_VALUE_SHORT_OPTIONS = frozenset("Vdfhlqsvx")


def takes_value(option: str) -> bool:
    """Whether the item right after ``option``, an argument starting with ``-``, is its value: a long option without
    ``=`` that is not among ``NO_VALUE_LONG_OPTIONS``, or a group of short options whose first letter outside
    ``NO_VALUE_SHORT_OPTIONS`` ends it (``-xk``, not ``-xkfoo``)."""
    if option.startswith("--"):
        return "=" not in option and option not in NO_VALUE_LONG_OPTIONS
    for at, letter in enumerate(option[1:], 1):
        if letter not in NO_VALUE_SHORT_OPTIONS:
            return at == len(option) - 1
    return False


def is_test(arguments: Sequence[str], index: int) -> bool:
    """Whether ``arguments[index]`` is a test path or node ID: any item after a bare ``--``, else no option and not the
    value of the option before it (``takes_value``)."""
    if "--" in arguments[:index]:
        return True
    return not arguments[index].startswith("-") and not (
        index > 0 and arguments[index - 1].startswith("-") and takes_value(arguments[index - 1]))
