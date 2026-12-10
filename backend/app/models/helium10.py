from sqlalchemy import Column, ForeignKey, String, Text, Uuid

from app.db.base import Base


class Helium10RefreshGrant(Base):
    """Rotated credential for one explicitly approved Helium 10 connection."""

    __tablename__ = "helium10_refresh_grants"

    grant_id = Column(String(64), primary_key=True)
    organization_id = Column(Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), unique=True)
    client_id = Column(Text)
    token_encrypted = Column(Text, nullable=True)
