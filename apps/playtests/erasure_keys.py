"""Round-scoped erasure keys shared by creation, admission and maintenance."""

import hashlib
import uuid


def tester_erasure_hash(round_id, tester_id):
    """SHA-256 of canonical ``round_id:tester_uuid``; never a cross-round identity."""
    return hashlib.sha256(f"{uuid.UUID(str(round_id))}:{uuid.UUID(str(tester_id))}".encode("ascii")).hexdigest()
