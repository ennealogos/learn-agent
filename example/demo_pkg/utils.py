"""Utility functions for the demo package."""


def add(a: int, b: int) -> int:
    """Return the sum of two integers.

    Args:
        a: The first addend.
        b: The second addend.

    Returns:
        The sum of a and b.

    Raises:
        TypeError: If either argument is not an integer.
    """
    if not isinstance(a, int) or not isinstance(b, int):
        raise TypeError("Both arguments must be integers")
    return a + b


def is_even(n: int) -> bool:
    """Return True if n is even, False otherwise.

    Args:
        n: The integer to test.

    Returns:
        True when n is even, False when n is odd.

    Raises:
        TypeError: If n is not an integer.
    """
    if not isinstance(n, int):
        raise TypeError("Argument must be an integer")
    return n % 2 == 0


def reverse_string(s: str) -> str:
    """Return the input string reversed.

    Args:
        s: The string to reverse.

    Returns:
        The reversed string.

    Raises:
        TypeError: If the input is not a string.
    """
    if not isinstance(s, str):
        raise TypeError("Argument must be a string")
    return s[::-1]


def count_words(text: str) -> int:
    """Count the number of words in a string.

    Words are defined as non-empty sequences of characters
    separated by whitespace.

    Args:
        text: The input string.

    Returns:
        The number of words in the string.

    Raises:
        TypeError: If the input is not a string.
    """
    if not isinstance(text, str):
        raise TypeError("Argument must be a string")
    return len(text.split())
