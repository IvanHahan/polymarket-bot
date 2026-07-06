from __future__ import annotations

from abc import ABC

from weather_forecast.jobs.job import Job


class Strategy(Job, ABC):
    """Base class for trading strategies.

    Establishes the domain boundary between strategies (opportunity
    discovery + signal computation) and the rest of the system.

    Concrete strategies implement :meth:`execute` and own the full
    pipeline from data fetching to signal emission.
    """

    pass
