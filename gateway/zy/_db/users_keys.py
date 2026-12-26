"""Compatibility exports and combined user/key operations for ZyStore."""
from __future__ import annotations

# Keep the original module attributes available to callers and the mixins.
import sqlite3 as sqlite3
from typing import Any as Any

from .. import db as db
from ..identity import identity as identity, matches as matches
from ..ua_security import UAVerdict as UAVerdict
from .standing import (
    WEEK as WEEK,
    PermanentBanError as PermanentBanError,
    PreBlacklistError as PreBlacklistError,
    StandingMixin,
)
from .users_api_keys import (
    DESTROYED_KEY_PREVIEW as DESTROYED_KEY_PREVIEW,
    CountsDict as CountsDict,
    UsersApiKeysMixin as _UsersApiKeysMixin,
    is_destroyed_key_value as is_destroyed_key_value,
)
from .users_identity import UsersIdentityMixin as _UsersIdentityMixin
from .users_role_gate import (
    RoleGateConflict as RoleGateConflict,
    UsersRoleGateMixin as _UsersRoleGateMixin,
)


class UsersKeysMixin(_UsersRoleGateMixin, _UsersIdentityMixin, _UsersApiKeysMixin, StandingMixin):
    """Combine role, member and key operations on the same store and connection lock."""
