"""
FLAMEHAVEN FileSearch
=====================

Self-hosted document search with optional answers by a language model
"""

__version__ = "1.10.0"
__author__ = "FLAMEHAVEN"
__license__ = "MIT"

from .config import Config
from .core import FlamehavenFileSearch

__all__ = ["FlamehavenFileSearch", "Config"]
