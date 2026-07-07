import re


def slugify(text: str) -> str:
    """
    Convert text into a URL-friendly slug.

    - Converts to lowercase
    - Replaces spaces and non-alphanumeric characters with hyphens
    - Removes leading/trailing hyphens
    - Ensures no double hyphens
    """
    # Convert to lowercase
    slug = text.lower()
    # Replace non-alphanumeric characters (including spaces) with hyphens
    slug = re.sub(r'[^a-z0-9]+', '-', slug)
    # Remove leading/trailing hyphens
    slug = slug.strip('-')
    # Ensure no double hyphens (already handled by the regex, but kept for safety)
    slug = re.sub(r'--+', '-', slug)
    return slug
