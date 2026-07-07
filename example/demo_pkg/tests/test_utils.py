"""Tests for demo_pkg.utils."""

import pytest

from demo_pkg.utils import add, count_words, is_even, reverse_string


# ── add ──────────────────────────────────────────────────────────────────


class TestAdd:
    """Tests for the add function."""

    def test_add_two_positive(self) -> None:
        """It should return the sum of two positive integers."""
        assert add(2, 3) == 5

    def test_add_positive_and_negative(self) -> None:
        """It should handle a positive and a negative integer."""
        assert add(5, -3) == 2

    def test_add_two_negative(self) -> None:
        """It should return the sum of two negative integers."""
        assert add(-4, -7) == -11

    def test_add_with_zero(self) -> None:
        """It should return the other number when adding zero."""
        assert add(0, 42) == 42
        assert add(42, 0) == 42

    def test_add_type_error_on_float(self) -> None:
        """It should raise TypeError for a float argument."""
        with pytest.raises(TypeError):
            add(3.14, 2)

    def test_add_type_error_on_string(self) -> None:
        """It should raise TypeError for a string argument."""
        with pytest.raises(TypeError):
            add("1", 2)

    def test_add_type_error_on_none(self) -> None:
        """It should raise TypeError for None."""
        with pytest.raises(TypeError):
            add(None, 1)  # type: ignore[arg-type]


# ── is_even ──────────────────────────────────────────────────────────────


class TestIsEven:
    """Tests for the is_even function."""

    def test_even_number(self) -> None:
        """It should return True for an even number."""
        assert is_even(4) is True

    def test_odd_number(self) -> None:
        """It should return False for an odd number."""
        assert is_even(7) is False

    def test_zero_is_even(self) -> None:
        """It should return True for zero."""
        assert is_even(0) is True

    def test_negative_even(self) -> None:
        """It should return True for a negative even number."""
        assert is_even(-6) is True

    def test_negative_odd(self) -> None:
        """It should return False for a negative odd number."""
        assert is_even(-3) is False

    def test_type_error_on_float(self) -> None:
        """It should raise TypeError for a float."""
        with pytest.raises(TypeError):
            is_even(2.5)

    def test_type_error_on_string(self) -> None:
        """It should raise TypeError for a string."""
        with pytest.raises(TypeError):
            is_even("hello")


# ── reverse_string ───────────────────────────────────────────────────────


class TestReverseString:
    """Tests for the reverse_string function."""

    def test_regular_string(self) -> None:
        """It should reverse a regular word."""
        assert reverse_string("hello") == "olleh"

    def test_palindrome(self) -> None:
        """It should return the same string for a palindrome."""
        assert reverse_string("racecar") == "racecar"

    def test_empty_string(self) -> None:
        """It should return an empty string."""
        assert reverse_string("") == ""

    def test_single_character(self) -> None:
        """It should return the same single character."""
        assert reverse_string("a") == "a"

    def test_string_with_spaces(self) -> None:
        """It should preserve spaces in reverse order."""
        assert reverse_string("a b c") == "c b a"

    def test_unicode(self) -> None:
        """It should handle Unicode characters correctly."""
        assert reverse_string("héllo") == "olléh"

    def test_type_error_on_integer(self) -> None:
        """It should raise TypeError for an integer."""
        with pytest.raises(TypeError):
            reverse_string(123)

    def test_type_error_on_none(self) -> None:
        """It should raise TypeError for None."""
        with pytest.raises(TypeError):
            reverse_string(None)  # type: ignore[arg-type]


# ── count_words ──────────────────────────────────────────────────────────


class TestCountWords:
    """Tests for the count_words function."""

    def test_simple_sentence(self) -> None:
        """It should count words in a simple sentence."""
        assert count_words("hello world") == 2

    def test_multiple_spaces(self) -> None:
        """It should handle multiple spaces between words."""
        assert count_words("hello    world") == 2

    def test_leading_and_trailing_spaces(self) -> None:
        """It should ignore leading and trailing whitespace."""
        assert count_words("  hello world  ") == 2

    def test_single_word(self) -> None:
        """It should return 1 for a single word."""
        assert count_words("hello") == 1

    def test_empty_string(self) -> None:
        """It should return 0 for an empty string."""
        assert count_words("") == 0

    def test_only_spaces(self) -> None:
        """It should return 0 for whitespace-only strings."""
        assert count_words("   ") == 0

    def test_punctuation_attached(self) -> None:
        """It should count words with attached punctuation."""
        assert count_words("hello, world!") == 2

    def test_type_error_on_integer(self) -> None:
        """It should raise TypeError for an integer."""
        with pytest.raises(TypeError):
            count_words(42)

    def test_type_error_on_none(self) -> None:
        """It should raise TypeError for None."""
        with pytest.raises(TypeError):
            count_words(None)  # type: ignore[arg-type]
