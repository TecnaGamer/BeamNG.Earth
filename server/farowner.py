"""Source-only compatibility import for the world's native far tile owner table."""
import sys

import fast

sys.modules[__name__] = fast.far_owner_api()
