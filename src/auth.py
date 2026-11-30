"""Server-owned identities and guest names."""

from dataclasses import dataclass, field
import secrets

from i18n import LocalizedError


class AuthError(LocalizedError):
    pass


@dataclass(frozen=True)
class Identity:
    name: str
    player_id: str | None = None
    session_id: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    @property
    def guest(self):
        return self.player_id is None

    @classmethod
    def as_guest(cls, name=""):
        name = name.strip() or f"Гость-{secrets.randbelow(9000) + 1000}"
        if len(name) > 24 or not name.isprintable():
            raise AuthError("error_guest_name")
        return cls(name)

    @classmethod
    def from_google(cls, user):
        # Called only with UserInfo fetched by Flet from Google's server.
        if not user or not isinstance(user.get("sub"), str) or not user["sub"]:
            raise AuthError("google_failed")
        name = str(user.get("given_name") or user.get("name") or "Google").strip()
        return cls(name[:24] if name and name.isprintable() else "Google", "google:" + user["sub"])
