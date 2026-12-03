"""Compatibility alias for the packaged Dow Jones controller."""

import pandas as pd
import requests

from cloud_signal.mvc.controllers.GetSymbolDowJones30 import Model

__all__ = ["Model", "pd", "requests"]
