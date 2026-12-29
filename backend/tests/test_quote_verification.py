import pytest

from app.quote_verification import verify_excerpt_against_source


def test_exact_quote_match_returns_source_offsets_and_fingerprints():
    source = "Introduction. The intervention improved retention. Conclusion."
    excerpt = "The intervention improved retention."
    result = verify_excerpt_against_source(excerpt, source)

    assert result["status"] == "exact_match"
    assert result["method"] == "literal_substring"
    assert result["occurrence_count"] == 1
    assert result["exact_offsets"] == [source.index(excerpt)]
    assert len(result["source_sha256"]) == 64
    assert len(result["excerpt_sha256"]) == 64


def test_whitespace_and_canonical_unicode_normalization_are_explicitly_limited():
    source = "Café\n\n improves   retention."
    excerpt = "Cafe\u0301 improves retention."
    result = verify_excerpt_against_source(excerpt, source)

    assert result["status"] == "normalized_match"
    assert result["method"] == "unicode_nfc_and_whitespace"
    assert result["exact_offsets"] == []


def test_changed_word_is_not_accepted_as_a_match():
    result = verify_excerpt_against_source(
        "The intervention significantly improved retention.",
        "The intervention improved retention.",
    )

    assert result["status"] == "not_found"
    assert result["occurrence_count"] == 0


def test_repeated_exact_quote_is_reported_as_ambiguous_location():
    result = verify_excerpt_against_source("same sentence", "same sentence. same sentence.")

    assert result["status"] == "exact_match_multiple"
    assert result["occurrence_count"] == 2
    assert result["exact_offsets"] == [0, 16]


@pytest.mark.parametrize(
    ("excerpt", "source", "reason"),
    [
        (None, "source text", "excerpt_missing"),
        ("   ", "source text", "excerpt_missing"),
        ("quote", None, "source_text_unavailable"),
        ("quote", "  ", "source_text_unavailable"),
    ],
)
def test_missing_inputs_are_never_marked_verified(excerpt, source, reason):
    result = verify_excerpt_against_source(excerpt, source)

    assert result["status"] == "not_verifiable"
    assert result["reason"] == reason
