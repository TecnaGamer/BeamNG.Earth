"""Source-only alias for the same native namespace used by the server and its workers."""
import sys

import fast

sys.modules[__name__] = fast.rockface_api()
