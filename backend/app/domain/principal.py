"""Who performed an action: a user, an agent/service, the system or a webhook."""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import ActorType, UserRole


@dataclass(frozen=True, slots=True)
class Principal:
    actor_type: ActorType
    actor_id: str
    role: UserRole | None = None  # only users carry a role

    @property
    def is_user(self) -> bool:
        return self.actor_type == ActorType.USER

    def has_role(self, minimum: UserRole) -> bool:
        return self.is_user and self.role is not None and self.role.rank >= minimum.rank


SYSTEM = Principal(ActorType.SYSTEM, "platform")
