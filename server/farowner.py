"""The far tiles' slot ownership table: native, its rules at the end of farowner.rs. earthd binds it without this import
(an old module is then refused with the startup diagnostic); tests and tools import it by this name."""
import sys

import fast

sys.modules[__name__] = fast.far_owner_api()
