"""FoodAI agent package.

The package is intentionally dependency-free in offline mode so every agent can
be tested against fixture catalogs before Telegram and Groq are connected.
"""

from .models import AgentResult, Ingredient, PantryItem, Product, Recipe

__all__ = ["AgentResult", "Ingredient", "PantryItem", "Product", "Recipe"]
