"""Profile leaf rows for the config-backend matrix (#449 plugin ladder additions).

Extracted from config_backend_matrix so each file stays inside the 250-line
soft limit; this module appends its rows to the matrix registry through the
_RAW seam at import time.
"""

from corpus_kb.config_backend_matrix import _RAW

_PROFILE_LEAVES: dict[str, str] = {
    "exploratory": "alpha_reliable alpha_tentative min_audit_sample min_stratum_size "
    "partition_rule required_gates",
    "high-assurance": "agreement_routing_threshold alpha_reliable alpha_tentative "
    "alt_test_margin alt_test_passing_fraction content_stability_floor "
    "max_stratum_disparity min_audit_sample min_stratum_size partition_rule "
    "per_code_f1_floor prompt_stability_alpha required_gates",
    "team-codebook": "agreement_routing_threshold alpha_reliable alpha_tentative "
    "alt_test_margin alt_test_passing_fraction content_stability_floor "
    "max_stratum_disparity min_audit_sample min_stratum_size partition_rule "
    "per_code_f1_floor prompt_stability_alpha required_gates",
}
_RAW.append(
    " ".join(
        f"research.release.profiles.{name}.{leaf}"
        for name, leaves in _PROFILE_LEAVES.items()
        for leaf in leaves.split()
    )
    + "|honored|research/release/profiles.py||alpha_reliable|"
)
