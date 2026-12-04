from abc import ABC, abstractmethod

from app.services.invest.types import GroupValuation, InvariantViolationError


class AllocationPolicy(ABC):
    """Abstract target weight policy for L2 portfolio groups."""

    @abstractmethod
    def get_target_weights(self, groups: tuple[GroupValuation, ...]) -> dict[int, int]:
        """Return mapping of group_id -> target_weight_bp summing to 10000."""


class StaticWeightPolicy(AllocationPolicy):
    """Static target weight policy validating SUM(target_weight_bp) == 10000."""

    def get_target_weights(self, groups: tuple[GroupValuation, ...]) -> dict[int, int]:
        total_bp = sum(g.target_weight_bp for g in groups)
        if total_bp != 10000:
            raise InvariantViolationError(
                f"Target weights must sum to 10000 bp, got {total_bp}"
            )
        return {g.group_id: g.target_weight_bp for g in groups}
