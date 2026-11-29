"""Tool effect model and speculation safety (PRD Section 7).

See ``README.md`` in this directory for the public API and invariants.
"""

from lookahead.effects.classify import Classification, Classifier, ServerRef
from lookahead.effects.config import Budgets, EffectsConfig, Mode, load_config
from lookahead.effects.lattice import RULES, Requirement, join, leq, speculable
from lookahead.effects.policy import BudgetMeter, Decision, Policy
from lookahead.effects.shell import ShellVerdict, classify_argv, classify_shell
from lookahead.effects.taint import Origin, TaintTracker, is_secret_path

__all__ = [
    "RULES",
    "BudgetMeter",
    "Budgets",
    "Classification",
    "Classifier",
    "Decision",
    "EffectsConfig",
    "Mode",
    "Origin",
    "Policy",
    "Requirement",
    "ServerRef",
    "ShellVerdict",
    "TaintTracker",
    "classify_argv",
    "classify_shell",
    "is_secret_path",
    "join",
    "leq",
    "load_config",
    "speculable",
]
