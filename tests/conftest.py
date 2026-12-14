import os

from hypothesis import HealthCheck, settings

# Geometry examples take ~0.1-0.5 s each. "dev" keeps the normal run fast; FABROUTER_HYPOTHESIS=deep runs a long
# search (used in the scheduled CI job and before releases).
common = dict(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
              print_blob=True)
settings.register_profile("dev", max_examples=25, **common)
settings.register_profile("deep", max_examples=400, **common)
settings.load_profile(os.environ.get("FABROUTER_HYPOTHESIS", "dev"))
