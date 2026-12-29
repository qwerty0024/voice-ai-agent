"""Initialize MongoDB collections, $jsonSchema validators, and indexes idempotently.

Run when MongoDB is reachable:
    python -m voice_agent.db.mongodb.init_mongo
"""

from __future__ import annotations

from voice_agent.config import get_settings
from voice_agent.db.mongodb.collections import COLLECTION_INDEXES, COLLECTION_VALIDATORS


def init_mongodb(uri: str | None = None, db_name: str | None = None) -> None:
    """Create collections (if missing), apply strict validators, and ensure indexes."""
    from pymongo import MongoClient  # Imported lazily so Phase 1 tests run without pymongo

    settings = get_settings()
    client = MongoClient(uri or settings.mongodb_uri)
    try:
        db = client[db_name or settings.mongodb_db]
        existing = set(db.list_collection_names())

        for collection_name, validator in COLLECTION_VALIDATORS.items():
            if collection_name not in existing:
                db.create_collection(
                    collection_name,
                    validator=validator,
                    validationLevel="strict",
                    validationAction="error",
                )
            else:
                db.command(
                    {
                        "collMod": collection_name,
                        "validator": validator,
                        "validationLevel": "strict",
                        "validationAction": "error",
                    }
                )

            collection = db[collection_name]
            for key_spec, kwargs in COLLECTION_INDEXES.get(collection_name, []):
                collection.create_index(key_spec, **kwargs)
    finally:
        client.close()


if __name__ == "__main__":
    init_mongodb()
    print("MongoDB collections, validators, and indexes initialized.")
