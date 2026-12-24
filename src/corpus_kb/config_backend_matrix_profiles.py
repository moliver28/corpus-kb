"""Profile leaf rows for the config-backend matrix (#449 plugin ladder additions).

Extracted from config_backend_matrix so each file stays inside the 250-line
soft limit. Data only: the matrix imports _PROFILE_KEYS from here and appends
the row to its own registry, so the matrix file can also be loaded by path
outside a package (the PyYAML-only validate job does exactly that, and a
circular import would silently append to a different module instance).

"""

_PROFILE_LEAVES_COMMON = (
    "agreement_routing_threshold alpha_reliable alpha_tentative alt_test_margin "
    "alt_test_passing_fraction content_stability_floor max_stratum_disparity "
    "min_audit_sample min_stratum_size partition_rule per_code_f1_floor "
    "prompt_stability_alpha required_gates"
)
_PROFILE_LEAVES: dict[str, str] = {
    "exploratory": "alpha_reliable alpha_tentative min_audit_sample min_stratum_size "
    "partition_rule required_gates",
    "high-assurance": _PROFILE_LEAVES_COMMON,
    "team-codebook": _PROFILE_LEAVES_COMMON,
}
_PROFILE_KEYS = " ".join(
    f"research.release.profiles.{name}.{leaf}"
    for name, leaves in _PROFILE_LEAVES.items()
    for leaf in leaves.split()
)
