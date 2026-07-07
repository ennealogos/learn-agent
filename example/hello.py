"""Simple greeting module."""


def greet(name: str) -> str:
    """Return a greeting message for the given name.

    Args:
        name: The name of the person to greet.

    Returns:
        A formatted greeting string.
    """
    return "Hello, " + name


if __name__ == "__main__":
    print(greet("Deepseek"))
