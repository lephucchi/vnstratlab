"""Paper execution using the same session steps and execution rules as the simulator."""

from __future__ import annotations

from typing import TYPE_CHECKING

from vnstratlab.execution.sim import SimExecutor

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

    import pandas as pd

    from vnstratlab.calendar import TradingCalendar
    from vnstratlab.engine import SimParams, SimResult
    from vnstratlab.risk import RiskLayer


class PaperExecutor(SimExecutor):
    """Replay the paper journal's decision and action events against its saved prices."""

    def __init__(
        self,
        prices: pd.DataFrame,
        actions: Mapping[date, pd.DataFrame],
        calendar: TradingCalendar,
        params: SimParams,
        *,
        risk: RiskLayer,
        cooldown_sessions: int,
        targets: Mapping[date, pd.Series],
    ) -> None:
        super().__init__(
            prices, None, calendar, params, risk=risk, cooldown_sessions=cooldown_sessions
        )
        self._risk_layer = risk
        self._cooldown = cooldown_sessions
        self._actions = actions
        self._targets = targets

    def _step(self, day: date) -> None:
        actions = self._actions.get(day)
        if actions is not None:
            self._sim.add_actions(actions)
        self._sim.step(day, self._targets.get(day))

    def run(self, targets: Mapping[date, pd.Series]) -> SimResult:
        """Reconstruct a fresh run, including any actions learned after their ex-date."""
        prices, _, calendar, params = self._args
        replay = PaperExecutor(
            prices, self._actions, calendar, params,
            risk=self._risk_layer, cooldown_sessions=self._cooldown, targets=targets,
        )  # fmt: skip
        if replay._sim.sessions:
            replay.fills(replay._sim.sessions[-1].isoformat())
        return replay.result()
