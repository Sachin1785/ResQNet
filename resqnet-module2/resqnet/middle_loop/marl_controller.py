"""Legacy name kept for existing imports (backend/ai_dispatch_worker.py, scripts/simulate_phase4.py).

Despite the name, nothing here is multi-agent reinforcement learning and nothing is learned: the
regional guidance is a fixed multiplicative rule, implemented in resqnet/middle_loop/guidance.py
and applied by solve_rounds(..., mcfp_guidance=True). New code should use guidance.py directly.
"""
import warnings

from resqnet.middle_loop.guidance import QUOTA_BONUS, STRATEGIC_PENALTY, apply_quota_guidance


class MARLController:
    def __init__(self):
        pass

    def cross_level_reward(self, hlp_reward, llp_q_values, lambda_rates):
        """
        Weighted combination of low-level critic values:
        R_HLP = sum(lambda_g_t * Q_LLP^g(s_t, a_t))
        Not used by any dispatch path; kept for tests/test_marl_convergence.py.
        """
        import torch

        return torch.sum(lambda_rates * llp_q_values)

    def apply_strategic_guidance(self, score_matrix, mcfp_flows, personnel_regions, incident_regions,
                                 penalty_weight=STRATEGIC_PENALTY):
        """Deprecated: thin wrapper over guidance.apply_quota_guidance (quotas unused so far).

        Behaviour changed with solve_rounds v2: the old version added `-penalty_weight` or
        `+0.2 * flow`; it now multiplies by (1 + QUOTA_BONUS) or 1 / (1 + penalty_weight) as
        specified in docs/research/ALLOCATION_EXPERIMENTS_SPEC.md section 3.
        """
        warnings.warn(
            "MARLController.apply_strategic_guidance is deprecated; use "
            "resqnet.middle_loop.guidance.apply_quota_guidance or solve_rounds(mcfp_guidance=True)",
            DeprecationWarning,
            stacklevel=2,
        )
        if mcfp_flows is None:
            return score_matrix
        return apply_quota_guidance(score_matrix, mcfp_flows, personnel_regions, incident_regions,
                                    quota_bonus=QUOTA_BONUS, penalty=penalty_weight)
